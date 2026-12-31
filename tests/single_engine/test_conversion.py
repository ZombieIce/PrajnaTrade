"""Only invented positions and published split terms, no market or account reads."""
import json
from decimal import Decimal

import pytest

from prajna.engine import initial, step
from prajna.execution import settle_lots, split_lots

CODE = "512100"
DAY = "2022-09-02"
RATIO = (7311, 20000, "ceil")


def holding():
    state = initial("0", fee_rate=0, precision="exact", lot=100)
    return dict(state, day="2022-09-01", phase="close", nav="400000", positions={CODE: 10000},
                lots={CODE: [["2022-08-30", 4000], ["2022-09-01", 6000]]})


def test_registered_total_is_rounded_once_and_fifo_survives():
    lots = holding()["lots"]
    split_lots(lots, CODE, *RATIO)
    assert lots[CODE] == [["2022-08-30", 1462], ["2022-09-01", 2194]]
    settle_lots(lots, DAY, CODE, -1500)
    assert lots[CODE] == [["2022-09-01", 2156]]


def test_adjusted_carry_is_account_specific_until_first_new_quote():
    state = holding()
    for day in (DAY, "2022-09-05"):
        for phase in ("open", "close"):
            event = {CODE: RATIO} if day == DAY and phase == "open" else None
            state = step(json.loads(json.dumps(state)), day, phase, {}, suspended={CODE: 40}, splits=event)
            assert state["positions"] == {CODE: 3656}
            assert Decimal(state["nav"]) == 400000
            assert not state["fills"] and Decimal(state["cash"]) == 0
    resumed = step(state, "2022-09-06", "open", {CODE: "110"})
    assert Decimal(resumed["nav"]) == 3656 * 110
    assert "carried" not in resumed


@pytest.mark.parametrize("rule", [(), ("round",)])
def test_missing_or_unknown_rounding_is_atomic(rule):
    lots = holding()["lots"]
    with pytest.raises(ValueError):
        split_lots(lots, CODE, *RATIO[:2], *rule)
    assert lots == holding()["lots"]


def test_three_books_consume_one_event_without_manufacturing_orders():
    from prajna.engine import books

    opening = initial("400000", precision="exact", lot=100, fee_rate="0.001")
    roles = ("state", "benchmark", "buy_hold")
    prior = {role: dict(holding(), no_decision=True, constructed="2022-08-30") for role in roles}
    options = dict(portfolio=True, stock=False, eligible=False, ready=False,
                   total=8, previous_day="2022-09-01", symbols=[CODE])
    for i, phase in enumerate(("open", "close")):
        prior = books(prior, opening, DAY, phase, {}, {CODE: 40}, None, seq=i+2,
                      splits={CODE: RATIO} if not i else None, **options)
        assert set(prior) == set(roles)
        for book in prior.values():
            assert book["positions"] == {CODE: 3656}
            assert not book["fills"] and not book.get("orders")
            assert Decimal(book["nav"]) == 400000
            assert book["rules"] == opening["rules"]
