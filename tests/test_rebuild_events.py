import json

import pytest

from prajna.engine import initial, step


def test_partial_buy_suspended_sale_and_dividend_follow_actual_shares():
    state = step(initial("2000"), "2026-01-05", "close", {"A": 10}, "A")
    bought = step(state, "2026-01-06", "open", {"A": 10}, fill_limits={"A": 40})
    assert bought["positions"] == {"A": 40} and bought["remaining"] == {"A": 60}
    assert bought["cash"] == "1599.60" and bought["fills"][0]["fee"] == "0.40"
    registered = step(bought, "2026-01-06", "close", {"A": 10}, retry=True,
                      dividends={"A": ("2026-01-07", "2026-01-09", "0.20")})
    assert registered["locked"][0]["amount"] == "8.00"
    full = step(json.loads(json.dumps(registered)), "2026-01-07", "open", {"A": 10})
    assert full["fills"][0]["quantity"] == 60 and full["cash"] == "999.00"
    assert full["positions"] == {"A": 100} and "remaining" not in full
    assert full["receivables"][0]["amount"] == "8.00"
    sell = step(full, "2026-01-07", "close", {"A": 11})
    halted = step(sell, "2026-01-08", "open", {}, suspended={"A": 11})
    assert halted["nav"] == sell["nav"] == "2107.00"
    assert not halted["fills"] and halted["remaining"] == {"A": -100}
    close = step(halted, "2026-01-08", "close", {}, suspended={"A": 11}, retry=True)
    partial = step(close, "2026-01-09", "open", {"A": 11}, fill_limits={"A": 25})
    assert partial["paid"] == "8.00" and partial["cash"] == "1281.72"
    assert partial["remaining"] == {"A": -75}
    close = step(partial, "2026-01-09", "close", {"A": 11}, retry=True)
    sold = step(close, "2026-01-12", "open", {"A": 11})
    assert not sold["positions"] and sold["fills"][0]["quantity"] == -75
    assert sold["cash"] == sold["nav"] == "2105.89" and sold["paid"] == "0.00"


def test_suspended_buy_retries_without_a_new_decision_or_can_be_cancelled():
    signal = step(initial(), "2026-01-05", "close", {}, "A")
    blocked = step(signal, "2026-01-06", "open", {}, suspended={"A": 10})
    assert blocked["remaining"] == {"A": 100} and blocked["cash"] == "10000.00"
    for options in ({"retry": True}, {"target": None}):
        close = step(blocked, "2026-01-06", "close", {}, **options)
        resumed = step(close, "2026-01-07", "open", {"A": 9})
        assert resumed["positions"] == ({"A": 100} if "retry" in options else {})


@pytest.mark.parametrize("opts", [
    {"suspended": {"A": 10}}, {"fill_limits": {"A": -1}}, {"fill_limits": {"A": True}},
    {"fill_limits": {"A": 1.5}}, {"retry": True},
])
def test_reject_ambiguous_or_invalid_execution(opts):
    with pytest.raises(ValueError):
        step(initial(), "2026-01-05", "open", {"A": 10}, **opts)


def test_late_close_is_not_an_order_to_liquidate_or_duplicate_a_fill():
    signal = step(initial(), "2026-01-05", "close", {}, "A")
    bought = step(signal, "2026-01-06", "open", {"A": 10})
    late = step(bought, "2026-01-06", "close", {"A": 10}, decide=False,
                dividends={"A": ("2026-01-07", "2026-01-07", "0.2")})
    held = step(json.loads(json.dumps(late)), "2026-01-07", "open", {"A": 10})
    assert not held["fills"] and held["positions"] == {"A": 100}
    assert held["cash"] == "9019.00" and held["paid"] == "20.00"
    with pytest.raises(ValueError):
        step(bought, "2026-01-06", "close", {"A": 10}, "A", decide=False)
    with pytest.raises(ValueError):
        step(signal, "2026-01-06", "open", {"A": 10}, decide=False)


def test_late_close_preserves_only_unfilled_quantity():
    signal = step(initial(), "2026-01-05", "close", {}, "A")
    partial = step(signal, "2026-01-06", "open", {"A": 10}, fill_limits={"A": 80})
    late = step(partial, "2026-01-06", "close", {"A": 10}, decide=False)
    assert late["remaining"] == {"A": 20} and late["pending"] == "A"
    complete = step(late, "2026-01-07", "open", {"A": 10})
    assert complete["fills"][0]["quantity"] == 20 and complete["cash"] == "8999.00"
    late = step(complete, "2026-01-07", "close", {"A": 10}, decide=False)
    assert not step(late, "2026-01-08", "open", {"A": 10})["fills"]
