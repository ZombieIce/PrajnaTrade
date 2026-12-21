"""PIT and coverage checks for non-runtime synthetic ETF issuer fixtures."""

from copy import deepcopy

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data.etf_income import DividendLedger
from prajna_core.data.etf_income_fixture import SCHEMA, fixture_coverage, verify_fixture

ETF = "599999"
OTHER = "599998"
DAYS = ["2024-12-27", "2024-12-30", "2024-12-31", "2025-01-02", "2025-01-03", "2025-01-06"]
ORIGINAL = {
    "id": "one", "event": "cash", "stage": "implementation", "corrects": None,
    "published_on": "2024-12-27", "record_date": "2024-12-30", "ex_date": "2024-12-31",
    "pay_date": "2025-01-03", "amount": "0.20",
}
LATER_PAY = {
    **ORIGINAL, "id": "two", "stage": "correction", "corrects": "one",
    "published_on": "2025-01-02", "pay_date": "2025-01-06",
}


def specimen(symbol=ETF, notices=(ORIGINAL, LATER_PAY), *, complete=True):
    rows = [dict(row) for row in notices]
    inventory = {
        "exhausted": complete, "pages": 1, "corrections_reconciled": complete,
        "notice_ids": sorted({row["id"] for row in rows}),
    }
    return {"schema": SCHEMA, "data_kind": "synthetic", "symbol": symbol, "start": DAYS[0], "end": DAYS[-1],
            "collected_on": "2025-01-07", "notices": rows,
            "inventories": {"exchange": deepcopy(inventory), "manager": deepcopy(inventory)}}


def pinned(packet):
    return packet, digest(packet)


def test_reconciled_payment_revision_is_not_known_on_its_day_and_duplicate_docs_pay_once():
    packet = specimen(notices=(ORIGINAL, ORIGINAL, {**ORIGINAL, "id": "republished"}, LATER_PAY, LATER_PAY))
    reviewed = verify_fixture(*pinned(packet))
    assert reviewed["scope"] == "synthetic_etf_income_only"
    assert reviewed["complete"] and len(reviewed["notices"]) == 2
    ledger = DividendLedger(reviewed, DAYS[0])
    ledger.close(DAYS[0], {})
    ledger.close(ORIGINAL["record_date"], {ETF: 1000})
    assert ledger.close(ORIGINAL["ex_date"], {})[1]["receivable"] == 200
    assert ledger.close(LATER_PAY["published_on"], {})[0] == 0
    assert ledger.booked[0]["pay_date"] == ORIGINAL["pay_date"]
    assert ledger.close(ORIGINAL["pay_date"], {})[0] == 0
    assert ledger.booked[0]["pay_date"] == LATER_PAY["pay_date"]
    assert ledger.close(LATER_PAY["pay_date"], {})[0] == 200
    assert ledger.close("2025-01-07", {})[0] == 0


def test_covered_zero_requires_two_explicit_complete_enumerations():
    empty = specimen(OTHER, ())
    incomplete = specimen(OTHER, (), complete=False)
    incomplete["inventories"]["manager"]["pages"] = 0
    assert verify_fixture(*pinned(empty))["state"] == "fixture_zero"
    assert verify_fixture(*pinned(incomplete))["state"] == "incomplete"
    valid = {ETF: pinned(specimen()), OTHER: pinned(empty)}
    result = fixture_coverage([ETF, OTHER], DAYS, valid)
    assert result["complete"] and result["by_symbol"][ETF]["status"] == "fixture_events"
    for outside in (
        DAYS + ["2025-01-07"], [day for day in DAYS if day != ORIGINAL["ex_date"]]
    ):
        assert not fixture_coverage([ETF, OTHER], outside, valid)["complete"]
    assert not fixture_coverage([ETF, OTHER], DAYS, {ETF: pinned(specimen())})["complete"]
    assert not fixture_coverage([ETF, OTHER], DAYS, {**valid, OTHER: pinned(incomplete)})["complete"]


def test_valid_exact_fixture_not_substituted_by_real_or_same_calendar_wrong_symbol():
    packet = specimen()
    with pytest.raises(ValueError, match="version"):
        verify_fixture(packet, "f" * 64)
    with pytest.raises(ValueError, match="synthetic"):
        verify_fixture(*pinned({**packet, "data_kind": "real"}))
    with pytest.raises(ValueError, match="selected symbol"):
        fixture_coverage([OTHER], DAYS, {OTHER: pinned(packet)})


@pytest.mark.parametrize(("documents", "error"), [
    ((ORIGINAL, {**LATER_PAY, "corrects": "unknown"}), "no matching implementation"),
    (({**ORIGINAL, "amount": "nan"},), "Invalid exact decimal"),
])
def test_malformed_terms_are_rejected(documents, error):
    with pytest.raises(ValueError, match=error):
        verify_fixture(*pinned(specimen(notices=documents)))


@pytest.mark.parametrize(("documents", "reason"), [
    ((ORIGINAL, {**ORIGINAL, "amount": "0.21"}), "conflicting_document_copies"),
    ((ORIGINAL, LATER_PAY, {**LATER_PAY, "id": "conflicting", "pay_date": "2025-01-07"}),
     "conflicting_corrections"),
    ((ORIGINAL, {**LATER_PAY, "amount": "0.21"}), "late_amount_revision_pending"),
    ((ORIGINAL, {**LATER_PAY, "published_on": ORIGINAL["pay_date"]}), "payment_date_revision_pending"),
    ((ORIGINAL, {**ORIGINAL, "id": "extra", "event": "other"}), "ambiguous_ex_session"),
    ((ORIGINAL, {**LATER_PAY, "stage": "withdrawal"}), "withdrawal_requires_reconciliation"),
])
def test_pending_events_retain_evidence_but_cannot_supply_a_verified_cash_result(documents, reason):
    packet = specimen(notices=documents)
    versioned = pinned(packet)
    checked = verify_fixture(*versioned)
    assert checked["inventory_complete"] and not checked["complete"]
    assert {r["reason"] for r in checked["pending_events"]} == {reason}
    affected = fixture_coverage([ETF], DAYS, {ETF: versioned})
    result = affected["by_symbol"][ETF]
    assert not affected["complete"] and result["reasons"] == ["fixture_event_pending"]
    assert result["notices"] == [] and result["version"] == versioned[1]
    assert {i for row in result["pending_events"] for i in row["notice_ids"]} == {
        row["id"] for row in documents
    }


def test_withdrawal_and_late_amount_do_not_backfill_before_they_could_be_known():
    first_window = DAYS[:4]  # Close on the correction's publication day.
    for later in ({**LATER_PAY, "amount": "0.21"}, {**LATER_PAY, "stage": "withdrawal"}):
        artifacts = {ETF: pinned(specimen(notices=(ORIGINAL, later)))}
        before = fixture_coverage([ETF], first_window, artifacts)
        assert before["complete"]
        (visible,) = before["by_symbol"][ETF]["notices"]
        assert visible["amount"] == "0.20" and visible["pay_date"] == ORIGINAL["pay_date"]
        after = fixture_coverage([ETF], DAYS, artifacts)
        assert not after["complete"] and after["by_symbol"][ETF]["notices"] == []


@pytest.mark.parametrize(("competing_id", "reason"), [
    ("two", "ambiguous_implementation"), ("one", "conflicting_document_copies"),
])
def test_future_implementation_conflict_keeps_original_entitlement_as_of_ex(competing_id, reason):
    competing = {
        **ORIGINAL, "id": competing_id, "published_on": "2025-01-02", "record_date": "2025-01-03",
        "ex_date": "2025-01-06", "pay_date": "2025-01-06", "amount": "0.40",
    }
    third = {
        **LATER_PAY, "id": "future-three", "published_on": "2025-01-06", "pay_date": "2025-01-07",
    }
    history = {ETF: pinned(specimen(notices=(ORIGINAL,)))}
    future = {ETF: pinned(specimen(notices=(third, competing, ORIGINAL)))}
    for end in (3, 4):  # On ex and on the competitor's publication day.
        baseline = fixture_coverage([ETF], DAYS[:end], history)["by_symbol"][ETF]
        cutoff = fixture_coverage([ETF], DAYS[:end], future)["by_symbol"][ETF]
        assert {**cutoff, "version": baseline["version"]} == baseline
        ledger = DividendLedger(cutoff, DAYS[0])
        ledger.close(DAYS[0], {})
        ledger.close(ORIGINAL["record_date"], {ETF: 1000})
        assert ledger.close(ORIGINAL["ex_date"], {})[1]["receivable"] == 200
    after = fixture_coverage([ETF], DAYS[:5], future)["by_symbol"][ETF]
    assert after["status"] == "incomplete" and after["notices"] == []
    assert after["pending_events"] == [{
        "event_id": "cash", "reason": reason, "known_after": "2025-01-02",
        "from": "2025-01-03", "through": DAYS[-1], "notice_ids": sorted({"one", competing_id}),
    }]


def test_competing_same_ex_event_marks_both_pending_only_after_its_own_publication():
    first = {**ORIGINAL, "published_on": "2024-12-26", "record_date": DAYS[0], "ex_date": DAYS[3]}
    competitor = {
        **first, "id": "two", "event": "other", "published_on": DAYS[1], "record_date": DAYS[2],
    }
    baseline = {ETF: pinned(specimen(notices=(first,)))}
    future = {ETF: pinned(specimen(notices=(competitor, first)))}
    expected = fixture_coverage([ETF], DAYS[:2], baseline)["by_symbol"][ETF]
    before = fixture_coverage([ETF], DAYS[:2], future)["by_symbol"][ETF]
    assert {**before, "version": expected["version"]} == expected
    visible = fixture_coverage([ETF], DAYS, future)["by_symbol"][ETF]
    assert visible["status"] == "incomplete" and visible["notices"] == []
    assert {(row["event_id"], row["known_after"]) for row in visible["pending_events"]} == {
        ("cash", DAYS[1]), ("other", DAYS[1]),
    }


def test_amount_can_change_if_published_before_ex_and_never_becomes_intraday_proof():
    early = {**LATER_PAY, "published_on": ORIGINAL["record_date"], "amount": "0.25"}
    valid = verify_fixture(*pinned(specimen(notices=(ORIGINAL, early))))
    original, correction = valid["notices"]
    assert original["amount"] == "0.20" and correction["amount"] == "0.25"
    assert correction["available_at"] == ORIGINAL["record_date"] + "T23:59:59.999999+08:00"
    ledger = DividendLedger(valid, DAYS[0])
    ledger.close(DAYS[0], {})
    ledger.close(ORIGINAL["record_date"], {ETF: 1000})
    movement, account = ledger.close(ORIGINAL["ex_date"], {})
    assert movement == account["paid"] == 0 and account["receivable"] == 250


def test_orphan_document_cannot_make_inventory_complete_or_partial_authority():
    packet = specimen()
    packet["inventories"]["exchange"]["notice_ids"] = ["one"]
    packet["inventories"]["manager"]["notice_ids"] = ["one"]
    with pytest.raises(ValueError, match="outside reconciled inventories"):
        verify_fixture(*pinned(packet))
