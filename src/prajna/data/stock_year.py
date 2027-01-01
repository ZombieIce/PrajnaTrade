"""Quark sealed originals. Only the intake operator may read a mixed year."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import sha256

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from prajna.data.daily_lake import (
    STOCK_CASH_RULE,
    DailyLake,
    annual_checks,
    annual_paths,
    excluded_stock_keys,
    file_digest,
    permit_annual,
    sql_literal,
)
from prajna.data.daily_parquet import A_SHARE, FIELDS, block_key, require_object
from prajna.data.market_daily import ingest_delivery, normalized_bars, stock_cash_e4

SOURCE = "quark-stock-1d"


@dataclass(frozen=True)
class LotCheck:
    """Authorized unadjusted TDX daily bar. Prices and turnover use e4, volume is shares."""

    symbol: str
    day: date
    ohlc: tuple[int, int, int, int]
    shares: int
    amount: int
    digest: str
    received: datetime
    approved: datetime
    source: str = "tdx-g4day"

    def record(self, as_of):
        if (
            self.source != "tdx-g4day"
            or type(self.day) is not date
            or not (DailyLake.closed(self.day) <= self.received <= self.approved <= as_of)
        ):
            raise ValueError("Invalid comparison source or clock")
        return [
            self.symbol,
            self.day.isoformat(),
            list(self.ohlc),
            self.shares,
            self.amount,
            self.digest,
            self.source,
            self.received.isoformat(),
            self.approved.isoformat(),
        ]


def matches_lot_check(low, high, volume, amount, evidence):
    """One-price days only. Compare actual shares and turnover independently."""
    prices, shares, cash, ref = evidence
    if not (
        low == high > 0
        and volume > 0
        and volume % 100 == 0
        and isinstance(ref, str)
        and re.fullmatch("[0-9a-f]{64}", ref)
        and len(prices) == 4
        and all(type(p) is int and p == low for p in prices)
        and type(shares) is int
        and 0 < shares - volume < 100
        and type(cash) is int
        and cash > 0
    ):
        return False
    # Fixed five-cent reconciliation bound, regardless of trailing zeros.
    if cash % 100 or abs(low * shares - cash) > 500:
        return False
    delta = abs(amount - cash)
    return delta <= 50 * 10000 and delta * 10_000_000 <= cash


def _classify(c, blocks, checks):
    """Exceptions are bound to the exact original bar, with separate evidence types."""
    pending = {(s, d): (v, cash, ref) for s, d, v, cash, ref in blocks}
    if len(pending) != len(blocks):
        raise ValueError("Duplicate block evidence")
    controls = {(s, d): row[:4] for s, d, *row in checks}
    if len(controls) != len(checks) or controls.keys() & pending.keys():
        raise ValueError("Duplicate turnover evidence")
    matched = []
    quarantined = []
    verified = []
    rows = c.execute("""select symbol,d,v,lo,hi,cash,op,cl from stock_prices
        where cash not between lo*v and hi*v and
            (v%100<>0 or cash<=lo*(v-100) or cash>=hi*(v+100)) order by symbol,d""")
    for symbol, day, volume, low, high, amount, op, cl in rows.fetchall():
        key = (symbol, str(day))
        if key in controls:
            if matches_lot_check(low, high, volume, amount, controls.pop(key)):
                matched.append([*key, block_key(symbol, day, (op, high, low, cl, volume, amount))])
            else:
                quarantined.append(list(key))
            continue
        if key not in pending:
            quarantined.append(list(key))
            continue
        shares, cash, ref = pending.pop(key)
        if not (
            type(shares) is int
            and type(cash) is int
            and isinstance(ref, str)
            and ref.strip()
            and volume % 100 == 0
            and 0 < shares < volume
            and cash > 0
            and low * (volume - shares) <= amount - cash <= high * (volume - shares)
        ):
            raise ValueError("Block evidence does not reconcile")
        verified.append(block_key(symbol, day, (op, high, low, cl, volume, amount)))
    if pending:
        raise ValueError("Unexpected block evidence")
    if controls:
        raise ValueError("Unexpected lot evidence")
    return quarantined, verified, matched


def _assess(c, paths, year, suspended=(), blocks=(), through=None, checks=()):
    for name, path in zip(("bars", "calendar", "members"), paths, strict=True):
        c.execute(
            f"create temp view {name} as select * from read_parquet({sql_literal(str(path))})"
        )
    end = through or date(year, 12, 31)
    c.execute(f"""create temp view sessions as select date d from calendar where is_open and year(date)={year} and date<=date '{end.isoformat()}';
       create temp view observed as select *,epoch_ms(ts)::date d from bars""")
    c.execute("select * from bars limit 0")
    columns = {k[0]: str(k[1]) for k in c.description}
    if columns != {
        "ts": "BIGINT",
        "symbol": "VARCHAR",
        **{k: "DOUBLE" for k in ("open", "high", "low", "close", "volume", "amount")},
    }:
        raise ValueError("Unknown annual schema")
    stats = c.execute("""select count(*) as n,count(distinct symbol) as symbols,count(distinct d) as days,
        countif(amount<low*volume or amount>high*volume) as turnover_flags,
        countif(amount<>round(amount*10000)/10000) as precision_flags,
        countif(amount::varchar::decimal(30,12) not between
             low::varchar::decimal(18,8)*volume::bigint and high::varchar::decimal(18,8)*volume::bigint)
             as decimal_turnover_flags,
        countif(ts%86400000<>0 or low<=0 or high<greatest(open,close) or low>least(open,close)
          or not isfinite(open+high+low+close+amount+volume) or volume<>round(volume)
          or ((volume<=0 or amount<=0) and not (volume=0 and amount=0 and high=low))
          or (open+high+low+close+amount+volume) is null) as invalid from observed""")
    result = dict(zip([k[0] for k in stats.description], stats.fetchone(), strict=True))
    if (
        result["invalid"]
        or c.execute("""select 1 from observed o left join members m using(symbol)
       left join sessions t using(d) where m.symbol is null or m.list_date is null
       or d<m.list_date or d>m.delist_date or t.d is null
       or (d=m.delist_date and m.delist_date_basis='exchange_record') limit 1""").fetchone()
    ):
        raise ValueError("Invalid annual keys or price")
    for table, keys in (("sessions", "d"), ("members", "symbol"), ("observed", "symbol,d")):
        if c.execute(f"select 1 from {table} group by {keys} having count(*)>1 limit 1").fetchone():
            raise ValueError("Duplicate annual keys")
    c.execute("""create temp view stocks as select *,
        case when board='bse' then greatest(list_date,bse_list_date) else list_date end as listed
        from members
        where board in ('main','star','chinext','bse')""")
    if c.execute("""select 1 from stocks where board='bse' and bse_list_date is null
        and list_date <= (select max(d) from sessions)
        and (delist_date is null or delist_date >= (select min(d) from sessions)) limit 1""").fetchone():
        raise ValueError("Missing BSE listing date")
    if c.execute(
        """select 1 from members where list_date <= (select max(d) from sessions)
        and (delist_date is null or delist_date >= (select min(d) from sessions))
        and (board is null or board not in ('main','star','chinext','bse','b_share')
        or (board='bse')<>ends_with(symbol,'.XBSE')
        or (board='b_share')=regexp_full_match(symbol,?)) limit 1""",
        [A_SHARE],
    ).fetchone():
        raise ValueError("Conflicting annual board or symbol")
    c.create_function("stock_cash_e4", stock_cash_e4, ["DOUBLE"], "BIGINT", type="arrow")
    c.execute("""create temp table stock_prices as
        select symbol,d,round_even(open*10000,0)::bigint op,round_even(close*10000,0)::bigint cl,
        volume::bigint v, round_even(low*10000,0)::hugeint lo,round_even(high*10000,0)::hugeint hi,
        stock_cash_e4(amount) cash, amount, d<listed as prelisting,
        list_date_is_first_bar estimated from observed join stocks using(symbol)""")
    if c.execute("""select 1 from stock_prices where (prelisting and v<>0)
                 or (v>0 and cash<=0) limit 1""").fetchone():
        raise ValueError("Invalid prelisting trade or stock turnover")
    result["cash_rule"] = STOCK_CASH_RULE
    result["rounded_cash"], result["changed_e4"] = c.execute(
        """select countif(cash/10000<>amount), countif(cash<>round_even(amount*10000,0))
        from stock_prices"""
    ).fetchone()
    stats = c.execute("""
        select count(*) stock_rows, count(*) filter(estimated) estimated_listing_rows,
        count(*) filter(v%100<>0) odd_lots,
        count(*) filter(cash not between lo*v and hi*v and v%100=0
                        and cash>lo*(v-100) and cash<hi*(v+100)) within_lot,
        count(*) filter(v%100=0 and cash>lo*(v-100) and cash<hi*(v+100)
                        and cash not between lo*(v-50) and hi*(v+49)) rounding_conflicts
        from stock_prices""")
    result.update(zip([k[0] for k in stats.description], stats.fetchone(), strict=True))
    result["block_trades"] = blocks
    result["lot_checks"] = checks
    result["quarantined"], result["block_rows"], result["lot_rows"] = _classify(c, blocks, checks)
    result["outside_lot"] = len(blocks) + len(result["quarantined"]) + len(result["lot_rows"])
    # A flat zero print proves neither a trade nor a suspension.
    result["zero_prints"] = [
        [s, str(d)]
        for s, d in c.execute(
            "select symbol,d from stock_prices where v=0 and not prelisting order by symbol,d"
        ).fetchall()
    ]
    result["prelisting"] = [
        [s, str(d)]
        for s, d in c.execute(
            "select symbol,d from stock_prices where prelisting order by symbol,d"
        ).fetchall()
    ]
    result["quarantined"] = sorted(result["quarantined"] + result["zero_prints"])
    gaps = c.execute("""select symbol,d,list_date_is_first_bar,
            d=delist_date and delist_date_basis='exchange_record'
        from (select symbol,d,list_date_is_first_bar,delist_date,delist_date_basis from stocks cross join sessions
              where d>=listed and (delist_date is null or d<=delist_date))
        anti join observed using(symbol,d)""").fetchall()
    missing = {(s, d): est for s, d, est, end in gaps if not end}
    result["delisting_days"] = len(gaps) - len(missing)
    for symbol, day, evidence in suspended:
        if type(day) is not date or (symbol, day) not in missing or not evidence.strip():
            raise ValueError("Unexpected or conflicting suspension")
        del missing[symbol, day]
    result["suspended"] = len(gaps) - result["delisting_days"] - len(missing)
    # Sparse exceptions plus the master intervals resolve status for each open day.
    # The annual manifest binds the prices, exchange calendar and master together.
    result["market_calendar"] = [
        str(d) for (d,) in c.execute("select d from sessions order by d").fetchall()
    ]
    result["listing_intervals"] = {
        s: [str(start), str(end) if end else None, basis, estimated]
        for s, start, end, basis, estimated in c.execute(
            "select symbol, listed,delist_date,delist_date_basis,list_date_is_first_bar from stocks order by symbol"
        ).fetchall()
    }
    result["unknown_days"] = [[s, str(d)] for s, d in sorted(missing)]
    result["missing"] = len(missing)
    result["affected"] = len({s for s, _ in missing})
    result["missing_estimated"] = sum(bool(x) for x in missing.values())
    result["affected_estimated"] = len({s for (s, _), est in missing.items() if est})
    return result


def assess_stock_year(lake, year, *, permit, suspended=None):
    """Intake audit only. Verified full-day halts never confer read or execution rights."""
    if type(year) is not int or not 1990 <= year <= 9999:
        raise ValueError("Bad year")
    with lake.connect() as c:
        manifest, objects, assessment = c.execute(
            "select manifest,objects,assessment from stock_intake where yr=?", [year]
        ).fetchone()
        quality = json.loads(assessment)
        blocks = quality.get("block_trades", [])
        if suspended is None:
            suspended = [
                (s, date.fromisoformat(d), ref) for s, d, ref in quality.get("full_day_halts", [])
            ]
        suspended = tuple((s, d, ref) for s, d, ref in suspended)
        proof = sha256(json.dumps([manifest, sorted(suspended)], default=str).encode()).hexdigest()

        def check():
            permit_annual(permit, year, manifest, quality)
            if suspended and permit(SOURCE, f"{year}/full-day-halts", proof) is not True:
                raise PermissionError("Unverified suspension evidence")

        check()
        stock, refs = annual_paths(lake)
        paths = []
        for base, (sha, size) in zip((stock, refs, refs), json.loads(objects), strict=True):
            path = base / (sha + ".parquet")
            require_object(path, size)
            if file_digest(path) != sha:
                raise ValueError("Changed annual object")
            paths.append(path)
        end = quality.get("through")
        result = _assess(
            c,
            paths,
            year,
            suspended,
            blocks,
            date.fromisoformat(end) if end else None,
            quality.get("lot_checks", []),
        )
        result["through"] = end
        check()
        result["suspension_digest"] = proof if suspended else None
        return result


def archive_year(
    lake,
    directory,
    year,
    manifest_sha,
    received,
    approved,
    *,
    permit,
    block_trades=(),
    lot_checks=(),
):
    """Block evidence tuples contain symbol, date, exact shares, amount_e4 and reference."""
    with lake.writer(), lake.connect() as c:
        c.execute("begin")
        stage_year(
            lake,
            c,
            directory,
            year,
            manifest_sha,
            received,
            approved,
            permit=permit,
            block_trades=block_trades,
            lot_checks=lot_checks,
        )
        c.execute("commit")
        return lake.latest_snapshot(c)


def ensure_market(c):
    c.execute("""
        create table if not exists market(symbol varchar,session date,open_e4 bigint, high_e4 bigint,
            low_e4 bigint, close_e4 bigint, volume bigint, amount_e4 bigint);
        create table if not exists market_days(session date,sha varchar,bytes bigint,footer_size bigint,
            footer_hash varchar,rg integer,chunks varchar,members varchar,origin varchar,approved timestamptz,
            member_sha varchar);
    """)


def stage_year(
    lake,
    c,
    directory,
    year,
    manifest_sha,
    received,
    approved,
    *,
    permit,
    block_trades,
    lot_checks=(),
    through=None,
    replaces=None,
    withdrawn=(),
    suspended=(),
    resumed=(),
):
    """Validate an immutable source release within the calling writer transaction."""
    if type(year) is not int or not 1990 <= year <= 9999:
        raise ValueError("Bad year")
    blocks = sorted([s, d.isoformat(), v, cash, ref] for s, d, v, cash, ref in block_trades)
    checks = sorted(item.record(approved) for item in lot_checks)
    suspended = tuple(suspended)
    resumed = tuple(resumed)
    evidence = dict(
        block_trades=blocks,
        lot_checks=checks,
        full_day_halts=sorted([s, d.isoformat(), ref] for s, d, ref in suspended),
        resumptions=sorted([s, d.isoformat(), ref] for s, d, ref in resumed),
    )
    permit_annual(permit, year, manifest_sha, evidence)
    raw = (directory / "manifest.json").read_bytes()
    if sha256(raw).hexdigest() != manifest_sha:
        raise ValueError("Changed manifest")
    doc = json.loads(raw)
    built = datetime.fromisoformat(doc["built_at"])
    if not built <= received <= approved <= datetime.now(UTC):
        raise ValueError("Invalid intake clock")
    keys = [
        f"stock/1d/{year}.parquet",
        "reference/trade_calendar.parquet",
        "reference/securities_master.parquet",
    ]
    selected = [f for f in doc["files"] if f["path"] in keys]
    if (
        len(selected) != 3
        or {f["path"] for f in selected} != set(keys)
        or any(f["state"] != "sealed" for f in selected if f["path"] != keys[0])
    ):
        raise ValueError("Expected a complete sealed year and references")
    parts = sorted(selected, key=lambda f: keys.index(f["path"]))
    bar = parts[0]
    if any(row[5] in (manifest_sha, bar["sha256"]) for row in checks):
        raise ValueError("Expected independent daily evidence")
    if bar["state"] == "open":
        if (
            type(through) is not date
            or through.year != year
            or bar.get("max_date") != str(through)
            or bar.get("min_date", "")[:4] != str(year)
        ):
            raise ValueError("An open year requires its verified release cutoff")
    elif bar["state"] != "sealed" or through is not None:
        raise ValueError("Expected sealed stock year")
    objects = [(f["sha256"], f["size"]) for f in parts]
    stock, refs = annual_paths(lake)
    ensure_market(c)
    c.execute("""
        create table if not exists stock_years(ts bigint,symbol varchar,open double,high double,low double,close double,volume double,amount double);
        create table if not exists stock_intake(yr integer,release_id varchar,manifest varchar,objects varchar,
          built timestamptz,received timestamptz,approved timestamptz,assessment varchar)""")
    previous = c.execute(
        "select manifest,objects,assessment,built,received,approved from stock_intake where yr=?",
        [year],
    ).fetchone()
    replay = previous is not None and previous[0] == manifest_sha
    if previous:
        prior = json.loads(previous[2])
        if prior.get("through") is None and through is not None:
            raise ValueError("Cannot reopen a sealed year")
        if replay and (
            prior.get("cash_rule") != STOCK_CASH_RULE
            or any(
                prior.get(k, []) != evidence[k]
                for k in ("lot_checks", "full_day_halts", "resumptions")
            )
        ):
            if (
                replaces != manifest_sha
                or prior.get("block_trades", []) != blocks
                or approved <= previous[5]
            ):
                raise ValueError("Conflicting annual evidence")
            replay = False
        if replay:
            if (
                previous[1] != json.dumps(objects)
                or prior.get("block_trades", []) != blocks
                or prior.get("withdrawn", []) != sorted(map(str, withdrawn))
            ):
                raise ValueError("Conflicting annual release")
        else:
            if (
                replaces != previous[0]
                or built < previous[3]
                or received < previous[4]
                or approved < previous[5]
            ):
                raise ValueError("Conflicting annual release")
            permit_annual(permit, year, previous[0], prior)
    elif replaces is not None:
        raise ValueError("Unknown previous year")
    paths = []
    for i, (sha, size) in enumerate(objects):
        if len(sha) != 64 or any(k not in "0123456789abcdef" for k in sha):
            raise ValueError("Bad annual digest")
        path = (refs if i else stock) / (sha + ".parquet")
        if replay:
            require_object(path, size)
            if file_digest(path) != sha:
                raise ValueError("Changed annual object")
        else:
            lake.store_object(path, directory / keys[i].split("/")[-1], size, sha, lambda _: None)
        paths.append(path)
    saved = refs / (manifest_sha + ".json")
    if replay:
        require_object(saved, len(raw))
        if file_digest(saved) != manifest_sha:
            raise ValueError("Changed archive manifest")
        permit_annual(permit, year, manifest_sha, evidence)
        return None
    lake.store_object(saved, directory / "manifest.json", len(raw), manifest_sha, lambda _: None)
    result = _assess(
        c, paths, year, suspended=suspended, blocks=blocks, through=through, checks=checks
    )
    result.update(evidence)
    for symbol, day, ref in resumed:
        if (
            type(day) is not date
            or not ref.strip()
            or not c.execute(
                "select 1 from stock_prices where symbol=? and d=? and v>0", [symbol, day]
            ).fetchone()
        ):
            raise ValueError("Unexpected or conflicting resumption")
    if len({(s, d) for s, d, _ in resumed}) != len(resumed):
        raise ValueError("Duplicate resumption")
    start, end = c.execute("select min(d),max(d) from observed").fetchone()
    if (
        "tdx_packets" in {r[0] for r in c.execute("show tables").fetchall()}
        and c.execute(
            "select 1 from tdx_packets where year(session)=? and session<=? limit 1", [year, end]
        ).fetchone()
    ):
        raise ValueError("Annual delivery overlaps a TDX session")
    year_end = date(year, 12, 31)
    closing = previous and prior.get("through")
    early = built < DailyLake.closed(year_end)
    if through is None:
        final = c.execute("select max(d) from sessions").fetchone()[0]
        if (
            not final
            or final != end
            or final != c.execute("select max(d) from stock_prices").fetchone()[0]
            or (closing and final < date.fromisoformat(closing))
            or (early and c.execute("select max(date) from calendar").fetchone()[0] < year_end)
        ):
            raise ValueError("Cannot seal before the final session")
    if (
        result["n"] != bar["rows"]
        or not result["n"]
        or DailyLake.closed(end) > built
        or bar.get("min_date", str(start)) != str(start)
        or bar.get("max_date", str(end)) != str(end)
    ):
        raise ValueError("Unexpected annual size or range")
    result.update(through=str(through) if through else None, first=str(start), last=str(end))
    remaining = dict(
        c.execute("select d,count(*) from stock_prices group by d order by d").fetchall()
    )
    for _, day in excluded_stock_keys(result):
        remaining[day] -= 1
    result["sessions"] = [str(d) for d, n in remaining.items() if n]
    lost = set(prior["sessions"]) - set(map(str, remaining)) if previous else set()
    if sorted(lost) != sorted(map(str, withdrawn)) or any(type(d) is not date for d in withdrawn):
        raise ValueError("Missing or unconfirmed withdrawn sessions")
    result["withdrawn"] = sorted(lost)
    old_sha = json.loads(previous[1])[0][0] if previous else None
    if previous:
        c.execute("delete from stock_intake where yr=?", [year])
        if old_sha != objects[0][0]:
            c.execute("delete from stock_years where year(epoch_ms(ts))=?", [year])
    if old_sha != objects[0][0]:
        c.execute("call ducklake_add_data_files('dl','stock_years',?)", [str(paths[0])])
    c.execute(
        "insert into stock_intake values (?,?,?,?,?,?,?,?)",
        [
            year,
            doc["manifest_version"],
            manifest_sha,
            json.dumps(objects),
            built,
            received,
            approved,
            json.dumps(result),
        ],
    )
    permit_annual(permit, year, manifest_sha, evidence)
    relabel = set()
    if previous:
        old, new = annual_checks(prior), annual_checks(result)
        relabel = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    content_changed = bool(
        previous
        and any(prior.get(k) != result[k] for k in ("cash_rule", "quarantined", "prelisting"))
    )
    return result, old_sha, json.dumps(objects), content_changed, relabel


def without_quarantine(raw, blocked):
    if not blocked:
        return raw
    dates = raw["ts"].cast(pa.timestamp("ms")).cast(pa.date32())
    keys = zip(raw["symbol"].to_pylist(), dates.to_pylist(), strict=True)
    return raw.filter(pa.array([key not in blocked for key in keys], type=pa.bool_()))


def select_stock(lake, year, expected, *, permit, bounded=False):
    """Intake only. Repack selected full symbol histories for physically bounded reads."""
    with lake.connect() as c:
        manifest, objects, received, approved, assessment = c.execute(
            "select manifest,objects,received,approved,assessment from stock_intake where yr=?",
            [year],
        ).fetchone()
    quality = json.loads(assessment)
    permit_annual(permit, year, manifest, quality)
    blocked = excluded_stock_keys(quality)
    (sha, size), _, (master_sha, master_size) = json.loads(objects)
    stock, refs = annual_paths(lake)
    path = stock / (sha + ".parquet")
    require_object(path, size)
    if not expected or any(not d or any(day.year != year for day in d) for d in expected.values()):
        raise ValueError("Expected nonempty annual sessions")
    master = refs / (master_sha + ".parquet")
    require_object(master, master_size)
    if file_digest(master) != master_sha:
        raise ValueError("Changed securities master")
    records = pq.ParquetFile(master).read(
        columns=["symbol", "board", "delist_date", "delist_date_basis"], use_threads=False
    )
    members = records.filter(pc.is_in(records["symbol"], value_set=pa.array(list(expected))))
    if len(members) != len(expected) or any(
        r["board"] not in {"main", "star", "chinext", "bse"}
        or (
            r["delist_date_basis"] == "exchange_record"
            and r["delist_date"] in expected[r["symbol"]]
        )
        for r in members.to_pylist()
    ):
        raise ValueError("Expected listed A shares")

    if bounded and any((s, day) in blocked for s, days in expected.items() for day in days):
        raise ValueError("Expected approved, non-quarantined sessions")
    delivery = str(year)

    def allowed(source, part, origin):
        if source == SOURCE and (
            part
            in (
                f"{year}/block-trades",
                f"{year}/lot-checks",
                f"{year}/full-day-halts",
                f"{year}/resumptions",
            )
            or (part, origin) == (str(year), manifest)
        ):
            return permit(source, part, origin)
        permit_annual(permit, year, manifest, quality)
        return (source, part, origin) == (SOURCE, delivery, sha) and all(
            lake.scope(source, code, d, FIELDS) is True
            for code, dates in expected.items()
            for d in dates
        )

    plan = {s: tuple(d for d in days if (s, d) not in blocked) for s, days in expected.items()}
    plan = {s: days for s, days in plan.items() if days}
    if not plan:
        if not allowed(SOURCE, delivery, sha):
            raise PermissionError("Daily access denied")
        raise ValueError("All requested dates quarantined")

    def normalize(data):
        raw = pq.ParquetFile(pa.BufferReader(data)).read(use_threads=False)
        selected = raw.filter(pc.is_in(raw["symbol"], value_set=pa.array(list(plan))))
        if bounded:
            keys = pa.table({
                "symbol": [s for s, days in plan.items() for _ in days],
                "session": pa.array([day for days in plan.values() for day in days], type=pa.date32()),
            })
            sessions = selected["ts"].cast(pa.timestamp("ms")).cast(pa.date32())
            selected = selected.append_column("session", sessions).join(
                keys, keys=["symbol", "session"], join_type="left semi", use_threads=False
            ).drop_columns("session")
        selected = without_quarantine(selected, blocked)
        return normalized_bars(selected, plan, False, stock=True)

    return ingest_delivery(
        lake,
        path,
        sha,
        plan,
        SOURCE,
        delivery,
        allowed,
        None,
        received,
        approved,
        None,
        normalize,
        dated_parts=bounded,
    )


def inspect_status(lake, year, plan, *, version, as_of, permit):
    """Trusted intake only. Resolve the year's sparse evidence for an authorized projection."""
    if type(version) is not int or version < 1 or not plan or as_of.utcoffset() is None:
        raise ValueError("Expected a pinned stock status projection")
    keys = [(s, d) for s, days in plan.items() for d in days]

    def check():
        if not keys or any(
            type(d) is not date
            or d.year != year
            or lake.scope(SOURCE, s, d, ("status",)) is not True
            for s, d in keys
        ):
            raise PermissionError("Status outside permitted scope")

    check()
    with lake.connect() as c:
        row = c.execute(
            f"""select manifest,assessment,received,approved from stock_intake
                        at (version => {version}) where yr=? and approved<=?""",
            [year, as_of],
        ).fetchone()
    if not row:
        raise ValueError("No approved status snapshot")
    manifest, raw, received, approved = row
    stats = json.loads(raw)
    permit_annual(permit, year, manifest, stats)
    if "listing_intervals" not in stats:
        raise ValueError("Annual status not yet reviewed")
    exceptions = {(s, d): ("unknown", manifest) for s, d in stats["unknown_days"]}
    for s, d in stats["zero_prints"]:
        exceptions[s, d] = ("zero_print", manifest)
    for name, state in (("full_day_halts", "suspended"), ("resumptions", "resumed")):
        for s, d, proof in stats[name]:
            exceptions[s, d] = (state, proof)
    result = {}
    for s, day in keys:
        d = str(day)
        if d not in stats["market_calendar"] or s not in stats["listing_intervals"]:
            raise ValueError("Unknown calendar or security")
        start, end, basis, estimated = stats["listing_intervals"][s]
        state, proof = exceptions.get((s, d), ("observed", manifest))
        if d < start:
            state = "unknown" if estimated else "before_listing"
        elif end and (d > end or d == end and basis == "exchange_record"):
            state = "delisted" if basis == "exchange_record" else "unknown"
        result[s, day] = dict(
            state=state,
            evidence=proof,
            manifest=manifest,
            listed=start,
            delisted=end,
            estimated=estimated,
            basis=basis,
            received=received,
            approved=approved,
        )
    check()
    permit_annual(permit, year, manifest, stats)
    return result
