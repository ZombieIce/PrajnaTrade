"""Canonical daily shards. Never let a result filter stand in for bounded I/O."""

import hashlib
import io
import json
import os
import re
import stat
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from prajna.contracts.schema import digest as fingerprint
from prajna.data.column_io import PRICE_FIELDS, disable_readahead
from prajna.data.etf_threshold_model import assumed_daily_cell
from prajna.data.price_columns import ETF_SOURCES, PRICE_SCHEMA, STATUS, decode
from prajna.market.pit import observed_signal_clock, observed_signal_cutoff, session_cutoff

FIELDS = ("open_e4", "high_e4", "low_e4", "close_e4", "volume", "amount_e4")
A_SHARE = r"([03][0-9]{5}[.]XSHE|6[0-9]{5}[.]XSHG|920[0-9]{3}[.]XBSE)"
SCHEMA = pa.schema(
    [("symbol", pa.string()), ("session", pa.date32())] + [(k, pa.int64()) for k in FIELDS]
)


MINUTE_SCHEMA = SCHEMA.set(1, pa.field("session", pa.timestamp("us", tz="UTC")))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def require_object(path: Path, size: int):
    meta = path.lstat()
    if (
        not stat.S_ISREG(meta.st_mode)
        or meta.st_nlink != 1
        or meta.st_size != size
        or meta.st_mode & 0o222
        or path.resolve() != path
    ):
        raise ValueError("Invalid immutable daily object")
    return meta


def _footer(stream, size):
    stream.seek(size - 8)
    trailer = stream.read(8)
    length = int.from_bytes(trailer[:4], "little") + 8
    if trailer[4:] != b"PAR1" or length > size - 4:
        raise ValueError("Invalid daily footer")
    stream.seek(size - length)
    return stream.read(length)


DUAL = "tencent-ths-etf-1d"


def provided(source):
    if source == STATUS:
        return ("suspended",)
    if source in ETF_SOURCES:
        return PRICE_FIELDS
    return FIELDS[:-1] if source in ("tencent-etf-1d", DUAL) else FIELDS


def block_key(symbol, day, values):
    """Bind an annual exception to one exact canonical bar."""
    return digest(json.dumps([symbol, str(day), *values]).encode())


def chunk_index(f, group, names, limit):
    chunks = {}
    for j, name in enumerate(names):
        col = group.column(j)
        # A single-row min/max would disclose an unrequested price in the shared footer.
        if col.is_stats_set:
            raise ValueError("Daily footer statistics expose other sessions")
        start = col.dictionary_page_offset if col.has_dictionary_page else col.data_page_offset
        length = col.total_compressed_size
        if col.file_path or start < 4 or start + length > limit:
            raise ValueError("External or invalid column chunk")
        f.seek(start)
        chunks[name] = (start, length, digest(f.read(length)))
    return chunks


def market_index(path, names=None):
    size = path.stat().st_size
    with path.open("rb") as f:
        footer = _footer(f, size)
        meta = pq.read_metadata(pa.BufferReader(b"PAR1" + footer))
        return (
            len(footer),
            digest(footer),
            [
                json.dumps(
                    chunk_index(f, meta.row_group(i), names or SCHEMA.names, size - len(footer))
                )
                for i in range(meta.num_row_groups)
            ],
        )


def index_shard(path, symbol, days, source, *, block_rows=None, approved=None):
    """Validate once on admission. Offsets are for plain Arrow column chunks."""
    with path.open("rb") as f:
        footer = _footer(f, path.stat().st_size)
        reader = pq.ParquetFile(f)
        intraday = isinstance(days[0], datetime)
        schema = MINUTE_SCHEMA if intraday else SCHEMA
        if source in ETF_SOURCES:
            schema = PRICE_SCHEMA
        if reader.schema_arrow != schema or reader.num_row_groups != len(days):
            raise ValueError("Expected canonical daily schema and one group per session")
        if reader.schema_arrow.metadata:
            raise ValueError("Unexpected custom metadata in daily shard")
        index = []
        for i, day in enumerate(days):
            group = reader.metadata.row_group(i)
            if group.num_rows != 1:
                raise ValueError("Unbounded daily row group")
            row = reader.read_row_group(i, use_threads=False).to_pylist()[0]
            if row["symbol"] != symbol or row["session"] != day:
                raise ValueError("Source calendar or symbol mismatch")
            chunks = {}
            if schema == PRICE_SCHEMA:
                if source == STATUS and any(v is not None for k, v in row.items() if k.startswith("etf_")):
                    raise ValueError("Exchange status cannot supply a price")
                for field in provided(source):
                    visible = row[field+"_visible"]
                    if visible is not None and (approved is None or visible > approved):
                        raise ValueError("ETF observation not yet queryable at approval")
                    cell = decode(row, field)
                    if source == "archive-etf-price":
                        validate_cell(cell, symbol, day, field)
                    elif (cell["source"] != source or cell["session"] != str(day)
                          or qualified(cell["symbol"]) != symbol or not row[field+"_visible"]
                          or cell["reason"] != ("missing_row" if row[field] is None else "observed")
                          or (field == "suspended" and row[field] is None)):
                        raise ValueError("Invalid synthetic ETF evidence")
            else:
                op, hi, lo, cl, vol, amount = (row[k] for k in FIELDS)
                if None in (op, hi, lo, cl, vol) or not 0 < lo <= min(op, cl) <= max(op, cl) <= hi:
                    raise ValueError("Invalid daily prices or units")
                if source in ("tencent-etf-1d", DUAL):
                    valid = not intraday and vol > 0 and amount is None
                elif intraday:
                    valid = (
                        amount is not None and vol >= 0 and amount >= 0 and (vol > 0 or amount == 0)
                    )
                elif source == "quark-stock-1d":
                    # Pre-quantized volume can differ by strictly less than one lot.
                    valid = (
                        amount is not None
                        and amount > 0
                        and amount % 100 == 0
                        and re.fullmatch(A_SHARE, symbol)
                        and vol >= 0
                        and vol % 100 == 0
                    )
                    if valid and block_rows is None:
                        valid = lo * max(1, vol - 50) <= amount <= hi * (vol + 49)
                    elif valid and (symbol, day) in block_rows:
                        key = block_key(symbol, day, (op, hi, lo, cl, vol, amount))
                        label, expected = block_rows[symbol, day]
                        if key != expected:
                            raise ValueError("Changed annual exception")
                        chunks[label] = True
                    elif valid:
                        valid = (
                            lo * (vol - 100) < amount < hi * (vol + 100)
                            if vol
                            else lo <= amount <= hi * 49
                        )
                else:
                    valid = (
                        amount is not None
                        and vol > 0
                        and amount > 0
                        and (symbol.startswith("INDEX:") or lo * vol <= amount <= hi * vol)
                    )
                if not valid:
                    raise ValueError("Invalid daily prices or units")
            chunks.update(chunk_index(f, group, schema.names, path.stat().st_size - len(footer)))
            index.append(json.dumps(chunks))
        return len(footer), digest(footer), index


class _CheckedChunks(io.RawIOBase):
    """Serve only the exact approved byte ranges to Arrow, without read-ahead."""

    def __init__(self, stream, permitted):
        self.stream = stream
        self.permitted = permitted

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.stream.tell()

    def seek(self, offset, whence=0):
        return self.stream.seek(offset, whence)

    def read(self, size=-1):
        expected = self.permitted.get((self.tell(), size))
        if expected is None:
            raise PermissionError("Out-of-scope daily bytes")
        data = self.stream.read(size)
        if digest(data) != expected:
            raise ValueError("Daily content mismatch")
        return data


def read_groups(path, size, footer_length, footer_hash, groups, fields):
    before = require_object(path, size)
    with path.open("rb", buffering=0) as f:
        if not os.path.samestat(before, os.fstat(f.fileno())):
            raise ValueError("Daily object changed")
        disable_readahead(f.fileno())
        f.seek(size - footer_length)
        footer = f.read(footer_length)
        if digest(footer) != footer_hash:
            raise ValueError("Daily footer mismatch")
        metadata = pq.read_metadata(pa.BufferReader(b"PAR1" + footer))
        permitted = {}
        for chunks in groups.values():
            for name in fields:
                start, length, sha = chunks[name]
                permitted[start, length] = sha
        stream = _CheckedChunks(f, permitted)
        reader = pq.ParquetFile(stream, metadata=metadata, pre_buffer=False)
        data = reader.read_row_groups(list(groups), columns=list(fields), use_threads=False)
    after = require_object(path, size)
    if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
        raise ValueError("Daily object changed")
    return data


def qualified(symbol):
    if not re.fullmatch(r"[15][0-9]{5}", symbol):
        raise ValueError("Expected a listed ETF code")
    return symbol + (".XSHE" if symbol[0] == "1" else ".XSHG")


def validate_cell(row, code, day, field):
    if (
        qualified(row["symbol"]) != code
        or row["session"] != str(day)
        or row["field"] != field
        or row["license"]["scope"] != "private_research_and_archive"
        or row["unit"] != ("flag" if field == "suspended" else "CNY/unit")
        or datetime.fromisoformat(row["cutoff"])
        != observed_signal_cutoff(str(day), observed_signal_clock())
    ):
        raise ValueError("Wrong ETF field, date, license or unit")
    if row.get("presence") == "missing_row":
        if (
            field == "suspended"
            or "value" in row
            or row["reason"] != "missing_row"
            or row["source"] != "baostock-public-daily"
        ):
            raise ValueError("Invalid gap")
        return
    if row.get("value_sha256") != fingerprint({"value": row["value"], "unit": row["unit"]}):
        raise ValueError("Incorrect field fingerprint")
    if not assumed_daily_cell(row) or row["restriction"] != "discovery_exploration_only":
        raise ValueError("Unsupported price assumption")
    stamp = session_cutoff(str(day), opening=True)
    expected = stamp if field == "etf_open" else stamp.replace(hour=15, minute=0)
    if datetime.fromisoformat(row["effective_at"]) != expected:
        raise ValueError("Incorrect field clock")
    if field == "suspended":
        if type(row["value"]) is not bool:
            raise ValueError("Missing trading status")
    else:
        price = Decimal(row["value"])
        if not price.is_finite() or price <= 0:
            raise ValueError("Invalid raw price")
    system = row["system"]
    if not datetime.fromisoformat(system["received_at"]) <= datetime.fromisoformat(
        system["queryable_observed_by"]
    ):
        raise ValueError("Invalid receipt order")
