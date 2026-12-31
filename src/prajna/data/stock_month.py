"""B layout for sealed stock observations. The caller supplies the authorized universe."""

import json
from collections import defaultdict
from datetime import date, datetime
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from prajna.data.daily_lake import (
    TDX,
    Shard,
    annual_paths,
    excluded_stock_keys,
    file_digest,
    packets_at,
    permit_annual,
)
from prajna.data.daily_parquet import (
    A_SHARE,
    FIELDS,
    SCHEMA,
    digest,
    market_index,
    read_groups,
    require_object,
)
from prajna.data.market_daily import canonical_bars, write_projection
from prajna.data.stock_year import SOURCE, stage_year, without_quarantine


def _members(codes):
    return json.dumps(codes, separators=(",", ":"))


def _days(rows):
    result = defaultdict(list)
    for symbol, days in rows.items():
        if not days or tuple(sorted(set(days))) != days:
            raise ValueError("Expected unique ordered sessions")
        for d in days:
            if type(d) is not date:
                raise ValueError("Expected stock dates")
            result[d].append(symbol)
    return {d: sorted(codes) for d, codes in sorted(result.items())}


def _check(scope, members, fields, daily=()):
    for day, codes in members.items():
        if not all(scope(TDX if day in daily else SOURCE, s, day, fields) is True for s in codes):
            raise PermissionError("Stock access denied")


def _source(lake, objects, quality, days):
    sha, size = json.loads(objects)[0]
    path = annual_paths(lake)[0] / (sha + ".parquet")
    require_object(path, size)
    data = path.read_bytes()
    if digest(data) != sha:
        raise ValueError("Changed annual object")
    raw = pq.ParquetFile(pa.BufferReader(data)).read(use_threads=False)
    dates = raw["ts"].cast(pa.timestamp("ms")).cast(pa.date32())
    raw = raw.filter(
        pc.and_(
            pc.is_in(dates, value_set=pa.array(days)),
            pc.match_substring_regex(raw["symbol"], "^" + A_SHARE + "$"),
        )
    )
    if not len(raw):
        raise ValueError("Missing market dates")
    blocked = excluded_stock_keys(quality)
    raw = without_quarantine(raw, blocked)
    if not len(raw):
        raise ValueError("All market dates quarantined")
    bars = canonical_bars(raw, None, False, stock=True)
    bars = bars.sort_by([("session", "ascending"), ("symbol", "ascending")])
    groups = {}
    offset = 0
    counts = {x["values"]: x["counts"] for x in pc.value_counts(bars["session"]).to_pylist()}
    for day in days:
        if day not in counts:
            raise ValueError("Missing market dates")
        groups[day] = bars.slice(offset, counts[day])
        offset += counts[day]
    return sha, groups


def publish_month(lake, days, *, permit):
    """Publish one day or compact dates of one month directly from the verified year."""
    if (
        not days
        or tuple(sorted(set(days))) != days
        or any(type(d) is not date or d.replace(day=1) != days[0].replace(day=1) for d in days)
    ):
        raise ValueError("Expected dates in one month")
    year = days[0].year
    with lake.writer(), lake.connect() as c:
        c.execute("begin")
        manifest, objects, assessment, approved = c.execute(
            "select manifest,objects,assessment,approved from stock_intake where yr=?", [year]
        ).fetchone()
        stats = json.loads(assessment)

        def authorized():
            permit_annual(permit, year, manifest, stats)

        authorized()
        origin = json.loads(objects)[0][0]
        old = c.execute(
            """select session,sha,bytes,origin,members from market_days where sha in
            (select sha from market_days where session in (select unnest(?))) order by session""",
            [days],
        ).fetchall()
        folder = lake.data / "main" / "market"
        if old:
            _check(lake.scope, {row[0]: json.loads(row[4]) for row in old}, FIELDS)
        for sha, size, orig in {row[1:4] for row in old}:
            obj = folder / (sha + ".parquet")
            require_object(obj, size)
            if orig != origin or file_digest(obj) != sha:
                raise ValueError("Changed market origin or object")
        present = {r[0] for r in old}
        if set(days) <= present and len({r[1] for r in old}) == 1:
            authorized()
            return lake.latest_snapshot(c)
        if present - set(days):
            raise ValueError("Cannot partially replace a monthly file")
        origin, groups = _source(lake, objects, stats, days)
        members = {d: g["symbol"].to_pylist() for d, g in groups.items()}
        _check(lake.scope, members, FIELDS)
        write_market(lake, c, groups, members, old, origin, approved)
        _check(lake.scope, members, FIELDS)
        authorized()
        c.execute("commit")
        return lake.latest_snapshot(c)


def write_market(lake, c, groups, members, old, origin, approved, *, same_content=False):
    days = list(groups)
    folder = lake.data / "main" / "market"
    if (
        old
        and len(old) == len(days)
        and len({r[1] for r in old}) == 1
        and sorted(r[0] for r in old) == days
    ):
        sha = old[0][1]
        # The caller already verified the existing object and its complete scope.
        if same_content or pq.ParquetFile(folder / (sha + ".parquet")).read(
            use_threads=False
        ).equals(pa.concat_tables(list(groups.values()))):
            c.execute(
                "update market_days set origin=?,approved=? where sha=? and (origin<>? or approved<>?)",
                [origin, approved, sha, origin, approved],
            )
            return
    with TemporaryDirectory(dir=lake.root) as temp:
        path = Path(temp) / "month.parquet"
        with pq.ParquetWriter(
            path,
            SCHEMA,
            compression="zstd",
            compression_level=3,
            use_dictionary=["symbol", "session"],
            write_statistics=False,
        ) as w:
            for group in groups.values():
                w.write_table(group, row_group_size=len(group))
        sha = file_digest(path)
        size = path.stat().st_size
        target, (n, footer, chunks) = lake.store_object(
            folder / (sha + ".parquet"), path, size, sha, market_index
        )
    if old:
        _remove_days(c, [r[0] for r in old])
    c.execute("call ducklake_add_data_files('dl','market',?)", [str(target)])
    c.execute(
        """insert into market_days select *,sha256(names) from
                (select unnest(?::date[]),?,?,?,?,
                 unnest(range(?)),unnest(?::varchar[]),unnest(?::varchar[]) as names,?,?)""",
        [
            days,
            sha,
            size,
            n,
            footer,
            len(days),
            chunks,
            [_members(members[d]) for d in days],
            origin,
            approved,
        ],
    )
    require_object(target, size)
    if file_digest(target) != sha:
        raise ValueError("Changed market output")


def _remove_days(c, days):
    c.execute("delete from market where session in (select unnest(?))", [days])
    c.execute("delete from market_days where session in (select unnest(?))", [days])


def _restore_projections(lake, c, groups, prior, origin, received, approved, permit, relabel):
    """Refresh only the previously prepared symbols using the admitted B rows."""
    parts = defaultdict(list)
    for code, day, part, sha, size in prior:
        parts[code, part, sha, size].append(day)
    table = (
        pa.concat_tables(list(groups.values()))
        if groups
        else pa.Table.from_pylist([], schema=SCHEMA)
    )
    codes = sorted({p[0] for p in parts})
    selected = table.filter(pc.is_in(table["symbol"], value_set=pa.array(codes)))
    items = []
    with TemporaryDirectory(dir=lake.root) as temp:
        for (code, part, old, size), dates in parts.items():
            block = selected.filter(pc.equal(selected["symbol"], code))
            bounded = "@" in part
            if bounded:
                block = block.filter(pc.is_in(block["session"], value_set=pa.array(dates)))
            lake.verify_object(old, size)
            unchanged = pq.ParquetFile(lake.object_path(old)).read(use_threads=False).equals(block)
            if unchanged and not any((code, d) in relabel for d in dates):
                c.execute(
                    "update coverage set origin=?,received=?,approved=? where source=? and part=?",
                    [origin, received, approved, SOURCE, part],
                )
                continue
            c.execute(
                "delete from daily where symbol=? and session in (select unnest(?::date[]))",
                [code, dates],
            )
            c.execute("delete from coverage where source=? and part=?", [SOURCE, part])
            if not len(block):
                continue
            days = tuple(block["session"].to_pylist())
            if unchanged:
                # Re-index revised exceptional evidence without re-encoding the payload.
                sha, path = old, lake.object_path(old)
            else:
                path = Path(temp) / f"{len(items)}.parquet"
                sha = write_projection(block, path)
            name = f"{days[0].year}@{days[0]}/{code}" if bounded else part
            items.append(
                (
                    Shard(
                        SOURCE,
                        name,
                        code,
                        days,
                        path.stat().st_size,
                        sha,
                        None,
                        received,
                        approved,
                        origin,
                    ),
                    path,
                )
            )
        if items:
            lake.stage_batch(c, items, permit=permit)


def refresh_year(
    lake,
    directory,
    year,
    manifest_sha,
    received,
    approved,
    *,
    permit,
    through=None,
    replaces=None,
    withdrawn=(),
    block_trades=(),
    lot_checks=(),
    suspended=(),
    resumed=(),
):
    """One source revision, one snapshot.

    lot_checks are LotCheck records admitted by the trusted intake operator.
    """
    with lake.writer(), lake.connect() as c:
        c.execute("begin")
        staged = stage_year(
            lake,
            c,
            directory,
            year,
            manifest_sha,
            received,
            approved,
            permit=permit,
            through=through,
            replaces=replaces,
            withdrawn=withdrawn,
            block_trades=block_trades,
            lot_checks=lot_checks,
            suspended=suspended,
            resumed=resumed,
        )
        # TDX dates are a distinct suffix. Annual intake rejects any actual overlap.
        segment = "year(session)=?"
        if "tdx_packets" in {r[0] for r in c.execute("show tables").fetchall()}:
            segment += " and session not in (select session from tdx_packets)"
        if staged is None:
            objects, assessment, received, approved = c.execute(
                "select objects,assessment,received,approved from stock_intake where yr=?", [year]
            ).fetchone()
            stats = json.loads(assessment)
            count = c.execute(
                f"select count(*) from market_days where {segment}", [year]
            ).fetchone()[0]
            if count != len(stats["sessions"]):
                staged = stats, json.loads(objects)[0][0], objects, False, set()
        if staged is not None:
            stats, previous, objects, content_changed, relabel = staged
            days = [date.fromisoformat(d) for d in stats["sessions"]]
            origin, groups = (
                _source(lake, objects, stats, days) if days else (json.loads(objects)[0][0], {})
            )
            members = {d: g["symbol"].to_pylist() for d, g in groups.items()}
            _check(lake.scope, members, FIELDS)
            prior = c.execute(
                f"select session,sha,bytes,origin,members from market_days where {segment}",
                [year],
            ).fetchall()
            if any(r[3] != previous for r in prior):
                raise ValueError("Inconsistent or regressing stock days")
            _check(lake.scope, {r[0]: json.loads(r[4]) for r in prior}, FIELDS)
            for sha, size in {r[1:3] for r in prior}:
                obj = lake.data / "main" / "market" / (sha + ".parquet")
                require_object(obj, size)
                if file_digest(obj) != sha:
                    raise ValueError("Changed stock month")
            if previous:
                exact = c.execute(
                    "select symbol,session,part,sha,bytes from coverage where source=? and origin=?",
                    [SOURCE, previous],
                ).fetchall()
                for symbol, day, *_ in exact:
                    _check(lake.scope, {day: [symbol]}, FIELDS)
                if previous == origin and not content_changed and not relabel:
                    for sha, size in {r[3:] for r in exact}:
                        lake.verify_object(sha, size)
                    c.execute(
                        """update coverage set received=?,approved=? where source=? and origin=?
                            and (received<>? or approved<>?)""",
                        [received, approved, SOURCE, origin, received, approved],
                    )
                elif exact:
                    _restore_projections(
                        lake, c, groups, exact, origin, received, approved, permit, relabel
                    )
            retired = [r[0] for r in prior if r[0].month not in {d.month for d in days}]
            if retired:
                _remove_days(c, retired)
            for month, batch in groupby(days, key=lambda d: d.month):
                part = {day: groups[day] for day in batch}
                old = [r for r in prior if r[0].month == month]
                write_market(
                    lake,
                    c,
                    part,
                    members,
                    old,
                    origin,
                    approved,
                    same_content=previous == origin and not content_changed,
                )
            _check(lake.scope, members, FIELDS)
            permit_annual(permit, year, manifest_sha, stats)
        c.execute("commit")
        return lake.latest_snapshot(c)


def select_market(lake, plan, fields, *, as_of, version):
    """Resolve full daily groups or the pre-admitted exact projection before any price I/O."""
    if (
        not plan
        or not fields
        or len(set(fields)) != len(fields)
        or not set(fields) <= set(FIELDS)
        or as_of.utcoffset() is None
    ):
        raise ValueError("Invalid stock request")
    members = _days(plan)
    with lake.connect() as c:
        version = lake.resolve_snapshot(c, version)
        daily = packets_at(c, version, members)
        _check(lake.scope, members, fields, daily)
        rows = c.execute(
            f"""select session,sha,bytes,footer_size,footer_hash,rg,chunks,member_sha,origin,approved
             from market_days at (version => {version}) where session in (select unnest(?)) order by session""",
            [list(members)],
        ).fetchall()
        years = sorted({d.year for d in members if d not in daily})
        annual = {}
        if years:
            annual = {yr: (json.loads(obj)[0][0], received, approved)
                      for yr, obj, received, approved in c.execute(
                          f"""select yr,objects,received,approved from stock_intake at (version => {version})
                              where yr in (select unnest(?))""", [years]).fetchall()}
    missing = members.keys() - {r[0] for r in rows if r[-1] <= as_of}
    if missing:
        raise ValueError(f"Incomplete or unavailable market dates from {min(missing)}")
    if len(rows) != len(members):
        raise ValueError("Ambiguous market dates")
    if any(r[0] in daily and (r[8], r[9]) != (daily[r[0]][0], daily[r[0]][3]) for r in rows):
        raise ValueError("Unexpected TDX market origin")
    receipts = {}
    for day, *_, origin, approval in rows:
        if day in daily:
            sha, _, received, approved, proof, previous = daily[day]
            receipt = dict(source=TDX, previous_session=str(previous), evidence=proof)
        else:
            sha, received, approved = annual[day.year]
            receipt = dict(source=SOURCE)
        if (sha, approved) != (origin, approval) or received > approved:
            raise ValueError("Unexpected stock market receipt")
        receipts[day] = dict(receipt, origin=sha, received=received.isoformat(), approved=approved.isoformat())
    narrow = {
        r[0]: (TDX if r[0] in daily else SOURCE, r[8])
        for r in rows
        if digest(_members(members[r[0]]).encode()) != r[7]
    }
    return version, members, daily, rows, narrow, receipts


def read_stocks(lake, plan, fields, *, as_of, version=None, before_read=None, receipts=None):
    version, members, daily, rows, narrow, actual = select_market(
        lake, plan, fields, as_of=as_of, version=version)
    if receipts is not None and actual != receipts:
        raise ValueError("Unexpected stock receipt or clock")
    out = []
    if narrow:
        precise = {
            s: subset
            for s, dates in plan.items()
            if (subset := tuple(d for d in dates if d in narrow))
        }
        out.append(
            lake.read_pool(
                precise,
                fields,
                as_of=as_of,
                version=version,
                before_read=before_read,
                stock_origins=narrow,
                stock_clocks={d: (datetime.fromisoformat(actual[d]["received"]),
                                  datetime.fromisoformat(actual[d]["approved"])) for d in narrow},
            )
        )
    full = (row for row in rows if row[0] not in narrow)
    for sha, by_file in groupby(full, key=lambda row: row[1]):
        group = list(by_file)
        _, _, size, n, footer, _, _, _, origin, _ = group[0]
        chosen = {r[0]: members[r[0]] for r in group}
        ranges = {r[5]: json.loads(r[6]) for r in group}
        path = lake.data / "main" / "market" / (sha + ".parquet")
        if before_read is not None:
            before_read(path)
        _check(lake.scope, chosen, fields, daily)
        block = read_groups(path, size, n, footer, ranges, fields)
        block = block.append_column(
            "session",
            pa.concat_arrays([pa.repeat(day, len(codes)) for day, codes in chosen.items()]),
        )
        block = block.append_column(
            "source", pa.repeat(TDX if group[0][0] in daily else SOURCE, len(block))
        )
        block = block.append_column(
            "symbol", pa.array([s for codes in chosen.values() for s in codes])
        )
        block = block.append_column("origin", pa.repeat(origin, len(block)))
        out.append(block)
    _check(lake.scope, members, fields, daily)
    table = pa.concat_tables(out)
    if narrow:
        table = table.sort_by([("session", "ascending"), ("symbol", "ascending")])
    return table.replace_schema_metadata({b"snapshot": str(version).encode()})
