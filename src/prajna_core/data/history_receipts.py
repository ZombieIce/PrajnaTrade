"""Read-only operator access to frozen automatic-history snapshot receipts."""

import json
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DataSnapshot
from prajna_core.contracts.schema import canonical_json, digest, sha256_text

_STATUSES = frozenset({"ready", "scoring_only", "valuation_incomplete"})


def _receipt_path(root: Path, receipt_id: str) -> Path:
    receipt_id = sha256_text(receipt_id, "snapshot receipt ID")
    return root / "auto_history" / "snapshot_receipts" / f"{receipt_id}.json"


def publish_snapshot_receipt(root: Path, snapshot: DataSnapshot, *, data_kind: str, qualification: str) -> str:
    """Persist the exact trusted split, independent of the mutable latest attempt."""
    if data_kind not in {"synthetic", "real"} or qualification not in _STATUSES:
        raise ValueError("Invalid automatic-history snapshot receipt provenance or qualification.")
    split = snapshot.split_descriptor
    sessions = snapshot.trading_calendar
    body = {
        "schema_version": 1, "scope": "authority", "data_kind": data_kind,
        "qualification": qualification, "as_of": snapshot.as_of,
        "authorized_interval": {"start": sessions[0], "end": sessions[-1]},
        "authorized_sessions": len(sessions),
        "development_interval": split.development.to_json(),
        "development_sessions": sessions.index(split.development.end) + 1,
        "build_id": snapshot.build_id, "snapshot_id": snapshot.snapshot_id,
        "dev_snapshot_id": split.development_hash, "split_identity": snapshot.split_identity,
    }
    receipt_id = digest(body)
    content = canonical_json(body) + "\n"
    path = _receipt_path(root, receipt_id)
    if path.exists():
        if path.read_text(encoding="ascii") != content:
            raise ValueError("Existing snapshot receipt differs from its identity.")
    else:
        # Caller holds the data-lake writer lock across publication.
        legacy_v1.write_text_atomic(path, content, mode=0o600)
    return receipt_id


def read_snapshot_receipt(data_root: Path, receipt_id: str) -> dict:
    """Return the exact checked operator receipt without network or writes."""
    root = legacy_v1.store_root(data_root / "market_data")
    path = _receipt_path(root, receipt_id)
    scope = "authority"
    if not path.exists():
        path = root / "observed_history" / "snapshot_receipts" / f"{receipt_id}.json"
        scope = "observed"
    body = json.loads(path.read_bytes())
    if not isinstance(body, dict) or body.get("scope") != scope or digest(body) != receipt_id:
        raise ValueError("Automatic-history snapshot receipt differs from its identity.")
    return {**body, "status": "recorded", "snapshot_receipt_id": receipt_id}
