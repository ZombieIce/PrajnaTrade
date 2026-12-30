"""One approved g4day packet per session, including non-trading observations."""

import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa

from prajna_core.adapters import legacy_v1
from prajna_core.data.daily_lake import TDX, Shard, file_digest
from prajna_core.data.daily_parquet import A_SHARE, FIELDS, SCHEMA, require_object
from prajna_core.data.daily_parquet import digest as byte_digest
from prajna_core.data.market_daily import write_projection
from prajna_core.data.stock_month import write_market
from prajna_core.data.stock_year import ensure_market

VENUES = {"XSHG": "SSE", "XSHE": "SZSE", "XBSE": "BSE"}
ALIASES = {"INDEX:000001.XSHG": ("SSE", "999999"), "INDEX:000300.XSHG": ("SZSE", "399300")}


def decode(raw, day, stocks, funds, indices):
    """Only the trusted intake operator can specify a dated, authorized security master."""
    targets = {}
    codes = {}
    if (
        not stocks
        or not all(re.fullmatch(A_SHARE, s) for s in stocks)
        or not all(re.fullmatch(r"(5\d{5}\.XSHG|1[56]\d{4}\.XSHE)", s) for s in funds)
        or not set(indices) <= ALIASES.keys()
    ):
        raise ValueError("Unsupported TDX instrument")
    for symbol in (*stocks, *funds, *indices):
        code, venue = symbol.removeprefix("INDEX:").split(".")
        key = VENUES[venue], code
        if key in codes:
            raise ValueError("Duplicate TDX instrument")
        codes[key] = symbol
        targets.setdefault(key[0], set()).add(key[1])
        if symbol in ALIASES:
            ex, code = ALIASES[symbol]
            targets.setdefault(ex, set()).add(code)
    rows = legacy_v1.parse_tdx_daily_package(raw, str(day), targets, inventory=True)
    facts = {}
    bars = {}
    for key, symbol in sorted(codes.items(), key=lambda pair: pair[1]):
        row = rows.get(key)
        if symbol in ALIASES and rows.get(ALIASES[symbol]) != row:
            raise ValueError("Missing or conflicting index alias")
        if row is None:
            facts[symbol] = ("missing", None)
            continue
        ref = _scaled(row["price_reference"])
        state = row.get("status", "priced")
        if state == "priced":
            op, hi, lo, cl, amount = (
                _scaled(row[k]) for k in ("open", "high", "low", "close", "amount")
            )
            vol = row["volume"]
            if not (
                ref > 0
                and 0 < lo <= min(op, cl) <= max(op, cl) <= hi
                and 0 < vol < 2**63
                and 0 < amount < 2**63
                and amount % 100 == 0
                and (symbol in indices or lo * vol <= amount <= hi * vol)
            ):
                state = "invalid_price_or_unit"
            else:
                bars[symbol] = dict(
                    symbol=symbol,
                    session=day,
                    open_e4=op,
                    high_e4=hi,
                    low_e4=lo,
                    close_e4=cl,
                    volume=vol,
                    amount_e4=amount,
                )
        facts[symbol] = state, ref
    return bars, facts


def _scaled(value):
    return int(Decimal(str(value)) * 10000)


def publish_day(
    lake,
    path,
    day,
    sha,
    received,
    approved,
    *,
    stocks,
    previous_session,
    exact,
    permit,
    evidence,
    funds=(),
    indices=(),
    replaces=None,
):
    """Publish a packet and the requested shared projections in the same B transaction.

    The permit covers this packet and its dated universe/calendar evidence. The
    operator must separately authorize each delivered security in lake.scope.
    """
    stocks = tuple(stocks)
    universe = sorted([*stocks, *funds, *indices])
    exact = sorted(set(exact) | set(funds) | set(indices))
    if (
        type(day) is not date
        or type(previous_session) is not date
        or previous_session >= day
        or not re.fullmatch("[a-f0-9]{64}", sha)
        or not re.fullmatch("[a-f0-9]{64}", evidence)
        or received.utcoffset() is None
        or approved.utcoffset() is None
        or not set(exact) <= set(universe)
        or not lake.closed(day) <= received <= approved <= datetime.now(UTC)
    ):
        raise ValueError("Invalid TDX delivery")

    def check():
        if (
            permit(TDX, str(day), sha) is not True
            or permit(TDX, f"{day}/universe", evidence) is not True
            or (replaces is not None and permit(TDX, str(day), replaces) is not True)
            or not all(lake.scope(TDX, s, day, FIELDS) is True for s in universe)
        ):
            raise PermissionError("TDX intake denied")

    check()
    folder = lake.data / "main" / "tdx_packets"
    with lake.writer(), lake.connect() as c, TemporaryDirectory(dir=lake.root) as temp:
        c.execute("begin")
        ensure_market(c)
        c.execute("""create table if not exists tdx_packets(session date,origin varchar,bytes bigint,
        received timestamptz,approved timestamptz,evidence varchar,exact varchar,previous_session date);
        create table if not exists tdx_facts(session date,symbol varchar,status varchar,reference_e4 bigint)""")
        previous = c.execute(
            "select origin,bytes,received,approved,evidence,exact,previous_session from tdx_packets where session=?",
            [day],
        ).fetchone()
        old = c.execute(
            "select session,sha,bytes,origin from market_days where session=?", [day]
        ).fetchall()
        tables = {r[0] for r in c.execute("show tables").fetchall()}
        if "stock_intake" in tables:
            annual = c.execute(
                "select assessment from stock_intake where yr=?", [day.year]
            ).fetchone()
            if annual and str(day) <= json.loads(annual[0])["last"]:
                raise ValueError("Cannot replace another daily source")
        if c.execute(
            "select 1 from coverage where session=? and source<>? and symbol in (select unnest(?)) limit 1",
            [day, TDX, universe],
        ).fetchone():
            raise ValueError("Conflicting projection source")
        if old and (not previous or old[0][3] != previous[0]):
            raise ValueError("Cannot replace another daily source")
        existing = {}
        if previous:
            prior = folder / (previous[0] + ".zip")
            if permit(TDX, str(day), previous[0]) is not True:
                raise PermissionError("Previous packet denied")
            require_object(prior, previous[1])
            if file_digest(prior) != previous[0]:
                raise ValueError("Changed previous packet")
            for _, digest, size, _ in old:
                obj = lake.data / "main" / "market" / (digest + ".parquet")
                require_object(obj, size)
                if file_digest(obj) != digest:
                    raise ValueError("Changed TDX market file")
            saved = c.execute(
                "select symbol from tdx_facts where session=? order by symbol", [day]
            ).fetchall()
            if (
                previous_session != previous[6]
                or not old
                or universe != [r[0] for r in saved]
                or not set(exact) <= json.loads(previous[5]).keys()
                or evidence != previous[4]
            ):
                raise ValueError("Changed packet scope")
            exact = sorted(json.loads(previous[5]))
            for code, digest, size, origin in c.execute(
                "select symbol,sha,bytes,origin from coverage where session=? and source=?",
                [day, TDX],
            ).fetchall():
                if origin != previous[0] or code in existing:
                    raise ValueError("Changed TDX projection")
                lake.verify_object(digest, size)
                existing[code] = digest
            if existing != {s: h for s, h in json.loads(previous[5]).items() if h}:
                raise ValueError("Incomplete TDX projections")
            if previous[0] == sha:
                if received != previous[2] or file_digest(path) != sha:
                    raise ValueError("Conflicting packet replay")
                check()
                return c.execute("select max(snapshot_id) from dl.snapshots()").fetchone()[0]
            if previous[0] != replaces or received <= previous[2] or approved <= previous[3]:
                raise ValueError("Expected a later same-source revision")
        elif replaces is not None:
            raise ValueError("No previous TDX delivery")
        _, (bars, facts) = lake.store_object(
            folder / (sha + ".zip"),
            path,
            path.stat().st_size,
            sha,
            lambda p: decode(p.read_bytes(), day, stocks, funds, indices),
        )
        stock_set = set(stocks)
        members = [s for s in bars if s in stock_set]
        if not members:
            raise ValueError("No admissible stock prices")
        table = pa.Table.from_pylist([bars[s] for s in members], schema=SCHEMA)
        write_market(lake, c, {day: table}, {day: members}, old, sha, approved)
        if previous:
            c.execute("delete from tdx_packets where session=?", [day])
            c.execute("delete from tdx_facts where session=?", [day])
        changed, added = [], []
        projected = dict.fromkeys(exact)
        for symbol in exact:
            if symbol not in bars:
                if symbol in existing:
                    c.execute("delete from daily where session=? and symbol=?", [day, symbol])
                    c.execute(
                        "delete from coverage where session=? and symbol=? and source=?",
                        [day, symbol, TDX],
                    )
                continue
            part, target = _projection(temp, bars[symbol], received, approved, sha)
            projected[symbol] = part.sha256
            batch = changed if symbol in existing else added
            batch.append((part, target))
        c.execute(
            "insert into tdx_packets values(?,?,?,?,?,?,?,?)",
            [
                day,
                sha,
                path.stat().st_size,
                received,
                approved,
                evidence,
                json.dumps(projected),
                previous_session,
            ],
        )
        c.execute(
            "insert into tdx_facts select ?,unnest(?),unnest(?),unnest(?::bigint[])",
            [day, universe, [facts[s][0] for s in universe], [facts[s][1] for s in universe]],
        )
        for batch, expected in ((changed, replaces), (added, None)):
            if batch:
                lake.stage_batch(c, batch, replaces=expected, permit=permit)
        check()
        c.execute("commit")
        return c.execute("select max(snapshot_id) from dl.snapshots()").fetchone()[0]


def _projection(temp, bar, received, approved, origin):
    symbol, day = bar["symbol"], bar["session"]
    target = Path(temp) / (symbol + ".parquet")
    sha = write_projection(pa.Table.from_pylist([bar], schema=SCHEMA), target)
    return Shard(
        TDX,
        f"{day}/{symbol}",
        symbol,
        (day,),
        target.stat().st_size,
        sha,
        None,
        received,
        approved,
        origin,
    ), target


def select_packet(lake, day, sha, symbols, *, permit):
    """Trusted intake only. Add newly authorized shared slices from the retained packet."""
    with lake.writer(), lake.connect() as c, TemporaryDirectory(dir=lake.root) as temp:
        c.execute("begin")
        row = c.execute(
            "select bytes,received,approved,evidence,exact from tdx_packets where session=? and origin=?",
            [day, sha],
        ).fetchone()
        if not row:
            raise ValueError("Missing pinned packet")
        n, received, approved, proof, metadata = row
        projected = json.loads(metadata)

        def check():
            if (
                permit(TDX, str(day), sha) is not True
                or permit(TDX, f"{day}/universe", proof) is not True
                or not all(lake.scope(TDX, s, day, FIELDS) is True for s in symbols)
            ):
                raise PermissionError("Projection intake denied")

        check()
        needed = set(symbols) - projected.keys()
        if any(s in projected and not projected[s] for s in symbols):
            raise ValueError("No eligible packet price")
        if not needed:
            return
        admitted = c.execute(
            "select symbol from tdx_facts where session=? and status='priced' and symbol in (select unnest(?))",
            [day, sorted(needed)],
        ).fetchall()
        if {s for (s,) in admitted} != needed:
            raise ValueError("Missing packet evidence")
        path = lake.data / "main" / "tdx_packets" / (sha + ".zip")
        require_object(path, n)
        raw = path.read_bytes()
        if byte_digest(raw) != sha:
            raise ValueError("Changed packet")
        bars, _ = decode(raw, day, needed, (), ())
        if set(bars) != needed:
            raise ValueError("Inconsistent TDX observations")
        items = [_projection(temp, b, received, approved, sha) for b in bars.values()]
        projected.update({p.symbol: p.sha256 for p, _ in items})
        c.execute("update tdx_packets set exact=? where session=?", [json.dumps(projected), day])
        lake.stage_batch(c, items, permit=permit)
        check()
        c.execute("commit")
