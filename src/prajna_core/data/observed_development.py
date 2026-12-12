"""Trusted projection of the anchored observed research axis."""

from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts import DateRange
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.development import OBSERVED_AXIS, materialize_dev_projection
from prajna_core.data.history_build import read_history_build


def project_observed_build(data_root: Path, build_id: str) -> dict:
    """Export an anchor-bounded 70/30 view but persist split proof only in the trusted lake."""
    lake = legacy_v1.store_root(data_root / "market_data")
    with legacy_v1.writer_lock(lake):
        return _project(data_root, lake, build_id)


def _project(data_root: Path, lake: Path, build_id: str) -> dict:
    build, snapshot = read_history_build(lake, build_id, observed=True)
    if snapshot.get("date_axis") != OBSERVED_AXIS or snapshot.get("formal_validation_eligible") is not False:
        raise ValueError("Invalid observed Build research policy")
    calendar = tuple(day for day in snapshot["calendar"] if day >= snapshot["nav_start"])
    if len(calendar) < 2:
        return {"discovery_status": "blocked", "discovery_reason": "observed_axis_needs_two_sessions"}
    data = {**build["rows"], "calendar": [{"date": day, "basis": "observed"} for day in calendar]}
    materialized = materialize_dev_projection(
        data, dev_snapshots=data_root / "dev_snapshots", build_id=build_id,
        snapshot_id=build["snapshot_id"], history_range=DateRange(calendar[0], calendar[-1]),
        as_of=calendar[-1], data_kind=build["data_kind"], execution_evidence_version=None,
        observed_symbols=snapshot["universe"],
    )
    receipt = {
        "scope": "observed", "data_kind": build["data_kind"], "date_axis": OBSERVED_AXIS,
        "formal_validation_eligible": False, **materialized.snapshot.to_json(),
        "dev_snapshot_id": materialized.projection.dev_snapshot_id,
    }
    identity = digest(receipt)
    content = canonical_json(receipt) + "\n"
    path = lake / "observed_history" / "snapshot_receipts" / f"{identity}.json"
    if path.exists() and path.read_text(encoding="ascii") != content:
        raise ValueError("Existing observed split receipt differs from its identity")
    if not path.exists():
        legacy_v1.write_text_atomic(path, content, mode=0o600)
    days = materialized.projection.dev_calendar
    return {
        "discovery_status": "ready" if len(days) > 1 else "insufficient_development_sessions",
        "snapshot_receipt_id": identity, "dev_snapshot_id": materialized.projection.dev_snapshot_id,
        "development": {"start": days[0], "end": days[-1], "sessions": len(days)},
    }
