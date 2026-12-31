from decimal import Decimal as D

import pytest

from prajna.execution import LimitBlocked, affordable, fill_costs, settle_lots, split_lots

DAY = "2026-01-06"
RULES = dict(fee_rate="0.002", min_commission="5", sell_tax_rate="0.0005")


def test_cost_schedule_switches_on_effective_day():
    rules = dict(RULES, schedule=[
        dict(RULES, effective_from="2026-01-05"),
        dict(RULES, effective_from=DAY, fee_rate="0.001", sell_tax_rate="0.001"),
    ])
    assert fill_costs("2026-01-05", "A", -250, D("12.04"), rules) == (D("12.04"), D("6.02"), D("1.51"), D(0))
    assert fill_costs(DAY, "A", -250, D("12.04"), rules) == (D("12.04"), D("5"), D("3.01"), D(0))
    with pytest.raises(ValueError):
        fill_costs("2026-01-02", "A", 100, D(10), rules)
    rules["schedule"].reverse()
    with pytest.raises(ValueError):
        fill_costs(DAY, "A", 100, D(10), rules)


def test_directional_slippage_band_and_queue():
    rules = dict(RULES, slippage_bps=100, price_limits={
        "A": dict(lower="9", upper="11", evidence="synthetic"),
    })
    assert fill_costs(DAY, "A", 100, D("10.99"), rules)[0] == D(11)
    assert fill_costs(DAY, "A", -100, D("9.01"), rules)[0] == D(9)
    assert fill_costs(DAY, "B", -100, D(10), rules)[0] == D("9.9")
    assert affordable(DAY, "A", 100, D(11), rules, D(2000), 100) == 0
    with pytest.raises(LimitBlocked):
        fill_costs(DAY, "A", -100, D(9), rules)
    with pytest.raises(ValueError):
        fill_costs(DAY, "A", 100, D(12), rules)


def test_whole_lot_budget_includes_slippage_minimum_and_tax():
    rules = dict(RULES, slippage_bps=10, buy_tax_rate="0.001")
    assert affordable(DAY, "A", 299, D(10), rules, D("2008.99"), 100) == 100
    assert affordable(DAY, "A", 299, D(10), rules, D("2009.00"), 100) == 200
    assert affordable(DAY, "A", 99, D(10), rules, D("2009.00"), 100) == 0


def test_exact_preserves_fractional_cent_boundary():
    rules = dict(RULES, min_commission=0, fee_rate="0.001", precision="exact")
    assert fill_costs(DAY, "A", 100, D("1.00001"), rules) == (D("1.00001"), D("0.100001"), D(0), D(0))
    assert affordable(DAY, "A", 100, D("1.00001"), rules, D("100.101"), 100) == 0
    assert affordable(DAY, "A", 100, D("1.00001"), rules, D("100.101001"), 100) == 100
    del rules["precision"]
    assert affordable(DAY, "A", 100, D("1.00001"), rules, D("100.10"), 100) == 100


@pytest.mark.parametrize("bad", [
    {"slippage_bps": 10000}, {"sell_tax_rate": -1}, {"min_commission": "NaN"},
    {"fee_rate": True}, {"precision": "float"}, {"schedule": []},
])
def test_invalid_policies_fail_closed(bad):
    with pytest.raises(ValueError):
        fill_costs(DAY, "A", 10, D(10), RULES | bad)


def test_bilateral_transfer_charge_is_separate_and_consumes_buying_power():
    rules = dict(RULES, schedule=[dict(RULES, effective_from=DAY, transfer_fee_rate="0.000015")])
    assert fill_costs(DAY, "A", 100, D(10), rules) == (D(10), D(5), D(0), D("0.02"))
    assert fill_costs(DAY, "A", -100, D(10), rules) == (D(10), D(5), D("0.50"), D("0.02"))
    assert affordable(DAY, "A", 100, D(10), rules, D("1005.01"), 100) == 0
    assert affordable(DAY, "A", 100, D(10), rules, D("1005.02"), 100) == 100
    assert fill_costs(DAY, "A", 100, D(10), dict(rules, precision="exact"))[-1] == D("0.015")


def test_fifo_sale_cannot_consume_same_day_shares_or_partially_mutate_on_failure():
    lots = {}
    settle_lots(lots, "2026-01-05", "A", 100)
    settle_lots(lots, DAY, "A", 50)
    with pytest.raises(ValueError):
        settle_lots(lots, DAY, "A", -101)
    assert lots == {"A": [["2026-01-05", 100], [DAY, 50]]}
    settle_lots(lots, "2026-01-07", "A", -120)
    assert lots == {"A": [[DAY, 30]]}
    settle_lots(lots, "2026-01-07", "A", -30)
    assert not lots


def test_split_preserves_acquisition_dates_and_rejects_fractional_lots_atomically():
    lots = {"A": [["2026-01-05", 100], [DAY, 21]]}
    with pytest.raises(ValueError):
        split_lots(lots, "A", 1, 2)
    assert lots == {"A": [["2026-01-05", 100], [DAY, 21]]}
    split_lots(lots, "A", 2, 1)
    settle_lots(lots, DAY, "A", -200)
    assert lots == {"A": [[DAY, 42]]}
    with pytest.raises(ValueError):
        settle_lots(lots, DAY, "A", -1)
    split_lots(lots, "A", 1, 2)
    assert lots == {"A": [[DAY, 21]]}


def test_same_day_buys_share_one_batch_and_reject_backdated_fills():
    lots = {"A": [[DAY, 30]]}
    settle_lots(lots, DAY, "A", 70)
    with pytest.raises(ValueError):
        settle_lots(lots, "2026-01-05", "A", 1)
    assert lots == {"A": [[DAY, 100]]}


def test_flat_transfer_is_not_hidden():
    assert fill_costs(DAY, "A", 100, D(10), dict(RULES, transfer_fee_rate="0.0001"))[-1] == D("0.10")
