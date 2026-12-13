"""Strict local CSV/Parquet intervals with independent economic and knowledge clocks."""

import csv
import io
import re
from hashlib import sha256
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import session, sha256_text
from prajna_core.data.daily_package import package_instant
from prajna_core.workspace.upgrade import safe_directory

_COLUMNS = {"symbol", "exchange", "effective_from", "effective_to", "available_at"}


def symbol_identity(symbol: str) -> str:
    if not isinstance(symbol, str) or not re.fullmatch("[0-9]{6}", symbol):
        raise ValueError("Expected six-digit text identity")
    exchange = "SSE" if symbol[0] in "56" else "SZSE"
    legacy_v1.stock_code(exchange, symbol, etf=symbol[0] in "15")
    return exchange


def _records(raw, fmt):
    if fmt == "csv":
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        fields = reader.fieldnames or []
        if len(fields) != len(_COLUMNS) or set(fields) != _COLUMNS:
            raise ValueError("Unexpected membership CSV columns")
        yield from reader
        return
    file = pq.ParquetFile(pa.BufferReader(raw))
    schema = file.schema_arrow
    if (len(schema) != len(_COLUMNS) or set(schema.names) != _COLUMNS
            or not all(pa.types.is_string(f.type) or pa.types.is_large_string(f.type) for f in schema)):
        raise ValueError("Expected five text membership Parquet columns")
    if sum(file.metadata.row_group(i).total_byte_size for i in range(file.num_row_groups)) > 128 << 20:
        raise ValueError("Membership Parquet exceeds 128 MiB decoded")
    for batch in file.iter_batches():
        yield from batch.to_pylist()


def history_rows(raw: bytes, fmt: str, collected_at: str) -> list[dict]:
    collected = package_instant(collected_at, "collected_at")
    rows = []
    for index, item in enumerate(_records(raw, fmt), 1):
        if index > 500_000:
            raise ValueError("Membership history exceeds 500000 intervals")
        if item.keys() != _COLUMNS or (fmt == "csv" and None in item.values()):
            raise ValueError(f"Malformed membership row {index}")
        symbol = item["symbol"]
        if symbol_identity(symbol) != item["exchange"]:
            raise ValueError(f"Inconsistent exchange identity at row {index}")
        start = session(item["effective_from"], "effective_from")
        end = item["effective_to"] or None
        if end and session(end, "effective_to") <= start:
            raise ValueError(f"Invalid effective interval at row {index}")
        stamp = item["available_at"]
        if isinstance(stamp, str) and len(stamp) == 10:
            late = session(stamp, "announcement date") > collected.date().isoformat()
        else:
            known = package_instant(stamp, "available_at")
            late = known > collected
            stamp = known.isoformat()
        if late:
            raise ValueError(f"Availability after collection at row {index}")
        rows.append({**item, "available_at": stamp, "effective_to": end})
    if not rows:
        raise ValueError("Expected nonempty membership history")
    rows.sort(key=lambda r: (r["symbol"], r["effective_from"]))
    for prior, row in zip(rows, rows[1:], strict=False):
        if prior["symbol"] == row["symbol"] and (
            not prior["effective_to"] or prior["effective_to"] > row["effective_from"]
        ):
            raise ValueError(f"Unexpected duplicate identity or overlapping intervals: {row['symbol']}")
    return rows


def prepare_history(path: Path, *, data_kind, source, license_ref, collected_at, expected):
    path = path.absolute()
    safe_directory(path.parent)
    if (".." in path.parts or path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1
            or path.suffix.lower() not in (".csv", ".parquet")):
        raise ValueError("Expected direct local CSV or Parquet file")
    if data_kind not in ("synthetic", "real", "replay") or not all(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", v or "") for v in (license_ref, source)
    ):
        raise ValueError("Supply data kind, source and private research/archive license identifiers")
    with path.open("rb") as stream:
        raw = stream.read((32 << 20) + 1)
    if len(raw) > 32 << 20 or sha256(raw).hexdigest() != sha256_text(expected, "history"):
        raise ValueError("Membership history exceeds 32 MiB or SHA-256 mismatch")
    fmt = path.suffix.lower()[1:]
    rows = history_rows(raw, fmt, collected_at)
    return {
        "type": "history", "format": fmt, "source": source, "data_kind": data_kind,
        "license": {"reference": license_ref, "scope": "private_research_and_archive"},
        "collected_at": package_instant(collected_at, "collected_at").isoformat(),
        "sha256": expected, "interval_count": len(rows),
    }, raw
