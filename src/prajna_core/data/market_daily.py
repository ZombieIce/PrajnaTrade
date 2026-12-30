"""Offline, explicitly permitted whole-file admission. No provider fallback."""

import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from prajna_core.data.daily_lake import Shard
from prajna_core.data.daily_parquet import MINUTE_SCHEMA, SCHEMA, provided


@dataclass(frozen=True)
class Listing:
    first: date
    last: date | None = None


def trading_days(sessions, listings, suspended):
    """Intersect a verified open calendar with inclusive listing spans and known halts."""
    if not sessions or tuple(sorted(set(sessions))) != sessions or not listings:
        raise ValueError("Invalid exchange calendar or universe")
    plan = {}
    halts = set(suspended)
    for code, span in listings.items():
        if span.last is not None and span.first > span.last:
            raise ValueError("Invalid listing")
        days = []
        for d in sessions:
            if span.first <= d and (span.last is None or d <= span.last):
                if (code, d) in halts:
                    halts.remove((code, d))
                else:
                    days.append(d)
        if days:
            plan[code] = tuple(days)
    if halts:
        raise ValueError("Suspension outside listing or calendar")
    return plan


def stock_cash_e4(values):
    """Round Quark stock turnover once, retaining the common e4 storage unit."""
    cents = pc.round(pc.multiply(values, 100.0))
    # Whole cents roundtrip exactly in this range. Resolve the rest from source decimals.
    adjust = pc.or_(pc.not_equal(pc.divide(cents, 100.0), values), pc.greater_equal(cents, 2**52))
    cents = cents.cast(pa.int64())
    if pc.any(adjust).as_py():
        exact = [
            int(Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
            for v in pc.filter(values, adjust).to_pylist()
        ]
        cents = pc.replace_with_mask(cents, adjust.combine_chunks(), pa.array(exact, pa.int64()))
    return pc.multiply_checked(cents, 100)


def _scale(values, factor):
    scaled = pc.multiply(values, float(factor))
    rounded = pc.round(scaled)
    restored = pc.divide(rounded, float(factor))
    valid = pc.equal(restored, values)
    if not pc.all(valid).as_py():
        raise ValueError("Unsupported source precision")
    return rounded.cast(pa.int64())


def canonical_bars(raw, expected, index, intraday=False, *, stock=False):
    prices = ["open", "high", "low", "close", "volume", "amount"]
    keys = [("date", pa.date32())] if index else [("ts", pa.int64()), ("symbol", pa.string())]
    schema = pa.schema(keys + [(k, pa.float64()) for k in prices])
    if (
        sorted(raw.column_names) != sorted(schema.names)
        or raw.select(schema.names).schema != schema
        or any(c.null_count for c in raw.columns)
    ):
        raise ValueError("Unexpected source schema or nulls")
    if index:
        code = next(iter(expected))
        symbols = pa.repeat(code, len(raw))
        dates = raw["date"]
    elif intraday:
        symbols = raw["symbol"]
        dates = raw["ts"].cast(pa.timestamp("ms", tz="UTC")).cast(pa.timestamp("us", tz="UTC"))
    else:
        symbols = raw["symbol"]
        dates = raw["ts"].cast(pa.timestamp("ms")).cast(pa.date32())
        if not pc.all(pc.equal(raw["ts"], dates.cast(pa.timestamp("ms")).cast(pa.int64()))).as_py():
            raise ValueError("Expected UTC midnight")
    columns = [symbols, dates] + [
        stock_cash_e4(raw[k])
        if stock and k == "amount"
        else _scale(raw[k], 1 if k == "volume" else 10000)
        for k in prices
    ]
    if stock:
        shares = columns[-2]
        if not pc.all(pc.greater(shares, 0)).as_py():
            raise ValueError("Invalid stock volume")
        lots = pc.round_to_multiple(shares, multiple=100, round_mode="half_up")
        # When actual shares are supplied, validate them before losing the odd lot.
        high, low, cash = columns[3], columns[4], columns[-1]
        exact = pc.and_(
            pc.greater_equal(cash, pc.multiply_checked(low, shares)),
            pc.less_equal(cash, pc.multiply_checked(high, shares)),
        )
        if not pc.all(pc.or_(pc.equal(lots, shares), exact)).as_py():
            raise ValueError("Inconsistent unrounded stock turnover")
        columns[-2] = lots
    return pa.Table.from_arrays(columns, schema=MINUTE_SCHEMA if intraday else SCHEMA)


def _normalized(raw, expected, index, intraday=False, *, stock=False):
    table = canonical_bars(raw, expected, index, intraday, stock=stock).sort_by(
        [("symbol", "ascending"), ("session", "ascending")]
    )
    if len(table) != sum(map(len, expected.values())):
        raise ValueError("Incomplete source coverage")
    offset = 0
    for code, days in sorted(expected.items()):
        block = table.slice(offset, len(days))
        if not pc.all(pc.equal(block["symbol"], code)).as_py() or block[
            "session"
        ].to_pylist() != list(days):
            raise ValueError("Unexpected, missing or duplicate keys")
        yield code, days, block
        offset += len(days)


def ingest_bars(
    lake, path, sha256, expected, *, source, part, permit, public, received, approved, replaces=None
):
    """The intake permit covers the entire original. Downstream scope is separate."""
    index = source == "quark-index-1d"
    if (
        not expected
        or source not in {"quark-stock-1d", "quark-index-1d", "etf-raw-1d"}
        or (index and len(expected) != 1)
        or any(c.startswith("INDEX:") != index for c in expected)
    ):
        raise ValueError("Unexpected instrument family")
    if lake._type is not date:
        raise ValueError("Expected daily table")
    return _ingest(
        lake,
        path,
        sha256,
        expected,
        source,
        part,
        permit,
        public,
        received,
        approved,
        replaces,
        lambda data: _normalized(
            pq.ParquetFile(pa.BufferReader(data)).read(use_threads=False),
            expected,
            index,
            stock=source == "quark-stock-1d",
        ),
    )


def _parts(part, blocks):
    """Calendar days from a mixed minute file can be admitted independently."""
    for code, days, block in blocks:
        if type(days[0]) is date:
            yield f"{part}/{code}", code, days, block
            continue
        offset = 0
        for day, items in groupby(days, key=lambda t: t.date()):
            stamps = tuple(items)
            yield (
                f"{part}/{code}@{day}",
                code,
                stamps,
                None if block is None else block.slice(offset, len(stamps)),
            )
            offset += len(stamps)


def write_projection(block, target):
    pq.write_table(
        block,
        target,
        row_group_size=1,
        write_statistics=False,
        use_dictionary=False,
        compression="NONE",
    )
    return hashlib.sha256(target.read_bytes()).hexdigest()


def _ingest(
    lake,
    path,
    sha256,
    expected,
    source,
    part,
    permit,
    public,
    received,
    approved,
    replaces,
    normalize,
):
    if permit(source, part, sha256) is not True:
        raise PermissionError("No original-file permission")
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected regular source file")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("Source digest mismatch")
    with lake.connect() as conn:
        prior = {
            key: (digest, size, origin)
            for key, digest, size, origin in conn.execute(
                f"""select distinct part,sha,bytes,origin from {lake.coverage_table}
               where source=? and origin in (?,?)""",
                [source, sha256, replaces],
            ).fetchall()
        }
    requested = list(_parts(part, ((k, v, None) for k, v in expected.items())))
    replay = all(key in prior and prior[key][2] == sha256 for key, *_ in requested)
    blocks = requested if replay else _parts(part, normalize(data))
    with TemporaryDirectory(dir=lake.root) as temp:
        items = []
        for key, code, days, block in blocks:
            if not all(lake.scope(source, code, d, provided(source)) is True for d in days):
                raise PermissionError("Daily access denied")
            if key in prior:
                digest, size, _ = prior[key]
                target = lake.object_path(digest)
                if not replay:
                    lake.verify_object(digest, size)
                    if pq.ParquetFile(target).read(use_threads=False).equals(block):
                        block = None
            elif replay:
                raise ValueError("Conflicting delivery")
            if block is not None:
                target = Path(temp) / f"{len(items)}.parquet"
                digest = write_projection(block, target)
            shard = Shard(
                source,
                key,
                code,
                days,
                target.stat().st_size,
                digest,
                public,
                received,
                approved,
                sha256,
            )
            items.append((shard, target))
        return lake.publish_batch(items, replaces=replaces, permit=permit)


def ingest_etf(
    lake, path, sha256, symbol, days, *, part, received, approved, permit, replaces=None
):
    """Captured raw Tencent OHLCV. The receipt is the earliest provable availability."""
    from prajna_core.adapters.a_stock_data import parse_tencent_window

    code, venue = symbol.split(".")
    if not days or lake._type is not date or venue not in {"XSHG", "XSHE"}:
        raise ValueError("Expected ETF daily dates")

    def decode(data):
        rows = parse_tencent_window(
            data,
            {"XSHG": "SSE", "XSHE": "SZSE"}[venue],
            code,
            str(days[0]),
            str(days[-1]),
            etf=True,
        )
        if tuple(date.fromisoformat(row["date"]) for row in rows) != days:
            raise ValueError("Incomplete ETF coverage")
        prices = [
            _scale(pa.array([r[k] for r in rows]), 10000) for k in ("open", "high", "low", "close")
        ]
        columns = [
            pa.repeat(symbol, len(days)),
            pa.array(days),
            *prices,
            pa.array([r["volume"] for r in rows]),
            pa.nulls(len(days), pa.int64()),
        ]
        yield symbol, days, pa.Table.from_arrays(columns, schema=SCHEMA)

    return _ingest(
        lake,
        path,
        sha256,
        {symbol: days},
        "tencent-etf-1d",
        part,
        permit,
        received,
        received,
        approved,
        replaces,
        decode,
    )


normalized_bars = _normalized
ingest_delivery = _ingest
