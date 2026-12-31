import json
from decimal import Decimal

import pytest

from prajna.engine import books, initial, step

DAYS = [f"2026-01-{i:02d}" for i in range(5, 10)]
EX, PAY = DAYS[2:4]


def test_late_revision_adjusts_registered_shares_before_and_after_payment():
    opening = initial("2000", fee_rate=0)
    prior = {}
    for i, day in enumerate(DAYS):
        for phase in ("open", "close"):
            terms = {}
            if phase == "close":
                if i == 1:
                    terms["dividends"] = {"A": (EX, PAY, ".2", "close", "r")}
                if i in (2, 4):
                    terms["corrections"] = [("A", EX, PAY, ".3" if i == 2 else ".1", "close", "r")]
            prior = books(json.loads(json.dumps(prior)), opening, day, phase, {"A": 10}, {},
                          "A" if i == 0 and phase == "close" else None,
                          portfolio=False, stock=True, eligible=True, ready=True,
                          seq=i * 2 + (phase == "close"), total=10, previous_day=None, symbols=["A"], **terms)
            if phase == "close":
                state = prior["state"]
                assert Decimal(state["nav"]) == [2000, 2000, 2030, 2030, 2010][i]
                assert Decimal(prior["benchmark"]["nav"]) == [2000, 2000, 2060, 2060, 2020][i]
                if i >= 2:
                    assert not state["positions"]
                    assert Decimal(state["cash"]) == [2000, 2030, 2010][i - 2]


def test_unverified_revision_rejected():
    with pytest.raises(ValueError):
        step(initial(), PAY, "close", {}, corrections=[("A", EX, PAY, "1", "close", "r")])


def test_two_revisions_on_same_security_do_not_double_pay_or_change_ex_date():
    state = step(initial(fee_rate=0), DAYS[0], "close", {"A": 10}, "A")
    for i in (1, 2):
        state = step(state, DAYS[i], "open", {"A": 10})
        state = step(state, DAYS[i], "close", {"A": 10}, "A",
                     dividends={"A": (PAY, PAY, ".2", "open", str(i))})
    state = step(state, PAY, "open", {"A": 10})
    assert state["paid"] == "40.00"
    a, b = [("A", PAY, PAY, rate, "close", key) for rate, key in [(".3", "1"), (".05", "2")]]
    for invalid in [[a, a], [("A", EX, PAY, ".1", "close", "2")]]:
        with pytest.raises(ValueError):
            step(state, PAY, "close", {"A": 10}, corrections=invalid)
    corrected = step(state, PAY, "close", {"A": 10}, "A", corrections=[a, b])
    assert corrected["paid"] == "-5.00"
    assert corrected["cash"] == "9035.00"
    assert step(corrected, DAYS[4], "open", {"A": 10})["paid"] == "0.00"
