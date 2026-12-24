"""Independent invented observations: never a protected market source."""

from copy import deepcopy

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data.etf_shadow_fixture import (
    FIXTURE_RECIPES,
    fixture_day_refs_digest,
    fixture_metadata,
    fixture_packet,
    verify_fixture_day,
)


def test_independent_observed_recipe_binds_daily_receipt_and_query_clocks():
    recipe = FIXTURE_RECIPES[0]
    metadata = fixture_metadata(recipe)
    assert metadata["data_kind"] == "synthetic" and metadata["permission"] == "synthetic_only"
    assert metadata["calendar"][0] > "2024-03-31"
    assert metadata["calendar"] == sorted(set(metadata["calendar"]))
    assert len(metadata["symbols"]) == 13
    day = metadata["calendar"][0]
    packet = fixture_packet(recipe, day)
    assert packet == fixture_packet(recipe, day)
    checked = verify_fixture_day(metadata, day, packet, digest(packet))
    assert checked["status"] == "ready" and checked["actual_forward"] is False
    assert checked["cutoff"] == day + "T15:31:00+08:00"
    assert checked["job_at"] == day + "T18:00:00+08:00"
    assert len(checked["observations"]) == len(metadata["symbols"]) * 3
    for row in checked["observations"]:
        assert row["effective_at"] <= row["system"]["received_at"] <= row["system"]["queryable_observed_by"]
        assert row["release"]["upper"] == row["system"]["queryable_observed_by"]
        assert row["record_id"] and row["value_sha256"] == digest({"value": row["value"], "unit": row["unit"]})
    with pytest.raises(ValueError):
        fixture_packet(recipe, "2024-03-01")
    with pytest.raises(ValueError):
        fixture_metadata("real")


@pytest.mark.parametrize("recipe,reason", [
    ("shadow-replay-late-query-v1", "queryability_not_proven_by_cutoff"),
    ("shadow-replay-missing-query-v1", "queryability_unproven"),
    ("shadow-replay-late-receipt-v1", "received_after_cutoff"),
])
def test_late_or_unproven_synthetic_observation_is_not_a_timely_economic_input(recipe, reason):
    metadata = fixture_metadata(recipe)
    day = "2025-04-02"
    packet = fixture_packet(recipe, day)
    checked = verify_fixture_day(metadata, day, packet, digest(packet))
    assert checked["status"] == "hold" and not checked["observations"]
    assert checked["actual_forward"] is False and reason in checked["reasons"]
    assert checked["job_at"] == day + "T18:00:00+08:00"


def test_synthetic_confirmed_halt_has_status_not_an_invented_price():
    recipe = "shadow-replay-halt-v1"
    metadata = fixture_metadata(recipe)
    day = "2025-04-02"
    packet = fixture_packet(recipe, day)
    checked = verify_fixture_day(metadata, day, packet, digest(packet))
    assert checked["status"] == "ready"
    first = metadata["symbols"][0]
    rows = [row for row in checked["observations"] if row["symbol"] == first]
    assert len(rows) == 1 and rows[0]["field"] == "suspended" and rows[0]["value"] is True
    assert checked["gaps"] == [{"session": day, "symbol": first, "reason": "confirmed_halt"}]


def test_tampered_or_misbound_event_record_is_not_observation_evidence():
    metadata = fixture_metadata(FIXTURE_RECIPES[0])
    day = metadata["calendar"][0]
    packet = fixture_packet(FIXTURE_RECIPES[0], day)
    expected = digest(packet)
    changed = deepcopy(packet)
    event = next(e for e in changed["events"] if e["kind"] == "query")
    event["observed_at"] = day + "T00:00:00+08:00"
    with pytest.raises(ValueError, match="digest"):
        verify_fixture_day(metadata, day, changed, expected)
    event["id"] = digest({k: v for k, v in event.items() if k != "id"})
    with pytest.raises(ValueError, match="clock"):
        verify_fixture_day(metadata, day, changed, digest(changed))
    with pytest.raises(ValueError):
        verify_fixture_day(metadata, metadata["calendar"][1], packet, expected)


def test_source_with_one_missing_fact_cannot_infer_zero_or_halt():
    metadata = fixture_metadata(FIXTURE_RECIPES[0])
    day = metadata["calendar"][0]
    packet = fixture_packet(FIXTURE_RECIPES[0], day)
    fact = next(e for e in packet["events"] if e["kind"] == "fact" and e["field"] == "etf_close")
    packet["events"] = [e for e in packet["events"] if e["id"] != fact["id"] and e.get("fact_id") != fact["id"]]
    checked = verify_fixture_day(metadata, day, packet, digest(packet))
    assert checked["status"] == "hold" and checked["reasons"] == ["missing_observation"]
    assert not checked["observations"] and not checked["gaps"]


@pytest.mark.parametrize("recipe", FIXTURE_RECIPES)
def test_fixed_recipe_digest_pins_every_independent_day(recipe):
    days = fixture_metadata(recipe)["calendar"]
    assert digest({day: digest(fixture_packet(recipe, day)) for day in days}) == fixture_day_refs_digest(recipe)


def test_only_fixed_synthetic_1800_job_is_valid():
    metadata = fixture_metadata(FIXTURE_RECIPES[0])
    day = metadata["calendar"][0]
    packet = fixture_packet(FIXTURE_RECIPES[0], day)
    packet["job_at"] = day + "T15:45:00+08:00"
    with pytest.raises(ValueError, match="job"):
        verify_fixture_day(metadata, day, packet, digest(packet))
