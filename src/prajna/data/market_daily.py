"""Offline, explicitly permitted whole-file admission. No provider fallback."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from prajna.data.daily_lake import Shard
from prajna.data.daily_parquet import DUAL, MINUTE_SCHEMA, SCHEMA, provided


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


def normalized_bars(raw, expected, index, intraday=False, *, stock=False):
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
    return ingest_delivery(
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
        lambda data: normalized_bars(
            pq.ParquetFile(pa.BufferReader(data)).read(use_threads=False),
            expected,
            index,
            stock=source == "quark-stock-1d",
        ),
    )


def _parts(part, blocks, dated_parts=False):
    """Calendar days from a mixed minute file can be admitted independently."""
    for code, days, block in blocks:
        if type(days[0]) is date:
            prefix = f"{part}@{days[0]}" if dated_parts else part
            yield f"{prefix}/{code}", code, days, block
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


def ingest_delivery(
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
    *,
    origin=None,
    dated_parts=False,
):
    if permit(source, part, sha256) is not True:
        raise PermissionError("No original-file permission")
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected regular source file")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("Source digest mismatch")
    if origin is not None:
        sha256 = origin
    with lake.connect() as conn:
        prior = {
            key: (digest, size, origin)
            for key, digest, size, origin in conn.execute(
                f"""select distinct part,sha,bytes,origin from {lake.coverage_table}
               where source=? and origin in (?,?)""",
                [source, sha256, replaces],
            ).fetchall()
        }
    requested = list(_parts(part, ((k, v, None) for k, v in expected.items()), dated_parts))
    replay = all(key in prior and prior[key][2] == sha256 for key, *_ in requested)
    blocks = requested if replay else _parts(part, normalize(data), dated_parts)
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


def _tencent(data, code, venue, days):
    """Decode only captured unadjusted ETF rows, converting lots to exact shares."""
    pattern = {"XSHG": r"51[0-9]{4}|56[0-9]{4}|588[0-9]{3}", "XSHE": r"15[89][0-9]{3}"}
    if not re.fullmatch(pattern[venue], code):
        raise ValueError("Unsupported Tencent ETF")
    symbol = ("sh" if venue == "XSHG" else "sz") + code
    payload = json.loads(data, parse_float=Decimal)
    feeds = payload.get("data") if isinstance(payload, dict) else None
    if (not isinstance(feeds, dict) or set(feeds) != {symbol} or type(payload.get("code")) is not int
            or payload["code"] != 0 or not isinstance(feeds[symbol], dict)):
        raise ValueError("Tencent response identity mismatch")
    raw = feeds[symbol].get("day")
    if not isinstance(raw, list) or len(raw) >= 640 or len(raw) != len(days):
        raise ValueError("Expected complete unadjusted Tencent coverage")
    rows = {}
    for fields in raw:
        if not isinstance(fields, list) or len(fields) < 6 or not isinstance(fields[0], str):
            raise ValueError("Malformed Tencent row")
        day = date.fromisoformat(fields[0])
        try:
            values = [Decimal(str(v)) for v in fields[1:6]]
        except InvalidOperation as error:
            raise ValueError("Invalid Tencent decimal") from error
        if not all(v.is_finite() for v in values):
            raise ValueError("Non-finite Tencent observation")
        op, cl, hi, lo, lots = values
        if (day.isoformat() != fields[0] or day in rows or not 0 < lo <= min(op, cl) <= max(op, cl) <= hi
                or hi >= 10**15 or not 0 <= lots < 10**17):
            raise ValueError("Invalid or duplicate Tencent OHLCV")
        # Reject rather than rounding hidden precision through binary floats.
        units = []
        for value, digits in zip((op, hi, lo, cl, lots), (4, 4, 4, 4, 2), strict=True):
            n = int(value.scaleb(digits))
            if n >= 2**63 or Decimal(n).scaleb(-digits) != value:
                raise ValueError("Unsupported Tencent precision or volume")
            units.append(n)
        rows[day] = units
    if tuple(sorted(rows)) != days:
        raise ValueError("Incomplete ETF coverage")
    return [rows[d] for d in days]


def _confirm_daily(raw, code, day, prices):
    """THS single_kline actual day_1. Vendor bar stamp identifies the day, never visibility."""
    payload = json.loads(raw, parse_float=Decimal)
    try:
        series = payload["data"]["quote_data"]
        (quote,) = series
        (bar,) = quote["value"]
        stamp, *values = bar
        if (type(payload["status_code"]) is not int or payload["status_code"] != 0
                or str(quote["code"]) != code or str(quote["market"]) != ("36" if code.startswith("15") else "20")
                or quote["data_fields"] != ["1", "7", "8", "9", "11", "13", "19"]
                or not isinstance(bar, list) or len(bar) != 7 or type(stamp) is not int
                or datetime.fromtimestamp(stamp / 1000, ZoneInfo("Asia/Shanghai")).date() != day):
            raise ValueError("Unexpected THS daily identity")
        op, hi, lo, cl, volume = (Decimal(str(v)) for v in values[:5])
        amount = Decimal(str(values[5])) if values[5] not in (None, "") else Decimal(0)
    except (KeyError, TypeError, InvalidOperation, OverflowError) as exc:
        raise ValueError("Malformed THS daily capture") from exc
    if (not amount.is_finite() or amount < 0 or not all(v.is_finite() for v in (op, hi, lo, cl, volume))
            or volume != prices[-1] or (op, hi, lo, cl) != tuple(Decimal(x).scaleb(-4) for x in prices[:4])):
        raise ValueError("Conflicting dual daily evidence")


def ingest_etf(
    lake, path, sha256, symbol, days, *, part, received, approved, permit, replaces=None, confirmation=None
):
    """Captured raw Tencent OHLCV. The receipt is the earliest provable availability."""
    code, venue = symbol.split(".")
    if not days or lake._type is not date or venue not in {"XSHG", "XSHE"}:
        raise ValueError("Expected ETF daily dates")

    origin = None
    if confirmation is not None:
        file, proof, origin = confirmation
        if len(days) != 1 or permit("ths-etf-1d", part, proof) is not True:
            raise PermissionError("Invalid THS scope")
        raw = file.read_bytes()
        if hashlib.sha256(raw).hexdigest() != proof:
            raise ValueError("Changed THS receipt")

    def decode(data):
        rows = _tencent(data, code, venue, days)
        if confirmation is not None:
            _confirm_daily(raw, code, days[0], rows[0])
        columns = [
            pa.repeat(symbol, len(days)),
            pa.array(days),
            *(pa.array(column, pa.int64()) for column in zip(*rows, strict=True)),
            pa.nulls(len(days), pa.int64()),
        ]
        yield symbol, days, pa.Table.from_arrays(columns, schema=SCHEMA)

    return ingest_delivery(
        lake,
        path,
        sha256,
        {symbol: days},
        DUAL if confirmation is not None else "tencent-etf-1d",
        part,
        permit,
        received,
        received,
        approved,
        replaces,
        decode,
        origin=origin,
    )


def ingest_status(lake, symbol, days, suspended, *, received, approved, evidence, permit, replaces=None):
    """Admit independently reviewed exchange status. Never infer it from price or volume."""
    from prajna.data.daily_parquet import file_digest, qualified
    from prajna.data.price_columns import PRICE_SCHEMA, STATUS, encode

    code = qualified(symbol)
    days = tuple(days)
    if not days or not re.fullmatch("[0-9a-f]{64}", evidence):
        raise ValueError("Missing exchange status evidence")
    part = f"{symbol}/{days[0]}/{days[-1]}"
    if permit(STATUS, part, evidence) is not True:
        raise PermissionError("Exchange evidence unavailable")
    rows = []
    for day, flag in zip(days, suspended, strict=True):
        if type(flag) is not bool:
            raise ValueError("Missing exchange trading status")
        row = dict(symbol=code, session=day)
        row.update(encode(dict(symbol=symbol, source=STATUS, session=str(day), field="suspended",
                               value=flag, reason="observed", evidence=evidence,
                               system=dict(queryable_observed_by=approved.isoformat()))))
        rows.append(row)
    with TemporaryDirectory(dir=lake.root) as stage:
        path = Path(stage) / "status.parquet"
        pq.write_table(pa.Table.from_pylist(rows, schema=PRICE_SCHEMA), path, row_group_size=1,
                       write_statistics=False)
        item = Shard(STATUS, part, code, days, path.stat().st_size, file_digest(path),
                     received, received, approved, evidence)
        return lake.publish_batch([(item, path)], permit=permit, replaces=replaces)
