"""Private operator publication. Only the final immutable manifest constitutes a version."""

import json
from hashlib import sha256
from itertools import groupby
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.daily_package import decode_daily
from prajna_core.workspace.upgrade import safe_directory


def market_lake(data_root: Path, *, create: bool = False) -> Path:
    """Resolve the private daily store before any trusted operator access."""
    safe_directory(data_root / "market_data")
    data = legacy_v1.store_root(data_root, create=create)
    lake = legacy_v1.store_root(data / "market_data", create=create)
    if (lake / ".writer.lock").is_symlink():
        raise ValueError("Unsafe market writer lock")
    return lake


def _key(group: str, fingerprint: str) -> str:
    sha256_text(fingerprint, group)
    return f"{group}/{fingerprint[:2]}/{fingerprint}"


def _object(lake: Path, key: str) -> Path:
    path = lake / key
    safe_directory(path.parent)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Unsafe market data object")
    return path


def _archive(lake: Path, key: str, raw: bytes) -> None:
    _object(lake, key)
    legacy_v1.archive_raw(lake, raw, key)


def _checked(lake: Path, group: str, fingerprint: str) -> bytes:
    target = _object(lake, _key(group, fingerprint))
    return legacy_v1.checked_bytes(target, fingerprint, group)


def _partitions(rows: dict):
    for name, records in rows.items():
        if name in ("daily", "status"):
            for day, batch in groupby(records, key=lambda r: r["date"]):
                yield name, day, list(batch)
        else:
            yield name, None, records


def _parquet(records: list[dict], data_kind: str) -> bytes:
    # Explicit nullable types: all-null flags and prices must not change their type.
    types = {"st": pa.bool_(), "suspended": pa.bool_(), "volume": pa.int64(),
             "open_exchanges": pa.list_(pa.string())}
    schema = pa.schema([(name, types.get(name, pa.string())) for name in sorted(records[0])])
    schema = schema.with_metadata({"scope": "market_data_version", "data_kind": data_kind})
    buffer = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_pylist(records, schema=schema), buffer)
    return buffer.getvalue().to_pybytes()


def read_import_rejection(data_root: Path, rejection_id: str) -> dict:
    return json.loads(_checked(market_lake(data_root), "daily_rejections", rejection_id))


def read_market_version(
    data_root: Path, version_id: str, *, interval: DateRange | None = None,
    columns: dict[str, list[str] | None] | None = None, symbols: list[str] | None = None,
) -> tuple[dict, dict]:
    """Trusted readers only. No mutable latest pointer, arbitrary path, query or fallback."""
    lake = market_lake(data_root)
    manifest = json.loads(_checked(lake, "daily_versions", version_id))
    if manifest.get("scope") != "market_data_version" or manifest.get("schema") != "cn-daily-v1":
        raise ValueError("Expected a daily market data version")
    _checked(lake, "daily_sources", manifest["package_sha256"])
    wanted = pa.array(symbols, type=pa.string()) if symbols is not None else None
    rows = {name: [] for name in manifest["counts"]}
    for part in manifest["partitions"]:
        if interval and part["date"] and not interval.start <= part["date"] <= interval.end:
            continue
        if columns is not None and part["table"] not in columns:
            continue
        selected = columns[part["table"]] if columns is not None else None
        raw = _checked(lake, "daily_parquet", part["sha256"])
        if selected == []:  # Verify without decoding the bars when binding a read list.
            continue
        table = pq.ParquetFile(pa.BufferReader(raw)).read(columns=selected)
        if wanted is not None and part["table"] != "calendar":
            table = table.filter(pc.is_in(table["symbol"], value_set=wanted))
        rows[part["table"]].extend(table.to_pylist())
    return manifest, rows


def _report(manifest: dict, version_id: str) -> dict:
    return {**{k: v for k, v in manifest.items() if k != "partitions"},
            "version_id": version_id, "status": "recorded", "formal_validation_eligible": False}


def version_report(data_root: Path, version_id: str) -> dict:
    manifest, _ = read_market_version(data_root, version_id)
    return _report(manifest, version_id)


def import_daily(data_root: Path, path: Path, expected_sha256: str, *,
                 etf_symbols: frozenset[str] | None = None) -> dict:
    lake = market_lake(data_root, create=True)
    actual = None
    try:
        sha256_text(expected_sha256, "package_sha256")
        if path.is_symlink() or not path.is_file():
            raise ValueError("Expected a local daily package file")
        limit = 32 * 1024 * 1024
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("Daily package exceeds 32 MiB")
        actual = sha256(raw).hexdigest()
        if actual != expected_sha256:
            raise ValueError("Daily package SHA-256 mismatch")
        manifest, rows = decode_daily(raw)
        # Minimal archives the original bytes. Check the same decode before any
        # publication, never reopen a preflighted file or stash extra instruments.
        if etf_symbols is not None:
            actual_kinds = {s["symbol"]: s["security_type"] for s in rows["securities"]}
            if actual_kinds != dict.fromkeys(etf_symbols, "etf"):
                raise ValueError("Package must contain exactly the requested ETFs")
    except (ValueError, RecursionError) as exc:
        rejection = {"scope": "daily_import_rejection", "data_kind": "unverified",
                     "package_sha256": actual, "error": str(exc)[:256], "status": "error", "stage": "import-daily"}
        rejection_id = digest(rejection)
        with legacy_v1.writer_lock(lake):
            _archive(lake, _key("daily_rejections", rejection_id), canonical_json(rejection).encode("ascii"))
        return {**rejection, "rejection_id": rejection_id}
    parts = []
    blobs = {}
    for table, day, records in _partitions(rows):
        blob = _parquet(records, manifest["data_kind"])
        fingerprint = sha256(blob).hexdigest()
        blobs[fingerprint] = blob
        parts.append({"table": table, "date": day, "sha256": fingerprint, "count": len(records)})
    manifest["partitions"] = parts
    version_id = digest(manifest)
    commit = _key("daily_versions", version_id)
    with legacy_v1.writer_lock(lake):
        if _object(lake, commit).exists():
            return version_report(data_root, version_id)
        _archive(lake, _key("daily_sources", expected_sha256), raw)
        for fingerprint, blob in blobs.items():
            _archive(lake, _key("daily_parquet", fingerprint), blob)
        _archive(lake, commit, canonical_json(manifest).encode("ascii"))
    return _report(manifest, version_id)


def archive_build(data_root: Path, manifest: dict) -> str:
    """Publish a private read list with the same atomicity and identity as version evidence."""
    lake = market_lake(data_root)
    build_id = digest(manifest)
    with legacy_v1.writer_lock(lake):
        _archive(lake, _key("daily_builds", build_id), canonical_json(manifest).encode("ascii"))
    return build_id


def load_build(data_root: Path, build_id: str) -> dict:
    manifest = json.loads(_checked(market_lake(data_root), "daily_builds", build_id))
    if manifest.get("schema") != "cn-daily-build-v1" or manifest.get("scope") != "daily_build":
        raise ValueError("Expected a daily Build")
    return manifest


def archive_daily_projection(lake: Path, projection: dict) -> str:
    """Caller holds the market lock until the associated cycle is durable."""
    key = digest(projection)
    _archive(lake, _key("daily_projections", key), canonical_json(projection).encode("ascii"))
    return key


def load_daily_projection(lake: Path, key: str) -> dict:
    """Trusted use only, after resolving a cycle's authorization."""
    return json.loads(_checked(lake, "daily_projections", key))
