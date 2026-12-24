"""Fixed invented opening evidence and source custody guards, no actual account."""

from copy import deepcopy
from inspect import signature

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_synthetic_phase_source as source
from prajna_core.data.etf_shadow_fixture import fixture_metadata
from prajna_core.data.etf_synthetic_phase_fixture import opening_packet, verified_opening_packet


def test_fixed_phase_opening_packet_has_no_closing_body_and_checks_receipts():
    calendar = fixture_metadata("shadow-replay-timely-v1")["calendar"]
    metadata = source._metadata(source.SYNTHETIC_OPENING_PURPOSE, "shadow-forward-drill-timely-v1", calendar)
    day = calendar[1]
    packet = opening_packet(metadata, day)
    facts = verified_opening_packet(metadata, day, packet, digest(packet))
    assert {fact.field for fact in facts} == {"etf_open", "opening_suspended", "share_event_coverage"}
    assert all(fact.session == day and fact.queryable_observed_by == f"{day}T09:30:00+08:00" for fact in facts)
    assert "etf_close" not in str(packet) and "closing_suspended" not in str(packet)
    altered = deepcopy(packet)
    altered["records"][next(iter(altered["records"]))]["query"]["fact_digest"] = "9" * 64
    with pytest.raises(ValueError, match="receipt/readback"):
        verified_opening_packet(metadata, day, altered, digest(altered))
    late = source._metadata(source.SYNTHETIC_OPENING_PURPOSE, "shadow-forward-phase-late-opening-v1", calendar)
    delayed = opening_packet(late, day)
    with pytest.raises(ValueError, match="missing or late"):
        verified_opening_packet(late, day, delayed, digest(delayed))


def test_fixed_historical_prefix_reference_and_arbitrary_checkpoint_reject():
    calendar = fixture_metadata("shadow-replay-timely-v1")["calendar"]
    metadata = source._metadata(source.SYNTHETIC_WARMUP_PURPOSE, "shadow-forward-drill-timely-v1", calendar[:2])
    refs = {d: digest(source._history_packet(metadata, d)) for d in metadata["covered_dates"]}
    assert set(refs) == set(calendar[:2]) and calendar[2] not in refs
    assert digest(refs) == source._expected_refs(metadata)
    with pytest.raises(ValueError, match="actual live"):
        source.require_live_synthetic_phase_source_checkpoint(object(), {}, lambda: None)
    with pytest.raises(ValueError, match="real or ordinary"):
        with source.open_synthetic_phase_source_lease(object(), {"data_kind": "real"}, {},
                purpose=source.SYNTHETIC_OPENING_PURPOSE, source_digest="9" * 64):
            pytest.fail("Real account cannot enter synthetic phase source")


def test_no_supported_caller_prior_or_proof_registration_api():
    assert "prior_dates" not in signature(source.prepare_synthetic_phase_source).parameters
    assert not hasattr(source, "prepare_phase_source_objects")
    assert not any(hasattr(source, name) for name in ("register", "register_proof", "issue", "record"))
    with pytest.raises(ValueError, match="actual live"):
        source.require_live_synthetic_phase_source_checkpoint(object(), {}, lambda: None,
                                                              opening_evidence={"facts": []})


def test_closing_only_reference_is_fixed_and_cannot_dispatch_to_history_or_opening():
    from prajna_core.data.etf_synthetic_closing_fixture import (
        CLOSING_FIXTURE_RECIPES,
        closing_packet,
    )

    calendar = fixture_metadata("shadow-replay-timely-v1")["calendar"]
    for recipe in CLOSING_FIXTURE_RECIPES:
        metadata = source._metadata(source.SYNTHETIC_CLOSING_PURPOSE, recipe, calendar)
        refs = {d: digest(closing_packet(metadata, d)) for d in calendar}
        assert digest(refs) == source._expected_refs(metadata)
        assert set(metadata["fields"]) == {"etf_close", "previous_close", "closing_suspended", "share_event_coverage"}
    with pytest.raises(ValueError, match="Unknown independent"):
        source._metadata("unknown", "shadow-forward-drill-timely-v1", calendar)
    with pytest.raises(ValueError, match="actual live"):
        source.require_live_synthetic_phase_source_checkpoint(object(), {}, lambda: None,
                                                              closing_evidence={"facts": []})


def test_rolling_window_exact_119_prior_history_and_one_committed_forward_day():
    from datetime import date, timedelta

    calendar = [(date(2024, 1, 1) + timedelta(days=i)).isoformat()
                for i in range(190) if (date(2024, 1, 1) + timedelta(days=i)).weekday() < 5]
    first = calendar[120]
    next_day, window = source.rolling_window(calendar, first, 120)
    assert next_day == calendar[121]
    assert window[:-1] == calendar[1:120]
    assert len(window[:-1]) == 119 and window[-1] == first
    assert calendar[0] not in window and next_day not in window
    with pytest.raises(ValueError, match="Invalid rolling"):
        source.rolling_window(calendar, "2024-01-06", 120)
    with pytest.raises(ValueError, match="No next"):
        source.rolling_window(calendar, calendar[-1], 120)


@pytest.mark.parametrize("recipe, kind", [("shadow-forward-phase-late-opening-v1", "late"),
                                          ("shadow-forward-phase-missing-opening-v1", "missing")])
def test_opening_packet_cutoff_missing_or_late_not_a_technical_read_error(recipe, kind):
    from prajna_core.data.etf_synthetic_phase_fixture import checked_opening_packet

    calendar = fixture_metadata("shadow-replay-timely-v1")["calendar"]
    metadata = source._metadata(source.SYNTHETIC_OPENING_PURPOSE, recipe, calendar)
    day = calendar[1]
    packet = opening_packet(metadata, day)
    facts, missing, late = checked_opening_packet(metadata, day, packet, digest(packet))
    assert (missing if kind == "missing" else late)
    assert all(fact.session == day for fact in facts)
    with pytest.raises(ValueError, match="Wrong immutable") as error:
        checked_opening_packet(metadata, day, packet, "9" * 64)
    assert not isinstance(error.value, source.SyntheticPhaseInputUnavailable)
    with pytest.raises(ValueError, match="actual live"):
        source.require_live_synthetic_phase_source_checkpoint(object(), {}, lambda: None,
                                                              miss_evidence={"terminal": True})


def test_fixed_opening_price_status_conflict_is_narrow_semantic_error():
    from prajna_core.data.etf_forward_day_availability import ConfirmedETFPhaseFactConflict
    from prajna_core.data.etf_synthetic_phase_fixture import checked_opening_packet

    calendar = fixture_metadata("shadow-replay-timely-v1")["calendar"]
    metadata = source._metadata(source.SYNTHETIC_OPENING_PURPOSE, "shadow-forward-phase-conflicting-opening-v1", calendar)
    refs = {d: digest(opening_packet(metadata, d)) for d in calendar}
    assert digest(refs) == source._expected_refs(metadata)
    day, symbol = calendar[1], metadata["symbols"][0]
    packet = opening_packet(metadata, day)
    with pytest.raises(ConfirmedETFPhaseFactConflict, match="price and trading suspension") as conflict:
        checked_opening_packet(metadata, day, packet, refs[day])
    assert conflict.value.fields == (f"{day}/{symbol}/etf_open", f"{day}/{symbol}/opening_suspended")
    with pytest.raises(ValueError, match="Wrong immutable") as integrity:
        checked_opening_packet(metadata, day, packet, "9" * 64)
    assert not isinstance(integrity.value, ConfirmedETFPhaseFactConflict)


def test_verified_split_full_day_halt_conflict_keeps_old_value_error_contract():
    from prajna_core.data.etf_forward_day_availability import ConfirmedETFPhaseFactConflict
    from prajna_core.data.etf_synthetic_phase_fixture import checked_opening_packet

    calendar = fixture_metadata("shadow-replay-timely-v1")["calendar"]
    metadata = source._metadata(source.SYNTHETIC_OPENING_PURPOSE, "shadow-forward-drill-timely-v1", calendar)
    day, symbol = calendar[2], metadata["symbols"][0]
    packet = opening_packet(metadata, day)
    # Pure invented contradiction, not a real notice or provider. The
    # synthetic string only satisfies the existing domain parser's format.
    key = f"{day}/{symbol}/share_event_coverage"
    wrapped = packet["records"][key]
    wrapped["fact"]["value"] = [{"symbol": symbol, "record_date": calendar[1], "effective_date": day,
        "known_on": calendar[0], "ratio": "2", "rounding": "floor", "full_day_halt": True,
        "source": "https://www.sse.com.cn/disclosure/INVENTED-SYNTHETIC-TEST-NOT-A-NOTICE"}]
    wrapped["receipt"]["fact_digest"] = digest(wrapped["fact"])
    wrapped["query"]["fact_digest"] = digest(wrapped["fact"])
    wrapped["query"]["receipt_digest"] = digest(wrapped["receipt"])
    with pytest.raises(ValueError, match="share split and market halt") as conflict:
        checked_opening_packet(metadata, day, packet, digest(packet))
    assert isinstance(conflict.value, ConfirmedETFPhaseFactConflict)
    assert conflict.value.fields == tuple(sorted((key, f"{day}/{symbol}/etf_open", f"{day}/{symbol}/opening_suspended")))
