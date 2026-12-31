import json

import pytest

from prajna.engine import initial, step


def test_signal_buy_sell_after_restart():
    start = initial()
    signal = step(start, "2026-01-05", "close", {"A": 11}, "A")
    assert not signal["fills"] and signal["pending"] == "A"
    buy = step(signal, "2026-01-06", "open", {"A": 10})
    assert buy["fills"] == [{"symbol": "A", "quantity": 100, "price": "10", "fee": "1.00"}]
    assert (buy["cash"], buy["positions"], buy["nav"]) == ("8999.00", {"A": 100}, "9999.00")
    sell = step(json.loads(json.dumps(buy)), "2026-01-06", "close", {"A": 10})
    assert not sell["fills"] and sell["positions"] == {"A": 100}
    end = step(sell, "2026-01-07", "open", {"A": 9.90})
    assert end["fills"] == [{"symbol": "A", "quantity": -100, "price": "9.9", "fee": "0.99"}]
    assert not end["positions"] and end["cash"] == end["nav"] == "9988.01"
    assert start == initial() and buy["positions"] == {"A": 100}


def test_record_ex_and_payment_are_separate():
    state = step(initial("2000"), "2026-01-05", "close", {"A": 10}, "A")
    state = step(state, "2026-01-06", "open", {"A": 10}, fee_rate=0)
    state = step(state, "2026-01-06", "close", {"A": 10},
                 dividends={"A": ("2026-01-07", "2026-01-08", "0.2")})
    assert state["nav"] == "2000.00" and not state["receivables"]
    sold = step(json.loads(json.dumps(state)), "2026-01-07", "open", {"A": 10}, fee_rate=0)
    assert not sold["positions"] and sold["cash"] == "2000.00"
    assert sold["receivables"][0]["amount"] == "20.00" and sold["nav"] == "2020.00"
    state = step(sold, "2026-01-07", "close", {})
    paid = step(state, "2026-01-08", "open", {})
    assert not paid["receivables"] and paid["paid"] == "20.00"
    assert paid["cash"] == paid["nav"] == "2020.00"
    assert step(paid, "2026-01-08", "close", {})["paid"] == "0.00"


def test_failures_leave_order_unchanged():
    state = step(initial("1000"), "2026-01-05", "close", {"A": 10}, "A")
    for prices in ({}, {"A": 10}, {"A": float("nan")}, {"A": 0}):
        with pytest.raises(ValueError):
            step(state, "2026-01-06", "open", prices)
    with pytest.raises(ValueError):
        step(state, "2026-01-05", "open", {"A": 9})
    assert state["pending"] == "A" and state["cash"] == "1000.00"
