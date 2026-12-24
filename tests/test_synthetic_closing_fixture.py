"""Only closing fixture evidence; no source grant, account or order writes."""

from copy import deepcopy

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data.etf_forward_day_availability import phase_fields
from prajna_core.data.etf_shadow_fixture import fixture_metadata
from prajna_core.data.etf_synthetic_closing_fixture import closing_packet, verified_closing_packet


def _metadata(recipe):
    return {**fixture_metadata("shadow-replay-timely-v1"), "recipe": recipe, "scope": "invented-closing-test-only",
            "fields": list(phase_fields("closing"))}


def test_independent_closing_facts_have_no_opening_body_and_verify_exact_readback():
    metadata = _metadata("shadow-forward-drill-timely-v1")
    day = metadata["calendar"][1]
    packet = closing_packet(metadata, day)
    facts, missing, late, full_halts = verified_closing_packet(metadata, day, packet, digest(packet))
    assert not missing and not late and not full_halts
    assert {fact.field for fact in facts} == set(phase_fields("closing"))
    assert all(fact.session == day for fact in facts)
    assert all(fact.queryable_observed_by <= day + "T15:31:00+08:00" for fact in facts)
    assert "opening_suspended" not in str(packet) and "etf_open" not in str(packet)
    edited = deepcopy(packet)
    edited["records"][next(iter(edited["records"]))]["query"]["receipt_digest"] = "9" * 64
    with pytest.raises(ValueError, match="receipt/readback"):
        verified_closing_packet(metadata, day, edited, digest(edited))


@pytest.mark.parametrize("recipe,kind", [("shadow-forward-phase-late-closing-v1", "late"),
                                         ("shadow-forward-phase-missing-closing-v1", "missing")])
def test_closing_cutoff_or_missing_proof_remains_explicit(recipe, kind):
    metadata = _metadata(recipe)
    day, symbol = metadata["calendar"][1], metadata["symbols"][0]
    packet = closing_packet(metadata, day)
    _, missing, late, full_halts = verified_closing_packet(metadata, day, packet, digest(packet))
    assert (missing if kind == "missing" else late) == (f"{day}/{symbol}/etf_close",)
    assert not full_halts


def test_closing_halt_is_not_full_day_halt_proof():
    metadata = _metadata("shadow-forward-phase-closing-halt-v1")
    day, symbol = metadata["calendar"][1], metadata["symbols"][0]
    packet = closing_packet(metadata, day)
    facts, missing, late, full_halts = verified_closing_packet(metadata, day, packet, digest(packet))
    assert not missing and not late and not full_halts
    assert any(f.symbol == symbol and f.field == "closing_suspended" and f.value is True for f in facts)
    assert any(f.symbol == symbol and f.field == "etf_close" and f.value is None for f in facts)
    packet["fixture_full_day_halts"] = [symbol]
    with pytest.raises(ValueError, match="full-day halt"):
        verified_closing_packet(metadata, day, packet, digest(packet))
    metadata = _metadata("shadow-forward-drill-halt-v1")
    day = "2025-04-02"
    packet = closing_packet(metadata, day)
    _, missing, late, full_halts = verified_closing_packet(metadata, day, packet, digest(packet))
    assert not missing and not late and full_halts == (symbol,)
