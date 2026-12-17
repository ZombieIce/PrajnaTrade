"""Reviewed exchange dividend terms against invented positions and prices, never market data."""
from pathlib import Path
import subprocess
import sys

import pytest

SYMBOL = "511260"
DAYS = ["2025-09-19", "2025-09-22", "2025-09-23", "2025-09-24", "2025-09-25", "2025-09-26"]


def test_installed_etf_operator_can_request_a_reviewed_basis():
    entry = Path(sys.executable).with_name("prajna-discovery")
    output = subprocess.run([entry, "etf", "preview", "--help"], capture_output=True, text=True, check=True)
    assert "--dividends" in output.stdout


def test_evidence_and_nonspendable_entitlement():
    from prajna_core.data.etf_income import DividendLedger, reviewed_income

    evidence = reviewed_income([SYMBOL, "UNKNOWN"], DAYS)
    assert not evidence["complete"]
    assert len(evidence["notices"]) == 1
    ledger = DividendLedger(evidence, DAYS[0])
    for day in DAYS[:2]:
        ledger.close(day, {SYMBOL: 1000})
    for day in DAYS[2:]:
        assert ledger.opening_value(day) == pytest.approx(1360)
        # No ex-day position, but the record-date holder remains the owner.
        payment, state = ledger.close(day, {SYMBOL: 0})
        assert state["receivable"] == (0 if day == DAYS[-1] else 1360)
        assert payment == (1360 if day == DAYS[-1] else 0)
        assert state["entitled"] == 1360
    fresh = DividendLedger(evidence, DAYS[0])
    for day in DAYS:
        _, state = fresh.close(day, {SYMBOL: 1000 if day >= DAYS[2] else 0})
    assert state["entitled"] == 0
