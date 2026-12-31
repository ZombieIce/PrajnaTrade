import json

import pytest

from prajna.engine import initial, step


def test_account_costs_and_size_survive_restart():
    account = initial(units=250, fee_rate="0.002", min_commission="5", sell_tax_rate="0.0005")
    signal = step(account, "2026-01-05", "close", {}, "A")
    buy = step(json.loads(json.dumps(signal)), "2026-01-06", "open", {"A": 8})
    assert buy["positions"] == {"A": 250} and buy["cash"] == "7995.00"
    assert buy["fills"] == [dict(symbol="A", quantity=250, price="8", commission="5.00",
                                 tax="0.00", fee="5.00")]
    sell = step(buy, "2026-01-06", "close", {"A": 12.04})
    sold = step(json.loads(json.dumps(sell)), "2026-01-07", "open", {"A": 12.04})
    assert sold["rules"] == account["rules"]
    assert sold["fills"] == [dict(symbol="A", quantity=-250, price="12.04", commission="6.02",
                                  tax="1.51", fee="7.53")]
    assert not sold["positions"] and sold["cash"] == sold["nav"] == "10997.47"


def test_one_phase_override_preserves_account_rate_and_remaining_order():
    state = initial(units=60, fee_rate="0.002")
    signal = step(state, "2026-01-05", "close", {}, "A")
    buy = step(signal, "2026-01-06", "open", {"A": 10}, fill_limits={"A": 20}, fee_rate=0)
    assert buy["cash"] == "9800.00" and buy["remaining"] == {"A": 40}
    retry = step(buy, "2026-01-06", "close", {"A": 10}, retry=True)
    full = step(retry, "2026-01-07", "open", {"A": 10})
    assert full["rules"] == state["rules"] and full["fills"][0]["fee"] == "0.80"
    assert full["positions"] == {"A": 60} and full["cash"] == "9399.20"


@pytest.mark.parametrize("bad", [
    {"units": True}, {"units": 0}, {"units": 1.5}, {"fee_rate": "NaN"},
    {"min_commission": -1}, {"sell_tax_rate": "Infinity"},
])
def test_bad_rules_rejected_before_account_use(bad):
    with pytest.raises(ValueError):
        initial(**bad)
