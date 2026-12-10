"""Content-addressed evidence and immutable Parquet builds for the operator CLI."""

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from prajnatrade.asset_class import ETF, asset_class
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
from prajnatrade.market_provider import (
    MARKET_EVIDENCE_KINDS,
    SSE_STATUS,
    SZSE_HALT_1798,
    TDX_DAILY,
    TENCENT,
    fetch_market_response,
    fetch_tencent_daily,
)
from prajnatrade.market_replay import (
    confirmed_sessions,
    latest_confirmed_session,
    market_replay_version,
    next_confirmed_session,
    require_calendar_coverage,
    uses_provider_market,
)
from prajnatrade.report_io import write_text_atomic
from prajnatrade.snapshot import DIVIDEND_FACTS, KINDS, parse_iso_date, stock_pool_lots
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


def _without_collection(value):
    if isinstance(value, dict):
        return {key: _without_collection(item) for key, item in value.items() if key != "collected_at"}
    if isinstance(value, list):
        return [_without_collection(item) for item in value]
    return value


def _evidence_id(metadata: dict) -> str:
    return _hash(_without_collection(metadata) if metadata.get("identity_version") == "content-v1" else metadata)


def _build_id(manifest: dict) -> str:
    body = {key: value for key, value in manifest.items() if key != "build_id"}
    if manifest.get("identity_version") == "content-v1":
        body = _without_collection(body)
        body["tables"] = {
            kind: {key: value for key, value in table.items() if key != "sha256"}
            for kind, table in body["tables"].items()
        }
    return _hash(body)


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


def _read_manifest(path: Path, build_id: str) -> dict:
    try:
        manifest = json.loads((path / "manifest.json").read_bytes())
    except FileNotFoundError as error:
        raise ValueError(f"Build {build_id} has no manifest.") from error
    if not isinstance(manifest, dict) or manifest.get("build_id") != build_id or _build_id(manifest) != build_id:
        raise ValueError(f"Build {build_id} manifest hash mismatch.")
    return manifest


def _load_build(root: Path, path: Path, build_id: str) -> tuple[dict, dict]:
    manifest = _read_manifest(path, build_id)
    for receipt in manifest.get("acquisitions", []):
        _checked_archive(root, receipt)

    evidence_ids = set()
    for item in manifest["evidence"]:
        sha = item["sha256"]
        archive_path = _archive_path(sha)
        if item["archive_path"] != archive_path or item["id"] != _evidence_id({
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
        if manifest.get("identity_version") == "content-v1" and descriptor.get("content_sha256") != _hash(_without_collection(data[kind])):
            raise ValueError(f"Build {build_id} has invalid semantic content for {kind}.")
        _check_links(data[kind], evidence_ids)
    return manifest, data


def _checked_archive(root: Path, ref: dict) -> bytes:
    sha = ref["sha256"]
    path = _archive_path(sha)
    if path != ref["archive_path"]:
        raise ValueError("Invalid acquisition archive path.")
    return _checked_bytes(root / path, sha, f"archived acquisition {sha}")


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
        build_id = _publish(root, request, evidence)
    return {"status": "synced", "data_kind": request["data_kind"], "build_id": build_id}


def _publish(
    root: Path,
    request: dict,
    evidence: list[Evidence],
    *,
    market_start: str | None = None,
    market_through: str | None = None,
    content_identity: bool = False,
    acquisitions: list[dict] | None = None,
    validate: Callable[[dict, dict], None] | None = None,
    expected_manifest: dict | None = None,
) -> str:
    """Replay, verify and publish; the caller owns the exclusive writer lock."""
    provider_market = uses_provider_market(evidence)
    if request["data_kind"] == "real" and not provider_market:
        raise ValueError("Real sync requires provider market evidence.")
    rows, quality = replay(
        request["stock_pool"],
        evidence,
        data_kind=request["data_kind"],
        market_start=market_start,
        market_through=market_through,
    )
    if validate is not None:
        validate(rows, quality)
    if content_identity:
        if quality["common_range"]["end"] != market_through:
            raise ValueError(f"Market cutoff {market_through} must be a confirmed trading session.")
        snapshot_payload({
            "exporter_version": EXPORTER, "quality": quality, "evidence": [item.metadata for item in evidence],
            "stock_pool": request["stock_pool"], "data_kind": request["data_kind"],
            "rules": {"replay": market_replay_version(request["stock_pool"]), "derivation": DERIVATION_RULE},
        }, rows)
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
            if content_identity:
                tables[kind]["content_sha256"] = _hash(_without_collection(rows[kind]))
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
        if content_identity:
            manifest.update(identity_version="content-v1", market_through=market_through)
            if market_start is not None:
                manifest["market_start"] = market_start
        if acquisitions is not None:
            manifest["acquisitions"] = acquisitions
        build_id = _build_id(manifest)
        manifest["build_id"] = build_id
        if expected_manifest is not None and manifest != expected_manifest:
            raise ValueError(f"Archived evidence did not reproduce Build {expected_manifest['build_id']}.")
        target = _build_path(root, build_id)
        write_text_atomic(staged / "manifest.json", _json(manifest) + "\n", mode=0o600)
        _load_build(root, target if target.exists() else staged, build_id)
        if not target.exists():
            os.rename(staged, target)
        _fsync(builds)
    if os.environ.get("PRAJNATRADE_TEST_FAILPOINT") == "data_before_publish":
        raise OSError("synthetic test failpoint 'data_before_publish' reached")
    write_text_atomic(root / "current", build_id + "\n", mode=0o600)
    return build_id


def _archived_evidence(root: Path, manifest: dict) -> list[Evidence]:
    return [
        Evidence(item, json.loads(_checked_bytes(root / item["archive_path"], item["sha256"], "raw evidence")))
        for item in manifest["evidence"]
    ]


def _content_evidence(item: Evidence) -> Evidence:
    metadata = {key: value for key, value in item.metadata.items() if key != "id"}
    metadata["identity_version"] = "content-v1"
    return Evidence({"id": _evidence_id(metadata), **metadata}, item.payload)


def _slice_ranged_evidence(evidence: list[Evidence], fresh: Evidence, *, match_provider: bool) -> list[Evidence]:
    """Replace overlapping interval slices for the target kind/security, keeping untouched dates."""
    query = fresh.metadata["request"]
    kind = fresh.metadata["kind"]
    provider = fresh.metadata.get("provider")
    retained = []
    for old in evidence:
        meta = old.metadata
        request = meta.get("request", {})
        if (
            meta["kind"] != kind
            or (match_provider and meta.get("provider") != provider)
            or any(request.get(key) != query[key] for key in ("exchange", "symbol"))
        ):
            retained.append(old)
            continue
        window = meta.get("selection", request)
        first, last = window["start"], window["end"]
        if last < query["start"] or query["end"] < first:
            retained.append(old)
            continue
        for start, end in (
            (first, min(last, (date.fromisoformat(query["start"]) - timedelta(days=1)).isoformat())),
            (max(first, (date.fromisoformat(query["end"]) + timedelta(days=1)).isoformat()), last),
        ):
            if start <= end:
                metadata = {key: value for key, value in meta.items() if key != "id"}
                metadata.update(identity_version="content-v1", selection={"start": start, "end": end})
                retained.append(Evidence({"id": _evidence_id(metadata), **metadata}, old.payload))
    retained.append(fresh)
    return retained


def _merge_calendar_response(evidence: list[Evidence], fresh: Evidence) -> list[Evidence]:
    """Replace same-provider calendar windows without duplicating identical months."""
    query = fresh.metadata["request"]
    retained = [
        old for old in evidence
        if not (
            old.metadata["kind"] == "exchange_calendar"
            and old.metadata.get("provider") == fresh.metadata.get("provider")
            and old.metadata.get("request") == query
        )
    ]
    retained.append(fresh)
    return retained


def _archive_acquisition(root: Path, descriptor: dict, raw: bytes, collected_at: str) -> dict:
    sha = _sha256(raw)
    archive = _archive_path(sha)
    _archive(root, raw, archive)
    receipt = {
        **descriptor,
        "sha256": sha,
        "archive_path": archive,
        "collected_at": collected_at,
    }
    receipt_path = root / "acquisitions" / (_hash(receipt) + ".json")
    write_text_atomic(receipt_path, _json(receipt) + "\n", mode=0o600)
    return receipt


def _make_evidence(root: Path, descriptor: dict, payload: dict, *, collected_at: str, existing: dict[str, Evidence]) -> Evidence:
    raw = (_json(payload) + "\n").encode("utf-8")
    receipt = _archive_acquisition(root, descriptor, raw, collected_at)
    metadata = {**receipt, "identity_version": "content-v1"}
    item_id = _evidence_id(metadata)
    return existing.get(item_id) or Evidence({"id": item_id, **metadata}, payload)


class ProviderBuildWriter:
    """Storage operations for the trusted provider adapter, under one writer lock."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._acquisitions: list[dict] = []

    def import_evidence(self, source: Path, descriptors: list[dict]) -> list[Evidence]:
        if any(not isinstance(row, dict) or "path" not in row for row in descriptors):
            raise ValueError("Provider sync requires archived supporting evidence paths.")
        return [_content_evidence(item) for item in _read_inputs(self._root, source, descriptors)]

    def archive(self, descriptor: dict, raw: bytes, collected_at: str) -> dict:
        receipt = _archive_acquisition(self._root, descriptor, raw, collected_at)
        self._acquisitions.append(receipt)
        return {field: receipt[field] for field in ("sha256", "archive_path")}

    def price_evidence(self, descriptor: dict, raw: bytes, collected_at: str) -> Evidence:
        if evidence_instant(descriptor["available_at"], "available_at") > evidence_instant(collected_at, "collected_at"):
            raise ValueError("Evidence availability must be at or before collection.")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("A provider replay response must be a JSON object.")
        receipt = _archive_acquisition(self._root, {"kind": "price_archive", **descriptor}, raw, collected_at)
        metadata = {**receipt, "identity_version": "content-v1"}
        return Evidence({"id": _evidence_id(metadata), **metadata}, payload)

    def publish(
        self, request: dict, evidence: list[Evidence], start: str, through: str, *,
        validate: Callable[[dict, dict], None],
    ) -> dict:
        build_id = _publish(
            self._root, request, _sorted_evidence(evidence), market_start=start,
            market_through=through, content_identity=True, acquisitions=self._acquisitions, validate=validate,
        )
        return {"status": "synced", "data_kind": request["data_kind"], "build_id": build_id}


def _sorted_evidence(evidence: list[Evidence]) -> list[Evidence]:
    by_id = {item.metadata["id"]: item for item in evidence}
    if len(by_id) != len(evidence):
        raise ValueError("Duplicate provider replay evidence.")
    return [by_id[key] for key in sorted(by_id)]


@contextmanager
def provider_build_writer(root: Path) -> Generator[ProviderBuildWriter, None, None]:
    root = _store(root, create=True)
    with _writer_lock(root):
        yield ProviderBuildWriter(root)


def rebuild_provider_archive(source: Path, destination: Path, build_id: str) -> dict:
    """Rebuild from the frozen archive and reproduce the manifest before publishing."""
    source = _store(source)
    manifest = _read_manifest(_build_path(source, build_id), build_id)
    if "acquisitions" not in manifest:
        raise ValueError("Build does not contain a provider acquisition archive.")
    if destination.resolve() == source:
        raise ValueError("Archive replay requires a separate data root.")
    evidence = _archived_evidence(source, manifest)
    destination = _store(destination, create=True)
    with _writer_lock(destination):
        for item in manifest["evidence"]:
            for ref in (item, item.get("original")):
                if ref is not None:
                    _archive(destination, _checked_archive(source, ref), ref["archive_path"])
        for receipt in manifest["acquisitions"]:
            descriptor = {key: value for key, value in receipt.items() if key not in (
                "collected_at", "sha256", "archive_path",
            )}
            _archive_acquisition(destination, descriptor, _checked_archive(source, receipt), receipt["collected_at"])
        restored_id = _publish(
            destination, manifest, evidence, market_start=manifest["market_start"],
            market_through=manifest["market_through"], content_identity=True,
            acquisitions=manifest["acquisitions"], expected_manifest=manifest,
        )
    return {"status": "synced", "data_kind": manifest["data_kind"], "build_id": restored_id}


@dataclass(frozen=True)
class _SyncContext:
    root: Path
    collected_at: str
    existing_by_id: dict[str, Evidence]


@dataclass(frozen=True)
class _ParsedDisclosure:
    payload: dict
    pdf_url: str
    pdf_sha: str
    available_at: str


def _check_route_a_seed(pool: dict, evidence: list[Evidence]) -> dict[str, str]:
    """Verify low-frequency Route A seed prerequisites and return symbol listing dates."""
    from prajnatrade.etf_acquisition import SEED_PREREQUISITES

    cal_label, profile_label = SEED_PREREQUISITES
    exchanges = {sec["exchange"] for sec in pool["securities"]}
    missing: list[str] = []
    if "SSE" in exchanges and not any(
        item.metadata["kind"] == "exchange_calendar" and item.metadata.get("request", {}).get("exchange") == "SSE"
        for item in evidence
    ):
        missing.append(cal_label)

    listing_dates: dict[str, str] = {}
    profiles_by_symbol: dict[str, list[Evidence]] = {}
    for item in evidence:
        if item.metadata["kind"] == "security_profile":
            sym = item.metadata.get("request", {}).get("symbol")
            if isinstance(sym, str):
                profiles_by_symbol.setdefault(sym, []).append(item)

    missing_profile_syms: list[str] = []
    for sec in pool["securities"]:
        sym = sec["symbol"]
        items = profiles_by_symbol.get(sym, [])
        if not items:
            missing_profile_syms.append(sym)
            continue
        listing_dates[sym] = parse_iso_date(items[0].payload.get("listing_date"))
    if missing_profile_syms:
        missing.append(f"{profile_label} ({', '.join(missing_profile_syms)})")
    if missing:
        raise ValueError(
            "ETF pool sync missing required local Route A seed for: "
            + "; ".join(missing)
            + ". Import annual SSE calendar and security_profile seed via `prajnatrade data sync` first."
        )
    return listing_dates


def _check_profile_interval(
    pool: dict,
    evidence: list[Evidence],
    sessions: list[str],
    listing_dates: dict[str, str],
) -> None:
    """Verify dated security_profile segment(s) cover every active session for each ETF."""
    profiles: dict[str, list[tuple[str, str]]] = {}
    for item in evidence:
        if item.metadata["kind"] == "security_profile":
            req = item.metadata.get("request", {})
            profiles.setdefault(req.get("symbol", ""), []).append((req["start"], req["end"]))
    for sec in pool["securities"]:
        sym = sec["symbol"]
        spans = profiles.get(sym, [])
        active_days = [day for day in sessions if day >= listing_dates[sym]]
        uncovered = [day for day in active_days if not any(first <= day <= last for first, last in spans)]
        if uncovered:
            raise ValueError(
                f"ETF historical listing and dated price-limit rule for {sym} does not cover "
                f"{uncovered[0]}–{uncovered[-1]}."
            )


def _ingest_szse_calendar_months(
    ctx: _SyncContext,
    evidence: list[Evidence],
    start: str,
    stop: str,
    *,
    need_next_session: bool,
    fetched_months: set[tuple[str, str]],
) -> list[Evidence]:
    from prajnatrade.etf_acquisition import fetch_szse_calendar_months

    for descriptor, raw in fetch_szse_calendar_months(start, stop, need_next_session=need_next_session):
        req = descriptor["request"]
        month_key = (req["start"], req["end"])
        if month_key in fetched_months:
            continue
        fetched_months.add(month_key)
        _archive_acquisition(ctx.root, descriptor, raw, ctx.collected_at)
        payload = json.loads(raw)
        cal_available = f"{min(req['end'], stop)}T15:31:00+08:00"
        cal_ev = _make_evidence(
            ctx.root,
            {**descriptor, "available_at": cal_available},
            payload,
            collected_at=ctx.collected_at,
            existing=ctx.existing_by_id,
        )
        evidence = _merge_calendar_response(evidence, cal_ev)
    return evidence


def _fetch_tencent_bars(
    ctx: _SyncContext,
    evidence: list[Evidence],
    exchange: str,
    symbol: str,
    start: str,
    stop: str,
) -> list[Evidence]:
    from prajnatrade.market_provider import decode_market_response, stock_code

    prefixed = stock_code(exchange, symbol, etf=True)
    cursor = date.fromisoformat(start)
    last_date = date.fromisoformat(stop)
    while cursor <= last_date:
        chunk_end = min(cursor + timedelta(days=699), last_date).isoformat()
        chunk_start = cursor.isoformat()
        source_url, raw = fetch_tencent_daily(prefixed, chunk_start, chunk_end, etf=True)
        descriptor = {
            "kind": "price_archive",
            "provider": TENCENT,
            "source": source_url,
            "available_at": f"{chunk_end}T15:31:00+08:00",
            "request": {
                "exchange": exchange,
                "symbol": symbol,
                "start": chunk_start,
                "end": chunk_end,
                "availability_policy": "etf_after_close_v1",
            },
        }
        receipt = _archive_acquisition(ctx.root, descriptor, raw, ctx.collected_at)
        payload = json.loads(raw)
        decode_market_response("price_archive", TENCENT, descriptor["request"], payload, etf=True)
        metadata = {**receipt, "identity_version": "content-v1"}
        item_id = _evidence_id(metadata)
        fresh = ctx.existing_by_id.get(item_id) or Evidence({"id": item_id, **metadata}, payload)
        evidence = _slice_ranged_evidence(evidence, fresh, match_provider=True)
        cursor = date.fromisoformat(chunk_end) + timedelta(days=1)
    return evidence


def _merge_trading_status(
    ctx: _SyncContext,
    evidence: list[Evidence],
    *,
    exchange: str,
    symbol: str,
    provider: str,
    source: str,
    stop: str,
    active_reconcile: list[str],
    records: list[dict],
) -> list[Evidence]:
    descriptor = {
        "kind": "trading_status",
        "provider": provider,
        "source": source,
        "available_at": f"{stop}T15:31:00+08:00",
        "request": {
            "exchange": exchange,
            "symbol": symbol,
            "start": active_reconcile[0],
            "end": active_reconcile[-1],
            "availability_policy": "etf_after_close_v1",
        },
    }
    status_ev = _make_evidence(
        ctx.root,
        descriptor,
        {"exchange": exchange, "symbol": symbol, "records": records},
        collected_at=ctx.collected_at,
        existing=ctx.existing_by_id,
    )
    return _slice_ranged_evidence(evidence, status_ev, match_provider=False)


def _fetch_disclosure_pdf(ctx: _SyncContext, pdf_url: str, referer: str, symbol: str) -> tuple[str, str]:
    from prajnatrade.etf_acquisition import extract_pdf_text
    from prajnatrade.market_provider import fetch_provider_response

    pdf_bytes = fetch_provider_response(pdf_url, {}, referer)
    receipt = _archive_acquisition(
        ctx.root, {"kind": "announcement_pdf", "source": pdf_url, "symbol": symbol}, pdf_bytes, ctx.collected_at,
    )
    return receipt["sha256"], extract_pdf_text(pdf_bytes)


def _select_latest_disclosures(
    parsed_items: list[_ParsedDisclosure],
    pool_start: str,
    stop: str,
    *,
    cutoff_time: str = "15:00:00",
) -> dict[str, _ParsedDisclosure]:
    by_date: dict[str, list[_ParsedDisclosure]] = {}
    for item in parsed_items:
        ex_date = item.payload.get("ex_date", "")
        if pool_start <= ex_date <= stop:
            by_date.setdefault(ex_date, []).append(item)
    latest: dict[str, _ParsedDisclosure] = {}
    for ex_date, candidates in by_date.items():
        cutoff = f"{ex_date}T{cutoff_time}+08:00"
        timely = [c for c in candidates if c.available_at <= cutoff]
        pool_candidates = timely or candidates
        latest[ex_date] = max(
            pool_candidates,
            key=lambda c: (c.available_at, c.payload.get("implementation_reference", "")),
        )
    return latest


def _replace_superseded_action(
    ctx: _SyncContext,
    retained: list[Evidence],
    kind: str,
    symbol: str,
    latest_by_date: dict[str, _ParsedDisclosure],
    *,
    extra_descriptor: dict,
) -> list[Evidence]:
    superseded_dates = set(latest_by_date)
    kept = [
        item for item in retained
        if not (
            item.metadata["kind"] == kind
            and item.payload.get("symbol") == symbol
            and item.payload.get("ex_date") in superseded_dates
        )
    ]
    for _ex_date, disc in sorted(latest_by_date.items()):
        descriptor = {
            "kind": kind,
            "source": disc.pdf_url,
            **extra_descriptor,
            "available_at": disc.available_at,
            "original": {"sha256": disc.pdf_sha, "archive_path": _archive_path(disc.pdf_sha)},
        }
        kept.append(_make_evidence(
            ctx.root, descriptor, disc.payload, collected_at=ctx.collected_at, existing=ctx.existing_by_id,
        ))
    return kept


def _announcement_available_at(row: dict, *, fallback_date: str, stop: str) -> str:
    stamp = row.get("display_time") or row.get("publishTime") or ""
    if isinstance(stamp, str) and stamp.strip():
        cleaned = stamp.strip().replace("/", "-")
        match = re.match(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})", cleaned)
        if match and match.group(2) != "00:00:00":
            candidate = f"{match.group(1)}T{match.group(2)}+08:00"
            if candidate <= f"{stop}T15:31:00+08:00":
                return candidate
    day = parse_iso_date(fallback_date[:10])
    candidate = f"{day}T09:00:00+08:00"
    cap = f"{stop}T15:31:00+08:00"
    return candidate if candidate <= cap else cap


def _dividend_cash_per_share(payload: dict) -> float:
    amount = float(payload["amount"])
    return amount / 10.0 if payload.get("amount_unit") == "per_10_shares" else amount


def _merge_corporate_actions(
    ctx: _SyncContext,
    evidence: list[Evidence],
    symbol: str,
    pool_start: str,
    stop: str,
    parsed_dividends: list[_ParsedDisclosure],
    parsed_shares: list[_ParsedDisclosure],
    sina_events: list[dict],
) -> list[Evidence]:
    """Merge parsed cash/split disclosures, cross-check against Sina s/u, and update dividend_query."""
    retained = [
        item for item in evidence
        if not (item.metadata["kind"] == "dividend_query" and item.payload.get("symbol") == symbol)
    ]
    latest_divs = _select_latest_disclosures(parsed_dividends, pool_start, stop)
    retained = _replace_superseded_action(
        ctx, retained, "dividend_announcement", symbol, latest_divs, extra_descriptor={"source_role": ISSUER_ANNOUNCEMENT},
    )
    latest_shares = _select_latest_disclosures(parsed_shares, pool_start, stop, cutoff_time="09:30:00")
    retained = _replace_superseded_action(
        ctx, retained, "share_adjustment_announcement", symbol, latest_shares, extra_descriptor={},
    )

    div_by_date = {
        item.payload["ex_date"]: item
        for item in retained
        if item.metadata["kind"] == "dividend_announcement"
        and item.payload.get("symbol") == symbol
        and item.payload.get("stage") == "implementation"
        and pool_start <= (item.payload.get("ex_date") or "") <= stop
    }
    share_by_date = {
        item.payload["ex_date"]: item
        for item in retained
        if item.metadata["kind"] == "share_adjustment_announcement"
        and item.payload.get("symbol") == symbol
        and pool_start <= (item.payload.get("ex_date") or "") <= stop
    }

    sina_cash_dates: set[str] = set()
    sina_share_dates: set[str] = set()
    for event in sina_events:
        ex_date = event["ex_date"]
        if abs(event["share_ratio"] - 1.0) > 1e-6:
            sina_share_dates.add(ex_date)
            share_item = share_by_date.get(ex_date)
            if share_item is None or abs(float(share_item.payload["ratio"]) - event["share_ratio"]) > 1e-4:
                raise ValueError(
                    f"Sina detected unverified share adjustment for {symbol} on {ex_date} "
                    f"(ratio={event['share_ratio']:.6f}) without matching official announcement."
                )
        if abs(event["cash_per_share"]) > 1e-6:
            sina_cash_dates.add(ex_date)
            div_item = div_by_date.get(ex_date)
            if div_item is None:
                raise ValueError(
                    f"Sina detected cash dividend for {symbol} on {ex_date} "
                    f"({event['cash_per_share']:.6f} CNY/share) without official implementation terms."
                )
            payload = div_item.payload
            if not (payload.get("record_date") and payload.get("pay_date")):
                raise ValueError(
                    f"Official dividend announcement for {symbol} on {ex_date} lacks record_date/pay_date."
                )
            if abs(_dividend_cash_per_share(payload) - event["cash_per_share"]) > 5e-4:
                raise ValueError(
                    f"Official dividend amount for {symbol} on {ex_date} conflicts with Sina s/u factor "
                    f"({event['cash_per_share']:.6f} CNY/share)."
                )

    for ex_date in sorted(div_by_date):
        if ex_date not in sina_cash_dates:
            raise ValueError(
                f"Dividend announcement for {symbol} on {ex_date} conflicts with Sina s/u factors (no Sina cash event)."
            )
    for ex_date in sorted(share_by_date):
        if ex_date not in sina_share_dates:
            raise ValueError(
                f"Share adjustment announcement for {symbol} on {ex_date} conflicts with Sina s/u factors."
            )

    has_any_div = any(
        item.metadata["kind"] == "dividend_announcement" and item.payload.get("symbol") == symbol
        for item in retained
    )
    if not has_any_div:
        query_descriptor = {
            "kind": "dividend_query",
            "source": f"sina-and-exchange-disclosures:{symbol}",
            "available_at": f"{stop}T15:31:00+08:00",
        }
        query_payload = {
            "symbol": symbol,
            "start": pool_start,
            "end": stop,
            "status": "no_events",
            "events": [],
        }
        retained.append(_make_evidence(
            ctx.root, query_descriptor, query_payload, collected_at=ctx.collected_at, existing=ctx.existing_by_id,
        ))
    return retained


def _known_tdx_suspensions(evidence: list[Evidence], symbol: str, start: str, end: str) -> set[str]:
    days: set[str] = set()
    for item in evidence:
        meta = item.metadata
        if meta["kind"] == "price_archive" and meta.get("provider") == TDX_DAILY:
            req = meta.get("request", {})
            if req.get("symbol") != symbol:
                continue
            for row in item.payload.get("records", []):
                if isinstance(row, dict) and row.get("status") == "suspended" and start <= row.get("date", "") <= end:
                    days.add(row["date"])
    return days


def sync_pool(root: Path, pool_path: Path, start: str | None = None, through: str | None = None) -> dict:
    """Acquire settled ETF bars, TDX references, exchange statuses, and verified dividends."""
    from prajnatrade.etf_acquisition import (
        VOLUME_CONVENTION,
        acquisition_clock,
        build_sse_trading_status,
        build_szse_trading_status,
        extract_sina_etf_events,
        fetch_listing_discoveries,
        fetch_sina_adjust_factors,
        fetch_sse_announcements,
        fetch_szse_announcements,
        fetch_szse_halts,
        fetch_tdx_daily_package,
        is_etf_dividend_title,
        is_etf_halt_title,
        is_etf_share_adjustment_title,
        latest_settled_day,
        parse_etf_dividend_pdf,
        parse_etf_share_adjustment_pdf,
        parse_sse_halt_pdf,
        parse_tdx_daily_package,
    )

    pool = json.loads(pool_path.read_bytes())
    stock_pool_lots(pool)
    if asset_class(pool) != ETF:
        raise ValueError("sync-pool requires a cn_etf stock_pool.")
    explicit_start = parse_iso_date(start) if start is not None else None
    now = acquisition_clock()
    settled = latest_settled_day(now)
    explicit_stop = parse_iso_date(through) if through is not None else None
    if explicit_stop is not None and explicit_stop > settled:
        raise ValueError("Unsettled ETF session: finalization is 15:31 Asia/Shanghai (after 15:30 post-close trading).")
    if explicit_start is not None and explicit_stop is not None and explicit_start > explicit_stop:
        raise ValueError("Pool start is after the settled market cutoff.")

    root = _store(root, create=True)
    with _writer_lock(root):
        base = None
        if (root / "current").exists():
            base, _ = _resolve_build(root, None)
            if base["stock_pool"] != pool or base["data_kind"] != "real":
                raise ValueError("Pool sync must keep the current build's real ETF pool.")
        evidence = [_content_evidence(item) for item in _archived_evidence(root, base)] if base else []
        existing_by_id = {item.metadata["id"]: item for item in evidence}

        prior_through = base.get("market_through") if base else None
        prior_start = base.get("market_start") if base else None
        if explicit_start is None and prior_through is None:
            raise ValueError("Pool sync requires --start when no prior synced current build exists.")

        listing_dates = _check_route_a_seed(pool, evidence)
        ctx = _SyncContext(root=root, collected_at=now.isoformat(), existing_by_id=existing_by_id)

        cal_anchor = explicit_start or prior_through or settled
        cal_edge = explicit_stop or settled
        has_szse = "SZSE" in {sec["exchange"] for sec in pool["securities"]}
        fetched_months: set[tuple[str, str]] = set()
        if has_szse:
            evidence = _ingest_szse_calendar_months(
                ctx, evidence, min(cal_anchor, cal_edge), cal_edge,
                need_next_session=False, fetched_months=fetched_months,
            )

        stop = explicit_stop if explicit_stop is not None else latest_confirmed_session(pool, evidence, settled)
        if has_szse:
            evidence = _ingest_szse_calendar_months(
                ctx, evidence, stop, stop,
                need_next_session=True, fetched_months=fetched_months,
            )

        if explicit_start is None:
            assert prior_through is not None
            if stop < prior_through:
                raise ValueError(f"Settled market cutoff {stop} precedes current synced build {prior_through}.")
            pool_start = prior_start or min(
                (item.metadata["request"]["start"] for item in evidence
                 if item.metadata["kind"] == "price_archive" and "start" in item.metadata.get("request", {})),
                default=prior_through,
            )
            next_day = (date.fromisoformat(prior_through) + timedelta(days=1)).isoformat()
            fetch_start = min(next_day, stop)
            reconcile_start = max(pool_start, (date.fromisoformat(prior_through) - timedelta(days=5)).isoformat())
        else:
            if explicit_start > stop:
                raise ValueError(
                    "Pool start is after the latest confirmed settled session."
                    if through is None else "Pool start is after the settled market cutoff."
                )
            if prior_through is not None and explicit_start > prior_through:
                gap_start = (date.fromisoformat(prior_through) + timedelta(days=1)).isoformat()
                gap_end = (date.fromisoformat(explicit_start) - timedelta(days=1)).isoformat()
                if skipped := confirmed_sessions(pool, evidence, gap_start, gap_end):
                    raise ValueError(
                        f"Explicit --start {explicit_start} skips confirmed trading session(s) after "
                        f"{prior_through}: {', '.join(skipped)}."
                    )
            pool_start = min(prior_start, explicit_start) if prior_start else explicit_start
            fetch_start = explicit_start
            reconcile_start = explicit_start

        require_calendar_coverage(pool, evidence, min(pool_start, fetch_start), stop)
        if stop not in confirmed_sessions(pool, evidence, stop, stop):
            raise ValueError(f"Market cutoff {stop} must be a confirmed trading session.")

        all_sessions = confirmed_sessions(pool, evidence, pool_start, stop)
        if not all_sessions:
            raise ValueError(f"No confirmed trading sessions in {pool_start}–{stop}.")
        _check_profile_interval(pool, evidence, all_sessions, listing_dates)

        fetch_sessions = confirmed_sessions(pool, evidence, fetch_start, stop)
        reconcile_sessions = confirmed_sessions(pool, evidence, reconcile_start, stop)

        # 1. Tencent unadjusted daily bars + Sina qfq/hfq self-checked factors
        sina_events: dict[str, list[dict]] = {}
        for security in pool["securities"]:
            exchange, symbol = security["exchange"], security["symbol"]
            evidence = _fetch_tencent_bars(ctx, evidence, exchange, symbol, reconcile_start, stop)
            (qfq_desc, qfq_raw), (hfq_desc, hfq_raw) = fetch_sina_adjust_factors(exchange, symbol)
            _archive_acquisition(ctx.root, qfq_desc, qfq_raw, ctx.collected_at)
            _archive_acquisition(ctx.root, hfq_desc, hfq_raw, ctx.collected_at)
            sina_events[symbol] = extract_sina_etf_events(qfq_raw, hfq_raw, symbol, pool_start, stop)

        # 2. TDX daily post-close packages across reconcile_sessions (exact volume + ex-div price_reference + suspensions)
        tdx_suspended: dict[str, set[str]] = {
            sec["symbol"]: _known_tdx_suspensions(evidence, sec["symbol"], reconcile_start, stop)
            for sec in pool["securities"]
        }
        first_active_by_symbol = {
            sec["symbol"]: next((d for d in all_sessions if d >= listing_dates[sec["symbol"]]), None)
            for sec in pool["securities"]
        }
        for day in reconcile_sessions:
            targets: dict[str, set[str]] = {}
            for sec in pool["securities"]:
                if day >= listing_dates[sec["symbol"]]:
                    targets.setdefault(sec["exchange"], set()).add(sec["symbol"])
            if not targets:
                continue
            zip_url, zip_bytes = fetch_tdx_daily_package(day)
            zip_receipt = _archive_acquisition(
                ctx.root, {"kind": "tdx_daily_package", "source": zip_url, "date": day}, zip_bytes, ctx.collected_at,
            )
            original_ref = {"sha256": zip_receipt["sha256"], "archive_path": zip_receipt["archive_path"]}
            parsed = parse_tdx_daily_package(zip_bytes, day, targets)
            for (exchange, symbol), row in sorted(parsed.items()):
                tdx_suspended[symbol].discard(day)
                if row.get("status") == "suspended":
                    tdx_suspended[symbol].add(day)
                record = dict(row)
                if day == first_active_by_symbol[symbol]:
                    if any(ev["ex_date"] == day for ev in sina_events[symbol]):
                        raise ValueError(
                            f"Initial pool session {day} is an ex-right/ex-dividend date for {symbol}; "
                            "start --start at an earlier session so unadjusted previous_close is evidenced."
                        )
                    record["previous_close"] = record["price_reference"]
                tdx_payload = {
                    "exchange": exchange,
                    "symbol": symbol,
                    "price_basis": "unadjusted",
                    "volume_unit": "shares",
                    "records": [record],
                }
                tdx_descriptor = {
                    "kind": "price_archive",
                    "provider": TDX_DAILY,
                    "source": zip_url,
                    "available_at": f"{day}T15:31:00+08:00",
                    "original": original_ref,
                    "request": {
                        "exchange": exchange,
                        "symbol": symbol,
                        "start": day,
                        "end": day,
                        "availability_policy": "etf_after_close_v1",
                    },
                }
                tdx_ev = _make_evidence(
                    ctx.root, tdx_descriptor, tdx_payload, collected_at=ctx.collected_at, existing=ctx.existing_by_id,
                )
                evidence = _slice_ranged_evidence(evidence, tdx_ev, match_provider=True)

        # 3. Independent exchange trading statuses + paginated disclosures + PDF extraction
        ann_start = (date.fromisoformat(reconcile_start) - timedelta(days=30)).isoformat()
        halt_lookback_start = (date.fromisoformat(reconcile_start) - timedelta(days=10)).isoformat()
        for security in pool["securities"]:
            exchange, symbol = security["exchange"], security["symbol"]
            active_reconcile = [day for day in reconcile_sessions if day >= listing_dates[symbol]]
            parsed_dividends: list[_ParsedDisclosure] = []
            parsed_shares: list[_ParsedDisclosure] = []

            if exchange == "SZSE":
                halt_pages, halt_rows = fetch_szse_halts(symbol, reconcile_start, stop)
                for descriptor, raw in halt_pages:
                    _archive_acquisition(ctx.root, descriptor, raw, ctx.collected_at)
                if active_reconcile:
                    evidence = _merge_trading_status(
                        ctx,
                        evidence,
                        exchange=exchange,
                        symbol=symbol,
                        provider=SZSE_HALT_1798,
                        source="https://www.szse.cn/api/report/ShowReport/data?CATALOGID=1798",
                        stop=stop,
                        active_reconcile=active_reconcile,
                        records=build_szse_trading_status(
                            symbol, active_reconcile, halt_rows, tdx_suspended[symbol],
                        ),
                    )
                ann_pages, ann_rows = fetch_szse_announcements(symbol, ann_start, stop)
                for descriptor, raw in ann_pages:
                    _archive_acquisition(ctx.root, descriptor, raw, ctx.collected_at)
                for row in ann_rows:
                    title = row.get("title") or ""
                    pdf_url = row.get("pdf_url")
                    if not pdf_url or not (is_etf_dividend_title(title) or is_etf_share_adjustment_title(title)):
                        continue
                    pdf_sha, text = _fetch_disclosure_pdf(ctx, pdf_url, "https://www.szse.cn/", symbol)
                    avail = _announcement_available_at(row, fallback_date=row["publishTime"], stop=stop)
                    ref = str(row.get("id") or row.get("attachPath") or pdf_sha[:16])
                    if is_etf_dividend_title(title):
                        parsed = parse_etf_dividend_pdf(text, symbol, ref, available_at=avail)
                        if parsed is not None:
                            parsed_dividends.append(_ParsedDisclosure(parsed, pdf_url, pdf_sha, avail))
                    if is_etf_share_adjustment_title(title):
                        parsed = parse_etf_share_adjustment_pdf(text, symbol, ref)
                        if parsed is not None:
                            parsed_shares.append(_ParsedDisclosure(parsed, pdf_url, pdf_sha, avail))
            else:
                ann_pages, ann_rows = fetch_sse_announcements(symbol, ann_start, stop)
                for descriptor, raw in ann_pages:
                    _archive_acquisition(ctx.root, descriptor, raw, ctx.collected_at)
                halt_events: list[dict] = []
                for row in ann_rows:
                    title = row["title"]
                    notice_day = str(row.get("notice_date") or "")[:10]
                    pdf_url = row["pdf_url"]
                    is_halt = is_etf_halt_title(title) and notice_day >= halt_lookback_start
                    is_div = is_etf_dividend_title(title)
                    is_share = is_etf_share_adjustment_title(title)
                    if not (is_halt or is_div or is_share):
                        continue
                    pdf_sha, text = _fetch_disclosure_pdf(ctx, pdf_url, "https://data.eastmoney.com/", symbol)
                    avail = _announcement_available_at(row, fallback_date=notice_day or stop, stop=stop)
                    if is_halt:
                        halt_events.extend(parse_sse_halt_pdf(text, symbol, notice_day or stop))
                    if is_div:
                        parsed = parse_etf_dividend_pdf(text, symbol, row["art_code"], available_at=avail)
                        if parsed is not None:
                            parsed_dividends.append(_ParsedDisclosure(parsed, pdf_url, pdf_sha, avail))
                    if is_share:
                        parsed = parse_etf_share_adjustment_pdf(text, symbol, row["art_code"])
                        if parsed is not None:
                            parsed_shares.append(_ParsedDisclosure(parsed, pdf_url, pdf_sha, avail))
                if active_reconcile:
                    evidence = _merge_trading_status(
                        ctx,
                        evidence,
                        exchange=exchange,
                        symbol=symbol,
                        provider=SSE_STATUS,
                        source="https://np-anotice-stock.eastmoney.com/api/security/ann",
                        stop=stop,
                        active_reconcile=active_reconcile,
                        records=build_sse_trading_status(
                            symbol, active_reconcile, halt_events, tdx_suspended[symbol],
                        ),
                    )

            evidence = _merge_corporate_actions(
                ctx, evidence, symbol, pool_start, stop, parsed_dividends, parsed_shares, sina_events[symbol],
            )

        # 4. Archive listing discoveries (SZSE 1945 + SSE ETFGM_SEARCH_L)
        for descriptor, raw in fetch_listing_discoveries(pool, stop):
            _archive_acquisition(ctx.root, descriptor, raw, ctx.collected_at)

        evidence.sort(key=lambda item: item.metadata["id"])
        build_id = _publish(
            root,
            {"stock_pool": pool, "data_kind": "real"},
            evidence,
            market_start=pool_start,
            market_through=stop,
            content_identity=True,
        )
    return {
        "status": "synced",
        "data_kind": "real",
        "build_id": build_id,
        "pool_start": pool_start,
        "fetch_start": fetch_start,
        "through_date": stop,
        "backfilled_sessions": len(fetch_sessions),
        "volume_convention": VOLUME_CONVENTION,
        "acquisition_scope": "verified exchange bars, statuses, calendars, and dividend cross-checks",
    }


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
    if cutoff := manifest.get("market_through"):
        rows = {kind: [row for row in table if row["date"] <= cutoff] for kind, table in rows.items()}
    snapshot = snapshot_payload(manifest, rows)
    output = _json(snapshot) + "\n"
    write_text_atomic(path, output, mode=0o600)
    return {
        "status": "exported", "data_kind": manifest["data_kind"],
        "build_id": manifest["build_id"], "sha256": _sha256(output.encode("utf-8")),
    }


def export_shadow_feed(root: Path, path: Path, through_date: str, build_id: str | None = None) -> dict:
    """Freeze market rows independently of the independently evidenced next exchange session."""
    root = _store(root)
    if path.resolve().is_relative_to(root):
        raise ValueError("Shadow feed output must be outside the data root.")
    through = parse_iso_date(through_date)
    manifest, rows = _resolve_build(root, build_id)
    if asset_class(manifest["stock_pool"]) != ETF:
        raise ValueError("export-shadow-feed requires a cn_etf stock_pool.")
    evidence = _archived_evidence(root, manifest)
    next_session = next_confirmed_session(manifest["stock_pool"], evidence, through)
    replayed, quality = replay(
        manifest["stock_pool"],
        evidence,
        data_kind=manifest["data_kind"],
        market_start=manifest.get("market_start"),
        market_through=through,
    )
    if quality["common_range"]["end"] != through:
        raise ValueError(f"Market cutoff {through} must be a confirmed trading session.")
    selected = {
        kind: [row for row in table if row["date"] <= (next_session if kind == "calendar" else through)]
        for kind, table in rows.items()
    }
    if selected["raw_bars"] != replayed["raw_bars"]:
        raise ValueError("Parquet market rows differ from archived evidence replay.")
    payload = snapshot_payload({**manifest, "quality": quality}, selected)
    for item in payload.get("evidence", {}).get("items", []):
        item.pop("original_sha256", None)
    payload.update(schema_version=3, symbols=list(
        security["symbol"] for security in manifest["stock_pool"]["securities"]
    ))
    output = _json(payload) + "\n"
    write_text_atomic(path, output, mode=0o600)
    return {
        "status": "exported", "data_kind": manifest["data_kind"], "build_id": manifest["build_id"],
        "through_date": through, "next_session": next_session, "sha256": _sha256(output.encode()),
    }
