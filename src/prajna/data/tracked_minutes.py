"""Observation-only revisions in the existing DuckLake. No trading or backdating."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq

from prajna.data.daily_parquet import (
    FIELDS,
    MINUTE_SCHEMA,
    digest,
    market_index,
    read_groups,
    require_object,
)
from prajna.data.pool_minutes import SH, authorize, closes, decode


def _source(feed):
    if feed.provider not in {"qq", "ths"} or not re.fullmatch(r"[0-9]+", feed.market):
        raise ValueError("Invalid feed namespace")
    return f"tracked/{feed.provider}/{feed.market}/{feed.minutes}/{feed.volume_unit}"


def _allow(lake, source, symbol, ends, fields):
    if not all(lake.scope(source, symbol, t, fields) is True for t in ends):
        raise PermissionError("Tracking access revoked")


def _row(bar):
    values = []
    for v in (bar.open, bar.high, bar.low, bar.close, bar.volume, bar.amount):
        if v is None:
            values.append(None)
            continue
        scaled = v if len(values) == 4 else v * 10000
        if scaled != int(scaled):
            raise ValueError("Unsupported tracked precision")
        values.append(int(scaled))
    return dict(symbol=bar.feed.symbol, session=bar.end, **dict(zip(FIELDS, values, strict=True)))


def admit(lake, feed, day, cutoff, packet, *, pool, permit):
    return admit_prefix(lake, feed, day, cutoff, packet, pool=pool, permit=permit,
                        received_by=datetime.now(UTC))[0]


def admit_prefix(lake, feed, day, cutoff, packet, *, pool, permit, received_by):
    """Trusted intake. Check the entire completed prefix, even after a cursor advances."""
    if cutoff.utcoffset() is None or packet.received.utcoffset() is None:
        raise ValueError("Missing observation clock")
    sessions = closes(day, feed.minutes)
    expected = tuple(t for t in sessions if t <= cutoff)
    source = _source(feed)
    fields = FIELDS[:-1] if feed.provider == "qq" else FIELDS

    def check():
        authorize(feed, day, pool, permit)
        _allow(lake, source, feed.symbol, expected, fields)

    check()
    if not expected or cutoff > packet.received:
        raise ValueError("Invalid observation cutoff")
    bars = decode(feed, day, cutoff, packet, permit, expected, min(received_by, datetime.now(UTC)))
    with lake.writer(), lake.connect() as c:
        c.execute("begin")
        c.execute("""create table if not exists tracked_changes (
            source varchar, symbol varchar, session timestamptz, received timestamptz,
            approved timestamptz, origin varchar, fingerprint varchar,
            sha varchar, bytes bigint, footer_size bigint, footer_hash varchar,
            rg integer, chunks varchar, confirmed timestamptz)""")
        # Metadata only. An old retry is admissible only if it matches what was
        # already recorded at its own receipt time. Never insert history behind the head.
        rows = c.execute(
            """select session,received,fingerprint,confirmed from tracked_changes
            where source=? and symbol=? and session between ? and ?
            order by received""",
            [source, feed.symbol, sessions[0], sessions[-1]],
        ).fetchall()
        seen = {t: fp for t, received, fp, _ in rows if received <= packet.received}
        changes = []
        for bar in bars:
            row = _row(bar)
            fp = digest(json.dumps([row[k] for k in FIELDS]).encode())
            if seen.get(bar.end) != fp:
                changes.append((row, fp))
        last = max((r[3] for r in rows), default=None)
        if last and packet.received > last and expected[-1] < max(r[0] for r in rows):
            raise ValueError("Truncated observation prefix")
        if changes and last and last >= packet.received:
            raise ValueError("Conflicting or out-of-order observation")
        if changes:
            with TemporaryDirectory(dir=lake.root) as tmp:
                path = Path(tmp) / "changes.parquet"
                table = pa.Table.from_pylist([row for row, _ in changes], schema=MINUTE_SCHEMA)
                pq.write_table(table, path, row_group_size=1, write_statistics=False)
                sha = digest(path.read_bytes())
                size = path.stat().st_size
                target = lake.data / "main" / "tracked" / (sha + ".parquet")
                _, (n, footer, chunks) = lake.store_object(target, path, size, sha, market_index)
            c.execute(
                """insert into tracked_changes select ?,?,unnest(?::timestamptz[]),
                ?,?,?,unnest(?::varchar[]),?,?,?,?,unnest(range(?)),unnest(?::varchar[]),?""",
                [
                    source,
                    feed.symbol,
                    [row["session"] for row, _ in changes],
                    packet.received,
                    datetime.now(UTC),
                    packet.sha256,
                    [fp for _, fp in changes],
                    sha,
                    size,
                    n,
                    footer,
                    len(changes),
                    chunks,
                    packet.received,
                ],
            )
        elif last and packet.received > last:
            # A later unchanged response confirms the whole prefix. Keep the
            # original arrival/approval of each price, moving only the day watermark.
            c.execute(
                """update tracked_changes set confirmed=? where source=? and symbol=?
                and session=? and received=?""",
                [packet.received, source, feed.symbol, rows[-1][0], rows[-1][1]],
            )
        check()
        c.execute("commit")
        return lake.latest_snapshot(c), bars


def cursor(lake, feed, days, as_of, *, pool, permit):
    """Contiguous archived ends for polling only. The read path checks decision visibility."""
    if not days or tuple(sorted(set(days))) != days or as_of.utcoffset() is None:
        raise ValueError("Invalid tracking calendar or clock")
    source = _source(feed)
    fields = FIELDS[:-1] if feed.provider == "qq" else FIELDS
    ends = [t for day in days for t in closes(day, feed.minutes) if t <= as_of]

    def check():
        for day in days:
            authorize(feed, day, pool, permit)
        _allow(lake, source, feed.symbol, ends, fields)

    check()
    with lake.connect() as c:
        if not ends or "tracked_changes" not in {r[0] for r in c.execute("show tables").fetchall()}:
            return None
        known = {r[0] for r in c.execute(
            """select distinct session from tracked_changes where source=? and symbol=?
               and session in (select unnest(?::timestamptz[]))""",
            [source, feed.symbol, ends],
        ).fetchall()}
    check()
    last = None
    for t in ends:
        if t not in known:
            break
        last = t
    return last


def read(lake, feed, end, fields, *, as_of):
    """Choose the newest receipt first. A pending correction blocks the old value."""
    provided = FIELDS[:-1] if feed.provider == "qq" else FIELDS
    if (
        not fields
        or not set(fields) <= set(provided)
        or len(set(fields)) != len(fields)
        or end.utcoffset() is None
        or as_of.utcoffset() is None
        or end > as_of
        or end not in closes(end.astimezone(SH).date(), feed.minutes)
    ):
        raise ValueError("Invalid tracked selection")
    source = _source(feed)
    _allow(lake, source, feed.symbol, [end], fields)
    with lake.connect() as c:
        if "tracked_changes" not in {r[0] for r in c.execute("show tables").fetchall()}:
            raise ValueError("No tracked observations")
        row = c.execute(
            """select sha,bytes,footer_size,footer_hash,rg,chunks,origin,received,approved
            from tracked_changes where source=? and symbol=? and session=? and received<=?
            order by received desc limit 1""",
            [source, feed.symbol, end, as_of],
        ).fetchone()
    if not row or row[-1] > as_of:
        raise ValueError("No approved observation at decision")
    sha, size, n, footer, group, chunks, origin, received, approved = row
    path = lake.data / "main" / "tracked" / (sha + ".parquet")
    _allow(lake, source, feed.symbol, [end], fields)
    data = read_groups(path, size, n, footer, {group: json.loads(chunks)}, fields)
    _allow(lake, source, feed.symbol, [end], fields)
    return dict(data.to_pylist()[0], origin=origin, received=received, approved=approved)


def audit(lake, c):
    """Append-only metadata covers every retained observation, including superseded rows."""
    folder = lake.data / "main" / "tracked"
    if "tracked_changes" not in {r[0] for r in c.execute("show tables").fetchall()}:
        return folder, set()
    rows = c.execute("select source,symbol,session,sha,bytes from tracked_changes").fetchall()

    def check():
        for source, symbol, t, _, _ in rows:
            fields = FIELDS[:-1] if source.startswith("tracked/qq/") else FIELDS
            _allow(lake, source, symbol, [t], fields)

    check()
    files = {sha: size for _, _, _, sha, size in rows}
    for sha, size in files.items():
        path = folder / (sha + ".parquet")
        require_object(path, size)
        if digest(path.read_bytes()) != sha:
            raise ValueError("Changed tracked file")
    check()
    return folder, set(files)
