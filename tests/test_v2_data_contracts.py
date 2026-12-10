import json
from dataclasses import FrozenInstanceError, replace

import pytest

from prajna_core.contracts.data import (
    DataRequirement,
    DataSnapshot,
    DateRange,
    DevDataProjection,
    SplitDescriptor,
)

CALENDAR = tuple(f"2026-01-{day:02d}" for day in range(1, 11))


def test_data_requirement_validates_ordered_history_and_data_kind():
    requirement = DataRequirement(
        universe=("510300",),
        market="cn_etf",
        data_kinds=("bars", "status"),
        frequency="1d",
        price_basis="unadjusted",
        history_range=DateRange(CALENDAR[0], CALENDAR[-1]),
    )
    assert requirement.to_json()["history_range"] == {"start": CALENDAR[0], "end": CALENDAR[-1]}
    with pytest.raises(ValueError, match="start"):
        DateRange(CALENDAR[-1], CALENDAR[0])
    with pytest.raises(ValueError, match="data_kinds"):
        replace(requirement, data_kinds=("unknown",))


def test_snapshot_binds_calendar_cut_and_hashes():
    descriptor = SplitDescriptor(
        development=DateRange(CALENDAR[0], CALENDAR[6]),
        trailing=DateRange(CALENDAR[7], CALENDAR[-1]),
        development_hash="dev-content",
        trailing_hash="trailing-content",
    )
    snapshot = DataSnapshot(
        build_id="build", snapshot_id="snapshot", trading_calendar=list(CALENDAR),
        as_of=CALENDAR[-1], split_descriptor=descriptor, quality_summary={"missing_sessions": 0},
    )
    assert snapshot.trading_calendar == CALENDAR
    assert snapshot.to_json()["quality_summary"] == {"missing_sessions": 0}
    assert snapshot.split_identity != replace(descriptor, trailing_hash="revised").identity
    assert snapshot.to_json()["split_identity"] == descriptor.identity
    with pytest.raises(FrozenInstanceError):
        snapshot.build_id = "other"
    with pytest.raises(ValueError, match="70/30"):
        replace(snapshot, split_descriptor=replace(
            descriptor,
            development=DateRange(CALENDAR[0], CALENDAR[5]),
            trailing=DateRange(CALENDAR[6], CALENDAR[-1]),
        ))


@pytest.mark.parametrize(
    "trusted_field", ["build_id", "trailing_hash", "full_interval_quality", "quality_summary"]
)
def test_dev_serialization_does_not_accept_nested_trusted_fields(trusted_field):
    quality = {"by_asset": [{"missing": 0}]}
    projection = DevDataProjection(
        dev_snapshot_id="dev", dev_slice_digest="dev-content", dev_calendar=CALENDAR[:7],
        dev_as_of=CALENDAR[6], trading_status=[], corporate_actions=[], quality_metadata=quality,
    )
    quality["by_asset"][0][trusted_field] = "not visible"
    assert json.loads(json.dumps(projection.to_json()))["quality_metadata"] == {
        "by_asset": [{"missing": 0}]
    }
    for field in ("trading_status", "corporate_actions"):
        with pytest.raises(ValueError, match="trusted-only"):
            replace(projection, **{field: [quality]})
    with pytest.raises(ValueError, match="trusted-only"):
        replace(projection, quality_metadata=quality)
    with pytest.raises(TypeError):
        DevDataProjection(**projection.to_json(), **{trusted_field: "not visible"})


def test_dev_cutoff_cannot_disclose_later_calendar_dates():
    with pytest.raises(ValueError, match="dev_as_of"):
        DevDataProjection(
            dev_snapshot_id="dev", dev_slice_digest="dev-content", dev_calendar=CALENDAR[:7],
            dev_as_of=CALENDAR[-1], trading_status=[], corporate_actions=[], quality_metadata={},
        )
