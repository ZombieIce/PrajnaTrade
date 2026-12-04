"""Content-addressed evidence and immutable Parquet builds for the operator CLI."""

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path

from prajnatrade.data_replay import (
    ACTION_KINDS,
    DERIVATION_RULE,
    EVIDENCE_KINDS,
    EXPORTER,
    REPLAY_VERSION,
    Evidence,
    evidence_instant,
    replay,
    snapshot_payload,
)
from prajnatrade.market_provider import MARKET_EVIDENCE_KINDS, fetch_market_response
from prajnatrade.market_replay import market_replay_version, uses_provider_market
from prajnatrade.report_io import write_text_atomic
from prajnatrade.snapshot import DIVIDEND_FACTS, KINDS
from prajnatrade.stock_coverage import research_coverage
from prajnatrade.stock_dividends import ISSUER_ANNOUNCEMENT, VENDOR

TABLES = (*KINDS, DIVIDEND_FACTS)
HEX_SHA256 = re.compile(r"[0-9a-f]{64}")


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _sha256(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _hash(value: object) -> str:
    return _sha256(_json(value).encode("utf-8"))


def _store(root: Path, *, create: bool = False) -> Path:
    root = root.resolve()
    if any((path / ".git").exists() for path in (root, *root.parents)):
        raise ValueError("The data root must be outside the repository.")
    if create and not root.exists():
        missing = [path for path in (root, *root.parents) if not path.exists()]
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        for path in missing:
            _fsync(path.parent)
    if not root.is_dir():
        raise ValueError("The data root must be a directory. Run data sync to create it.")
    if root.stat().st_mode & 0o077:
        raise ValueError("The data root must be private to its owner (mode 0700).")
    return root


def _archive_path(sha: str) -> str:
    if not isinstance(sha, str) or not HEX_SHA256.fullmatch(sha):
        raise ValueError("Invalid raw evidence hash.")
    return f"raw/{sha[:2]}/{sha}"


def _build_path(root: Path, build_id: str) -> Path:
    if not isinstance(build_id, str) or not HEX_SHA256.fullmatch(build_id):
        raise ValueError("Invalid build ID.")
    return root / "builds" / build_id


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _writer_lock(root: Path):
    # Readers pin the pointer once and use only immutable paths.
    import fcntl

    fd = os.open(root / ".writer.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _archive(root: Path, raw: bytes, archive_path: str) -> None:
    target = root / archive_path
    if target.exists():
        if target.read_bytes() != raw:
            raise ValueError(f"Raw evidence hash mismatch at {archive_path}.")
        # A previous writer may have stopped just after installing the raw file.
        _fsync(target.parent)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    _fsync(target.parent.parent)
    _fsync(root)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(staged, target)
            _fsync(target.parent)
        finally:
            staged.unlink(missing_ok=True)


def _input_bytes(source: Path, value: object, field: str) -> bytes:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Evidence {field} must be a nonempty string.")
    return (source.parent / value).read_bytes()


def _read_inputs(root: Path, source: Path, descriptors: object) -> list[Evidence]:
    if not isinstance(descriptors, list) or not descriptors:
        raise ValueError("Sync input requires an evidence array.")
    evidence = {}
    for row in descriptors:
        required = {"kind", "source", "available_at", "collected_at"}
        if (
            not isinstance(row, dict) or not required <= row.keys()
            or row.keys() - required - {"path", "provider", "request", "original_path", "source_role"}
            or not all(isinstance(row[key], str) and row[key].strip() for key in required)
        ):
            raise ValueError("Evidence requires kind, source, available_at and collected_at.")
        market = "provider" in row or "request" in row
        if market and (
            not isinstance(row.get("provider"), str) or not row["provider"].strip()
            or not isinstance(row.get("request"), dict) or row["kind"] not in MARKET_EVIDENCE_KINDS
        ):
            raise ValueError("Provider evidence requires a market kind, provider and request object.")
        if not market and (row["kind"] not in EVIDENCE_KINDS or "path" not in row):
            raise ValueError(f"Evidence kind {row['kind']!r} requires a supported archived response path.")
        if "original_path" in row and row["kind"] not in ACTION_KINDS:
            raise ValueError("original_path is supported for corporate-action announcements.")
        if "source_role" in row and (
            row["kind"] != "dividend_announcement" or row["source_role"] not in (ISSUER_ANNOUNCEMENT, VENDOR)
        ):
            raise ValueError("Dividend source_role must be issuer_announcement or vendor.")
        available = evidence_instant(row["available_at"], "available_at")
        collected = evidence_instant(row["collected_at"], "collected_at")
        if available > collected:
            raise ValueError("Evidence availability must be at or before collection.")
        if "path" in row:
            raw = _input_bytes(source, row["path"], "path")
        else:
            raw = fetch_market_response(row["kind"], row["provider"], row["request"])
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("A replay response must be a JSON object.")
        sha = _sha256(raw)
        archive_path = _archive_path(sha)
        metadata = {
            **{key: value for key, value in row.items() if key not in ("path", "original_path")},
            "sha256": sha, "archive_path": archive_path,
        }
        if "original_path" in row:
            original = _input_bytes(source, row["original_path"], "original_path")
            original_sha = _sha256(original)
            original_archive = _archive_path(original_sha)
            _archive(root, original, original_archive)
            metadata["original"] = {"sha256": original_sha, "archive_path": original_archive}
        item_id = _hash(metadata)
        if item_id in evidence:
            raise ValueError(f"Duplicate evidence {item_id}.")
        _archive(root, raw, archive_path)
        evidence[item_id] = Evidence({"id": item_id, **metadata}, payload)
    return [evidence[item_id] for item_id in sorted(evidence)]


def _write_table(path: Path, rows: list[dict]) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    columns = {}
    json_columns = []
    keys = sorted({key for row in rows for key in row})
    for key in keys:
        values = [row.get(key) for row in rows]
        types = {type(value) for value in values if value is not None}
        if key == "evidence_ids":
            columns[key] = pa.array(values, type=pa.list_(pa.string()))
            continue
        if len(types) > 1 or types - {int, float, str, bool}:
            values = [_json(value) if value is not None else None for value in values]
            json_columns.append(key)
        columns[key] = pa.array(values)
    # Explicit presence preserves the distinction between an omitted field and null.
    columns["_present"] = pa.array([sorted(row) for row in rows], type=pa.list_(pa.string()))
    table = pa.table(columns).replace_schema_metadata({b"json_columns": _json(json_columns).encode()})
    pq.write_table(table, path)
    _fsync(path)


def _read_table(raw: bytes) -> list[dict]:
    import pyarrow as pa
    import pyarrow.parquet as pq

    try:
        table = pq.ParquetFile(pa.BufferReader(raw)).read(use_threads=False)
        json_columns = set(json.loads(table.schema.metadata[b"json_columns"]))
        return [
            {
                key: json.loads(row[key]) if key in json_columns and row[key] is not None else row[key]
                for key in row["_present"]
            }
            for row in table.to_pylist()
        ]
    except (KeyError, TypeError, ValueError, pa.ArrowException) as error:
        raise ValueError(f"Invalid build Parquet table: {error}") from error


def _check_links(rows: Iterable[dict], evidence_ids: set[str]) -> None:
    for row in rows:
        if not row["evidence_ids"] or set(row["evidence_ids"]) - evidence_ids:
            raise ValueError(f"Missing archived evidence for {row.get('symbol', 'calendar')} {row['date']}.")


def _load_build(root: Path, path: Path, build_id: str) -> tuple[dict, dict]:
    try:
        manifest = json.loads((path / "manifest.json").read_bytes())
    except FileNotFoundError as error:
        raise ValueError(f"Build {build_id} has no manifest.") from error
    if not isinstance(manifest, dict) or manifest.get("build_id") != build_id or _hash({
        key: value for key, value in manifest.items() if key != "build_id"
    }) != build_id:
        raise ValueError(f"Build {build_id} manifest hash mismatch.")

    evidence_ids = set()
    for item in manifest["evidence"]:
        sha = item["sha256"]
        archive_path = _archive_path(sha)
        if item["archive_path"] != archive_path or item["id"] != _hash({
            key: value for key, value in item.items() if key != "id"
        }):
            raise ValueError(f"Build {build_id} has invalid raw evidence metadata.")
        _checked_bytes(root / archive_path, sha, f"raw evidence {sha}")
        if (original := item.get("original")) is not None:
            original_sha = original["sha256"]
            original_path = _archive_path(original_sha)
            if original["archive_path"] != original_path:
                raise ValueError(f"Build {build_id} has invalid original evidence metadata.")
            _checked_bytes(root / original_path, original_sha, f"original evidence {original_sha}")
        evidence_ids.add(item["id"])

    data = {}
    for kind in TABLES:
        descriptor = manifest["tables"][kind]
        raw = _checked_bytes(path / f"{kind}.parquet", descriptor["sha256"], f"{kind} table")
        data[kind] = _read_table(raw)
        if len(data[kind]) != descriptor["rows"]:
            raise ValueError(f"Build {build_id} has invalid row count for {kind}.")
        _check_links(data[kind], evidence_ids)
    return manifest, data


def _checked_bytes(path: Path, sha: str, label: str) -> bytes:
    try:
        raw = path.read_bytes()
    except FileNotFoundError as error:
        raise ValueError(f"Missing {label}: {path.name}.") from error
    if _sha256(raw) != sha:
        raise ValueError(f"Hash mismatch for {label}: {path.name}.")
    return raw


def _sync_evidence(root: Path, source: Path, request: dict) -> list[Evidence]:
    evidence = {}
    if "base_build_id" in request:
        base_id = request["base_build_id"]
        base, _ = _load_build(root, _build_path(root, base_id), base_id)
        if base["stock_pool"] != request["stock_pool"] or base["data_kind"] != request["data_kind"]:
            raise ValueError("Incremental sync must keep the base build's stock pool and data kind.")
        for item in base["evidence"]:
            sha = item["sha256"]
            raw = _checked_bytes(root / _archive_path(sha), sha, f"raw evidence {sha}")
            evidence[item["id"]] = Evidence(item, json.loads(raw))
    evidence.update((item.metadata["id"], item) for item in _read_inputs(root, source, request["evidence"]))
    return [evidence[item_id] for item_id in sorted(evidence)]


def sync(root: Path, source: Path) -> dict:
    """Replay a complete response set or append to an explicitly pinned build."""
    request = json.loads(source.read_bytes())
    if not isinstance(request, dict) or set(request) - {"base_build_id"} != {
        "schema_version", "data_kind", "stock_pool", "evidence",
    } or type(request["schema_version"]) is not int or request["schema_version"] != 1:
        raise ValueError("Sync needs a schema version 1 manifest with stock_pool and evidence.")
    if request["data_kind"] not in ("synthetic", "real"):
        raise ValueError("Sync data_kind must be synthetic or real.")
    root = _store(root, create=True)
    with _writer_lock(root):
        evidence = _sync_evidence(root, source, request)
        provider_market = uses_provider_market(evidence)
        if request["data_kind"] == "real" and not provider_market:
            raise ValueError("Real sync requires provider market evidence.")
        rows, quality = replay(request["stock_pool"], evidence, data_kind=request["data_kind"])
        builds = root / "builds"
        builds.mkdir(exist_ok=True)
        _fsync(root)
        with tempfile.TemporaryDirectory(dir=builds, prefix=".staged-") as staged:
            staged = Path(staged)
            tables = {}
            for kind in TABLES:
                path = staged / f"{kind}.parquet"
                _write_table(path, rows[kind])
                tables[kind] = {"sha256": _sha256(path.read_bytes()), "rows": len(rows[kind])}
            manifest = {
                "schema_version": 1, "data_kind": request["data_kind"],
                "stock_pool": request["stock_pool"], "exporter_version": EXPORTER,
                "rules": {
                    "replay": market_replay_version(request["stock_pool"]) if provider_market else REPLAY_VERSION,
                    "derivation": DERIVATION_RULE,
                },
                "evidence": [item.metadata for item in evidence],
                "quality": quality, "tables": tables,
            }
            build_id = _hash(manifest)
            manifest["build_id"] = build_id
            target = _build_path(root, build_id)
            write_text_atomic(staged / "manifest.json", _json(manifest) + "\n", mode=0o600)
            _load_build(root, target if target.exists() else staged, build_id)
            if not target.exists():
                os.rename(staged, target)
            _fsync(builds)
        if os.environ.get("PRAJNATRADE_TEST_FAILPOINT") == "data_before_publish":
            raise OSError("synthetic test failpoint 'data_before_publish' reached")
        write_text_atomic(root / "current", build_id + "\n", mode=0o600)
    return {"status": "synced", "data_kind": request["data_kind"], "build_id": build_id}


def _resolve_build(root: Path, build_id: str | None) -> tuple[dict, dict]:
    if build_id is None:
        try:
            build_id = (root / "current").read_text(encoding="utf-8").strip()
        except FileNotFoundError as error:
            raise ValueError("No current data build. Run data sync first.") from error
    return _load_build(root, _build_path(root, build_id), build_id)


def verify(
    root: Path, build_id: str | None = None, *,
    warmup_sessions: int = 0, signal_cutoff: str | None = None,
) -> dict:
    """Pin and verify a build and report the archived evidence and coverage."""
    manifest, rows = _resolve_build(_store(root), build_id)
    return {
        "status": "verified", **manifest,
        "stock_research_coverage": research_coverage(manifest, rows, warmup_sessions, signal_cutoff),
        "tables": {
            kind: {**descriptor, "path": f"builds/{manifest['build_id']}/{kind}.parquet"}
            for kind, descriptor in manifest["tables"].items()
        },
    }


def export_snapshot(root: Path, path: Path, build_id: str | None = None) -> dict:
    """Serialize the verified Parquet build through the existing Snapshot contract."""
    root = _store(root)
    if path.resolve().is_relative_to(root):
        raise ValueError("Snapshot output must be outside the data root.")
    manifest, rows = _resolve_build(root, build_id)
    snapshot = snapshot_payload(manifest, rows)
    output = _json(snapshot) + "\n"
    write_text_atomic(path, output, mode=0o600)
    return {
        "status": "exported", "data_kind": manifest["data_kind"],
        "build_id": manifest["build_id"], "sha256": _sha256(output.encode("utf-8")),
    }
