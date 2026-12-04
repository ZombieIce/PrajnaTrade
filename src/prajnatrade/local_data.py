"""Content-addressed evidence and immutable Parquet builds for the operator CLI."""

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterable
from contextlib import contextmanager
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
from prajnatrade.market_provider import MARKET_EVIDENCE_KINDS, fetch_market_response
from prajnatrade.market_replay import (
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


def _load_build(root: Path, path: Path, build_id: str) -> tuple[dict, dict]:
    try:
        manifest = json.loads((path / "manifest.json").read_bytes())
    except FileNotFoundError as error:
        raise ValueError(f"Build {build_id} has no manifest.") from error
    if not isinstance(manifest, dict) or manifest.get("build_id") != build_id or _build_id(manifest) != build_id:
        raise ValueError(f"Build {build_id} manifest hash mismatch.")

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
    root: Path, request: dict, evidence: list[Evidence], *, market_through: str | None = None,
    content_identity: bool = False,
) -> str:
    """Replay, verify and publish; the caller owns the exclusive writer lock."""
    provider_market = uses_provider_market(evidence)
    if request["data_kind"] == "real" and not provider_market:
        raise ValueError("Real sync requires provider market evidence.")
    rows, quality = replay(
        request["stock_pool"], evidence, data_kind=request["data_kind"], market_through=market_through,
    )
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
        build_id = _build_id(manifest)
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


def _merge_price_response(evidence: list[Evidence], fresh: Evidence) -> list[Evidence]:
    """Replace revisions of this provider's interval, retaining untouched archived slices."""
    query = fresh.metadata["request"]
    retained = []
    for old in evidence:
        meta = old.metadata
        request = meta.get("request", {})
        if (
            meta["kind"] != "price_archive" or meta.get("provider") != fresh.metadata["provider"]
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


def sync_pool(root: Path, pool_path: Path, start: str, through: str | None = None) -> dict:
    """Acquire verified endpoints; never infer missing exchange prerequisites from vendor bars."""
    from prajnatrade.etf_acquisition import (
        PREREQUISITES,
        VOLUME_CONVENTION,
        acquisition_clock,
        latest_settled_day,
        pool_responses,
        validate_discovery,
    )
    from prajnatrade.market_provider import decode_market_response

    pool = json.loads(pool_path.read_bytes())
    stock_pool_lots(pool)
    if asset_class(pool) != ETF:
        raise ValueError("sync-pool requires a cn_etf stock_pool.")
    start = parse_iso_date(start)
    now = acquisition_clock()
    settled = latest_settled_day(now)
    stop = parse_iso_date(through) if through is not None else settled
    if stop > settled:
        raise ValueError("Unsettled ETF session: finalization is 15:31 Asia/Shanghai (after 15:30 post-close trading).")
    if start > stop:
        raise ValueError("Pool start is after the settled market cutoff.")
    root = _store(root, create=True)
    with _writer_lock(root):
        base = None
        if (root / "current").exists():
            base, _ = _resolve_build(root, None)
            if base["stock_pool"] != pool or base["data_kind"] != "real":
                raise ValueError("Pool sync must keep the current build's real ETF pool.")
        evidence = [_content_evidence(item) for item in _archived_evidence(root, base)] if base else []
        if through is None and evidence:
            stop = latest_confirmed_session(pool, evidence, settled)
            if start > stop:
                raise ValueError("Pool start is after the latest confirmed settled session.")
        acquired = []
        for descriptor, raw in pool_responses(pool, start, stop):
            sha = _sha256(raw)
            archive = _archive_path(sha)
            _archive(root, raw, archive)
            receipt = {
                **descriptor, "sha256": sha, "archive_path": archive,
                "collected_at": now.isoformat(),
            }
            receipt_path = root / "acquisitions" / (_hash(receipt) + ".json")
            write_text_atomic(receipt_path, _json(receipt) + "\n", mode=0o600)
            payload = json.loads(raw)
            validate_discovery(descriptor, payload)
            if descriptor["kind"] in MARKET_EVIDENCE_KINDS:
                decode_market_response(
                    descriptor["kind"], descriptor["provider"], descriptor["request"], payload, etf=True,
                )
            if descriptor["kind"] != "price_archive":
                continue
            metadata = {**receipt, "identity_version": "content-v1"}
            item_id = _evidence_id(metadata)
            fresh = next((item for item in evidence if item.metadata["id"] == item_id), None)
            acquired.append(fresh or Evidence({"id": item_id, **metadata}, payload))
        if base is None:
            raise ValueError("ETF acquisition blocked; verified production contracts are unavailable for: " + "; ".join(PREREQUISITES) + ". Archived HTTP discovery is not dividend/status proof.")
        for fresh in acquired:
            evidence = _merge_price_response(evidence, fresh)
        require_calendar_coverage(pool, evidence, start, stop)
        evidence.sort(key=lambda item: item.metadata["id"])
        build_id = _publish(
            root, {"stock_pool": pool, "data_kind": "real"}, evidence,
            market_through=stop, content_identity=True,
        )
    return {
        "status": "synced", "data_kind": "real", "build_id": build_id, "through_date": stop,
        "volume_convention": VOLUME_CONVENTION, "acquisition_scope": "vendor bars with archived exchange prerequisites",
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
        manifest["stock_pool"], evidence, data_kind=manifest["data_kind"], market_through=through,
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
    payload.update(schema_version=3, symbols=list(
        security["symbol"] for security in manifest["stock_pool"]["securities"]
    ))
    output = _json(payload) + "\n"
    write_text_atomic(path, output, mode=0o600)
    return {
        "status": "exported", "data_kind": manifest["data_kind"], "build_id": manifest["build_id"],
        "through_date": through, "next_session": next_session, "sha256": _sha256(output.encode()),
    }
