"""Synthetic contract probes of the installed ETF cash ledger; no market prices."""

import pytest

from prajna_core.data.etf_income import DividendLedger

SYMBOL = "599999"
FIRST = "2024-12-27"
RECORD = "2024-12-30"
EX = "2024-12-31"
CORRECTION_DAY = "2025-01-02"
ORIGINAL_PAY = "2025-01-03"
REVISED_PAY = "2025-01-06"
AFTER = "2025-01-07"
REFERENCE = "https://issuer.example.invalid/original"
IMPLEMENTATION = {
    "symbol": SYMBOL, "event_id": "synthetic-on-exchange-1", "stage": "implementation",
    "source": REFERENCE, "source_role": "issuer_announcement", "implementation_reference": REFERENCE,
    "date": FIRST, "available_at": FIRST + "T23:59:59.999999+08:00",
    "availability_evidence": "invented_publication_day", "security_class": "ETF", "currency": "CNY",
    "amount": "0.20", "amount_unit": "per_share",
    "record_date": RECORD, "ex_date": EX, "pay_date": ORIGINAL_PAY,
}
REVISION = {
    **IMPLEMENTATION, "stage": "correction", "source": "https://issuer.example.invalid/correction",
    "date": CORRECTION_DAY, "available_at": CORRECTION_DAY + "T23:59:59.999999+08:00",
    "amount": "0.25", "pay_date": REVISED_PAY,
}


def _accrued(*notices):
    ledger = DividendLedger({"notices": list(notices)}, FIRST)
    assert ledger.close(FIRST, {})[0] == 0
    payment, entry = ledger.close(RECORD, {SYMBOL: 1000})
    assert payment == entry["receivable"] == 0
    (captured,) = entry["events"]["record_entitlements"]
    assert captured["quantity"] == 1000
    payment, entry = ledger.close(EX, {})
    assert payment == 0 and entry["receivable"] == 200 and entry["paid"] == 0
    return ledger


@pytest.mark.parametrize("duplicate", [False, True])
def test_linked_issuer_correction_updates_receivable_after_publication_and_pays_once(duplicate):
    notices = [IMPLEMENTATION, REVISION]
    if duplicate:
        notices += [
            {**IMPLEMENTATION, "source": "https://issuer.example.invalid/original-copy"},
            {**REVISION, "source": "https://issuer.example.invalid/correction-copy"},
        ]
    ledger = _accrued(*notices)

    # Date-only publication is not a fact at that day's decision cutoff.
    assert ledger.opening_claims(CORRECTION_DAY) == {SYMBOL: 200}
    payment, entry = ledger.close(CORRECTION_DAY, {})
    assert payment == 0 and entry["receivable"] == 200
    assert ledger.opening_claims(ORIGINAL_PAY) == {SYMBOL: 250}
    payment, entry = ledger.close(ORIGINAL_PAY, {})
    assert payment == 0 and entry["receivable"] == 250 and entry["paid"] == 0

    # The revised amount is still nonspendable at the payment day's opening.
    assert ledger.opening_claims(REVISED_PAY) == {SYMBOL: 250}
    assert ledger.paid_through_close == 0
    payment, entry = ledger.close(REVISED_PAY, {})
    assert payment == 250 and entry["receivable"] == 0 and entry["paid"] == 250
    (cash_event,) = entry["events"]["payments"]
    assert cash_event["received_on"] == REVISED_PAY and cash_event["quantity"] == 1000
    payment, entry = ledger.close(AFTER, {})
    assert payment == 0 and entry["paid"] == 250
    assert "payments" not in entry["events"]


def test_unlinked_correction_does_not_override_issuer_terms():
    ledger = _accrued(IMPLEMENTATION, {
        **REVISION, "implementation_reference": "https://issuer.example.invalid/other-event",
    })
    assert ledger.close(CORRECTION_DAY, {})[0] == 0
    payment, entry = ledger.close(ORIGINAL_PAY, {})
    assert payment == entry["paid"] == 200
    assert ledger.close(REVISED_PAY, {})[0] == 0


def test_conflicting_linked_corrections_leave_prior_claim_nonspendable():
    conflict = {**REVISION, "source": "https://issuer.example.invalid/disputed", "amount": "0.30"}
    ledger = _accrued(IMPLEMENTATION, REVISION, conflict)
    assert ledger.close(CORRECTION_DAY, {})[0] == 0
    for day in (ORIGINAL_PAY, REVISED_PAY):
        payment, entry = ledger.close(day, {})
        assert payment == entry["paid"] == 0 and entry["receivable"] == 200
        (gap,) = entry["events"]["evidence_gaps"]
        assert gap["reason"] == "conflicting_dividend_terms"
        assert "cash_per_share" in gap["conflict_fields"]


def test_window_started_after_record_does_not_invent_preexisting_entitlement():
    ledger = DividendLedger({"notices": [IMPLEMENTATION, REVISION]}, CORRECTION_DAY)
    for day in (CORRECTION_DAY, ORIGINAL_PAY, REVISED_PAY, AFTER):
        received, entry = ledger.close(day, {SYMBOL: 1000})
        assert received == entry["paid"] == entry["receivable"] == 0


def test_late_linked_correction_moves_cash_delta_once_not_a_second_payment():
    late = {
        **REVISION, "date": REVISED_PAY, "available_at": REVISED_PAY + "T23:59:59.999999+08:00",
        "pay_date": ORIGINAL_PAY,
    }
    ledger = _accrued(IMPLEMENTATION, late, dict(late))
    assert ledger.close(CORRECTION_DAY, {})[0] == 0
    initial, entry = ledger.close(ORIGINAL_PAY, {})
    assert initial == entry["paid"] == 200
    assert ledger.close(REVISED_PAY, {})[0] == 0
    adjustment, entry = ledger.close(AFTER, {})
    assert adjustment == 50 and entry["paid"] == 250 and entry["receivable"] == 0
    assert "payments" not in entry["events"]  # An adjustment is not a second distribution settlement.
    assert ledger.close("2025-01-08", {})[0] == 0


def test_income_panel_rejects_parent_window_evidence_for_fresh_subwindow():
    from test_v2_etf_portfolio import projection
    from test_v2_etf_sina_income import DAYS, SYMBOL, factors, page, specimen

    from prajna_core.data.etf_income_research import compile_asset, select_basket
    from prajna_core.data.etf_valuation import portfolio_panel

    asset = compile_asset(SYMBOL, DAYS[0], DAYS[-1], "2025-04-02", specimen(), {"history": page(), "hfq": factors()})
    parent = select_basket({SYMBOL: asset}, [SYMBOL], DAYS, "synthetic", "parent")
    assert parent["complete"]
    data = projection((SYMBOL,), DAYS[1:], warmup=1)
    data["dividend_evidence"] = parent
    with pytest.raises(ValueError, match="income binding"):
        portfolio_panel(data, symbols=(SYMBOL,), prehistory=data["warmup"], research_income=parent)
