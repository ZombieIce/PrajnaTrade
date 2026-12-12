"""Immutable, verifiable archive for the V2 automatic-history Build policy."""

import json
import re
import tempfile
from hashlib import sha256
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest

_TABLES = ("calendar", "raw_bars", "corporate_actions", "dividend_facts", "derived")
_TABLE_FIELDS = ("date", "symbol", "open", "high", "low", "close", "volume", "trading_status", "available_at")


def read_archived_bytes(root: Path, ref: dict) -> bytes:
    expected = legacy_v1.raw_archive_path(ref["sha256"])
    if ref["archive_path"] != expected:
        raise ValueError("Invalid history Build evidence archive path.")
    return legacy_v1.checked_bytes(root / expected, ref["sha256"], "history Build evidence")


def publish_history_build(root: Path, build: dict, snapshot: dict, *, observed: bool = False) -> str:
    """Publish atomically under the caller's data-lake writer lock."""
    build_id = digest(build)
    if observed != (build.get("scope") == "observed"):
        raise ValueError("History Build scope does not match its store.")
    root = root / ("observed_history" if observed else "auto_history") / "builds"
    root.mkdir(parents=True, exist_ok=True)
    destination = root / build_id
    if destination.exists():
        read_history_build(root.parents[1], build_id, observed=observed)
        return build_id
    with tempfile.TemporaryDirectory(dir=root, prefix=".staging-") as stage:
        staged = Path(stage)
        files = {}
        for key in _TABLES:
            rows = build["rows"][key]
            columns = {
                name: pa.array([row.get(name) for row in rows])
                for name in _TABLE_FIELDS if any(name in row for row in rows)
            }
            columns["row_json"] = pa.array([canonical_json(row) for row in rows], type=pa.string())
            path = staged / f"{key}.parquet"
            pq.write_table(pa.table(columns), path)
            files[path.name] = sha256(path.read_bytes()).hexdigest()
        receipt = {
            "scope": build.get("scope", "authority"), "data_kind": build["data_kind"],
            "build_id": build_id, "build": {k: v for k, v in build.items() if k != "rows"},
            "snapshot": snapshot, "files": files,
        }
        (staged / "manifest.json").write_text(canonical_json(receipt) + "\n", encoding="utf-8")
        target = staged / "artifact"
        target.mkdir()
        for path in sorted(staged.iterdir()):
            if path != target:
                path.rename(target / path.name)
        target.rename(destination)
    return build_id


def read_history_build(root: Path, build_id: str, *, observed: bool = False) -> tuple[dict, dict]:
    if not re.fullmatch(r"[a-f0-9]{64}", build_id):
        raise ValueError("Invalid automatic-history Build ID.")
    target = root / ("observed_history" if observed else "auto_history") / "builds" / build_id
    manifest = json.loads((target / "manifest.json").read_bytes())
    if manifest["build_id"] != build_id:
        raise ValueError("Automatic-history Build manifest identifies another Build.")
    body = manifest["build"]
    if observed != (body.get("scope") == "observed"):
        raise ValueError("History Build scope does not match its store.")
    if (observed or body.get("schema_version", 0) >= 3) and (
        manifest.get("scope") != body.get("scope") or manifest.get("data_kind") != body.get("data_kind")
    ):
        raise ValueError("Automatic-history Build authority labels differ from its receipt.")
    rows = {}
    for key in _TABLES:
        filename = f"{key}.parquet"
        legacy_v1.checked_bytes(target / filename, manifest["files"][filename], "automatic-history Parquet")
        table = pq.read_table(target / filename)
        rows[key] = [json.loads(value) for value in table["row_json"].to_pylist()]
        expected_columns = {name for name in _TABLE_FIELDS if any(name in row for row in rows[key])}
        if set(table.column_names) != {"row_json", *expected_columns} or any(
            table[name].to_pylist() != [row.get(name) for row in rows[key]] for name in expected_columns
        ):
            raise ValueError(f"Automatic-history Parquet columns do not match canonical {key} rows.")
    build, snapshot = {**manifest["build"], "rows": rows}, manifest["snapshot"]
    if digest(build) != build_id or digest(snapshot) != build["snapshot_id"]:
        raise ValueError("Automatic-history Build or strategy snapshot identity differs from its receipt.")
    for meta in build["evidence"]:
        if meta["id"] != legacy_v1.evidence_id({k: v for k, v in meta.items() if k != "id"}):
            raise ValueError("Automatic-history evidence identity differs from its receipt.")
    for ref in archive_references(build):
        read_archived_bytes(root, ref)
    return build, snapshot


def archive_references(build: dict):
    unique = {}
    all_refs = [*build["evidence"], *build["authority_raw"], *build.get("observed_raw", [])]
    for scope in build["factors"].values():
        all_refs.extend(scope["receipts"])
    for ref in all_refs:
        unique[ref["archive_path"]] = ref
        if original := ref.get("original"):
            unique[original["archive_path"]] = original
    return unique.values()
