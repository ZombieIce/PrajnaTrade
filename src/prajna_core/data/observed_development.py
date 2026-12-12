"""Trusted projection of the anchored observed research axis."""

from collections.abc import Mapping
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts import DateRange
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.development import OBSERVED_AXIS, materialize_dev_projection, visible_rows
from prajna_core.data.history_build import read_history_build
from prajna_core.market.pit import OBSERVED_INITIAL_AVAILABILITY, observed_signal_clock


def project_observed_build(data_root: Path, build_id: str, *, schedule: Mapping | None = None) -> dict:
    """Export an anchor-bounded 70/30 view but persist split proof only in the trusted lake."""
    lake = legacy_v1.store_root(data_root / "market_data")
    with legacy_v1.writer_lock(lake):
        return project_observed_locked(data_root, lake, build_id, observed_signal_clock(schedule))


def project_observed_locked(data_root: Path, lake: Path, build_id: str, clock: Mapping) -> dict:
    build, snapshot = read_history_build(lake, build_id, observed=True)
    if snapshot.get("date_axis") != OBSERVED_AXIS or snapshot.get("formal_validation_eligible") is not False:
        raise ValueError("Invalid observed Build research policy")
    # The trusted archive reports the retrospective union, including gaps
    # recovered later. A recovery must not manufacture a past decision or
    # execution session, or serve as a contemporaneous starting observation.
    observed = snapshot["calendar"]
    initial = [row for row in build["rows"]["raw_bars"]
               if row["availability_basis"] == OBSERVED_INITIAL_AVAILABILITY]
    settled = visible_rows(initial, observed, daily=True, include_status=False)
    timely = visible_rows(initial, observed, daily=True, include_status=False, observed_clock=clock)
    timely_days = {row["date"] for row in timely}
    keys = {(row["date"], row["symbol"]) for row in settled}
    adjusted = {
        (row["date"], row["symbol"]) for row in build["rows"]["derived"]
        if row.get("role") == "retrospective_valuation_only"
    }
    supported_marks = keys & adjusted
    anchor = next((
        day for day in observed if day >= snapshot["nav_start"] and day in timely_days
        and all((day, symbol) in supported_marks for symbol in snapshot["universe"])
    ), None)
    if anchor is None:
        return {"discovery_status": "blocked", "discovery_reason": "no_point_in_time_nav_anchor"}
    calendar = tuple(day for day in observed if day >= anchor and day in timely_days)
    if len(calendar) < 2:
        return {"discovery_status": "blocked", "discovery_reason": "observed_axis_needs_two_sessions"}
    data = {**build["rows"], "calendar": [{"date": day, "basis": "observed"} for day in calendar]}
    materialized = materialize_dev_projection(
        data, dev_snapshots=data_root / "dev_snapshots", build_id=build_id,
        snapshot_id=build["snapshot_id"], history_range=DateRange(calendar[0], calendar[-1]),
        as_of=calendar[-1], data_kind=build["data_kind"], execution_evidence_version=None,
        observed_symbols=snapshot["universe"], observed_clock=clock,
    )
    receipt = {
        "scope": "observed", "data_kind": build["data_kind"], "date_axis": OBSERVED_AXIS,
        "formal_validation_eligible": False, **materialized.snapshot.to_json(),
        "dev_snapshot_id": materialized.projection.dev_snapshot_id, "observed_signal_clock": clock,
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
        "observed_signal_clock": clock,
        "research_interval": {"start": anchor, "end": calendar[-1], "sessions": len(calendar)},
        "development": {"start": days[0], "end": days[-1], "sessions": len(days)},
    }
