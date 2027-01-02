"""ADR 0007 D2/D6, T3. Exercise the shipping matcher against synthetic prior books.

Run this file alone for both the supported examples and the candidate contract
failures. Numeric expectations are literals from the ADR, not a second matcher.
"""
from copy import deepcopy
from decimal import Decimal as D

import pytest
from test_rebuild_stock_window import control
from test_rebuild_stock_window import sample as sample

from prajna import app, contracts
from prajna.engine import initial, step
from prajna.execution import settle_lots

RECORD = "2026-01-05"
OPEN = "2026-01-06"
NEXT = "2026-01-07"


def prior(cash, positions, marks, *, minimum=0, transfer=0, sale_tax=0):
    """A resumed synthetic book; all supplied holdings are prior-session lots."""
    schedule = [dict(effective_from=RECORD, fee_rate=0, min_commission=minimum,
                     transfer_fee_rate=transfer, sell_tax_rate=sale_tax)]
    book = initial(cash, lot=100, budget="notional", fee_rate=0, min_commission=minimum,
                   sell_tax_rate=sale_tax, schedule=schedule)
    book.update(positions=positions.copy(), lots={s: [[RECORD, n]] for s, n in positions.items()},
                nav=str(D(str(cash)) + sum(n * D(str(marks[s])) for s, n in positions.items())))
    return book


def signed_fills(book):
    return [(f["symbol"], f["quantity"], D(f["fee"])) for f in book["fills"]]


@pytest.mark.parametrize("held,cash,claim,weight,expected_fill,available", [
    (900, 1000, 100, ".5", [("A", 100, D(0))], 900),
    (900, 0, 100, "1", [], 0),
    (1000, 990, 10, ".5", [], 990),
], ids=["buy-100", "pay-at-close", "already-at-target"])
def test_registered_cash_is_equity_once_and_never_a_security(held, cash, claim, weight, expected_fill, available):
    mark = {"A": 1}
    book = prior(cash, {"A": held}, mark)
    # A previously recorded cash entitlement can have a different record-date quantity.
    # e.g. 100 units entitled to 1 per unit, subsequently increased to 900 held.
    book["locked"] = [dict(symbol="A", ex=OPEN, pay=OPEN, available="close",
                           amount=str(claim), quantity="100", event_id="synthetic-cash")]
    close = step(book, RECORD, "close", mark, {"A": weight})
    opened = step(close, OPEN, "open", mark)
    assert D(opened["nav"]) == held + cash + claim
    assert [D(r["amount"]) for r in opened["receivables"]] == [claim]
    assert signed_fills(opened) == expected_fill
    assert D(opened["cash"]) == available
    if cash == 0:
        assert opened.get("remaining") == {"A": 100}
        paid = step(opened, OPEN, "close", mark, retry=True)
        assert (D(paid["cash"]), D(paid["paid"]), paid["receivables"]) == (100, 100, [])
        next_open = step(paid, NEXT, "open", mark)
        assert signed_fills(next_open) == [("A", 100, D(0))]
        assert (next_open["positions"], D(next_open["cash"]), D(next_open["nav"])) == ({"A": 1000}, 0, 1000)


@pytest.mark.parametrize("cash,expected,left,remaining", [
    (3009, [("B", 100, D(5))], 2004, {"A": 100, "B": 100}),
    (3010, [("A", 100, D(5)), ("B", 200, D(5))], 0, {}),
], ids=["one-yuan-short", "exact-cash"])
def test_commission_in_each_pro_rata_demand(cash, expected, left, remaining):
    # Constant E=4000: caps are 1,005 and 2,005. X has an observed opening but cannot sell.
    marks = {"A": 10, "B": 10, "X": (D(4000) - cash) / 100}
    book = prior(cash, {"X": 100}, marks, minimum=5)
    closed = step(book, RECORD, "close", marks, {"A": ".25125", "B": ".50125"})
    opened = step(closed, OPEN, "open", marks, fill_limits={"X": 0})
    assert signed_fills(opened) == expected
    assert D(opened["cash"]) == left
    for symbol in ("A", "B"):
        assert opened.get("remaining", {}).get(symbol) == remaining.get(symbol)
        if symbol in remaining:
            assert opened["orders"][symbol]["reason"] == "cash_insufficient"


def test_zero_capacity_excluded_before_scaling_zero_fee_batch():
    marks = {"A": 10, "B": 10, "X": 100}
    closed = step(prior(10000, {"X": 100}, marks), RECORD, "close", marks, {"A": ".5", "B": ".5"})
    opened = step(closed, OPEN, "open", marks, fill_limits={"A": 0, "X": 0})
    assert signed_fills(opened) == [("B", 1000, D(0))]
    assert (D(opened["cash"]), opened["remaining"]["A"]) == (0, 1000)


@pytest.mark.parametrize("halt_a,extra,expected,left", [
    (False, 0, [], 1005),
    (True, 0, [("B", 100, D(5))], 0),
    (True, ".00001", [], 1005),
], ids=["equal-split", "only-B-executable", "extra-cent"])
def test_executable_buy_envelope(halt_a, extra, expected, left):
    marks = {"A": 10, "B": 10, "X": "10.05"}
    closed = step(prior(1005, {"X": 100}, marks, minimum=5, transfer=extra),
                  RECORD, "close", marks, {"A": ".5", "B": ".5"})
    quotes = {s: p for s, p in marks.items() if not (halt_a and s == "A")}
    opened = step(closed, OPEN, "open", quotes, suspended={"A": 10} if halt_a else {}, fill_limits={"X": 0})
    assert (signed_fills(opened), D(opened["cash"])) == (expected, left)


@pytest.mark.parametrize("extra,expected,left", [
    (0, [("A", 100, D(5))], 0),
    (".00001", [], 1005),
], ids=["priority-A", "priority-extra-cent"])
def test_explicit_priority_reaches_matcher(extra, expected, left):
    # The v2 weight map cannot carry this policy. Exercise the named ADR intent at the
    # close boundary; absence of the intent fails only these two cases.
    marks = {"A": 10, "B": 10, "X": "10.05"}
    book = prior(1005, {"X": 100}, marks, minimum=5, transfer=extra)
    intent = contracts.TargetWeightsIntent(weights={"A": .5, "B": .5},
                                           shortfall_policy="by_priority", priority_order=["A", "B"])
    closed = step(book, RECORD, "close", marks, intent)
    opened = step(closed, OPEN, "open", marks, fill_limits={"X": 0})
    assert (signed_fills(opened), D(opened["cash"])) == (expected, left)


def test_unpriced_holding_blocks_equity_sizing_but_allows_quantifiable_exit():
    marks = {"A": 10, "X": "10.05", "Z": 10}
    closed = step(prior(1005, {"X": 100, "Z": 100}, marks, minimum=5),
                  RECORD, "close", marks, {"A": ".5"})
    opened = step(closed, OPEN, "open", {"A": 10, "Z": 10}, suspended={"X": "10.05"})
    assert signed_fills(opened) == [("Z", -100, D(5))]
    assert opened["orders"]["A"]["reason"] == "equity_basis_unknown"
    assert opened["orders"]["X"]["reason"] == "suspended"


def test_half_targets_cannot_spend_against_a_suspended_valuation():
    marks = {"A": 10, "B": 10, "X": "10.05"}
    closed = step(prior(1005, {"X": 100}, marks, minimum=5),
                  RECORD, "close", marks, {"A": ".5", "B": ".5"})
    opened = step(closed, OPEN, "open", {"A": 10, "B": 10}, suspended={"X": "10.05"})
    assert signed_fills(opened) == []
    assert [opened["orders"][s]["reason"] for s in ("A", "B", "X")] == [
        "equity_basis_unknown", "equity_basis_unknown", "suspended",
    ]


def test_cash_shortfall_preserves_original_lot_reason():
    marks = {"A": 10, "B": 10, "X": "10.05"}
    closed = step(prior(1005, {"X": 100}, marks, minimum=5),
                  RECORD, "close", marks, {"A": ".5", "B": ".5"})
    opened = step(closed, OPEN, "open", marks, fill_limits={"X": 0})
    assert [(opened["remaining"][s], opened["orders"][s]["reason"]) for s in ("A", "B")] == [
        (100, "cash_insufficient"), (100, "cash_insufficient"),
    ]


def test_unique_full_target_uses_sell_proceeds_and_known_cash():
    marks = {"A": 10, "X": "10.05", "Z": 10}
    closed = step(prior(1010, {"X": 100, "Z": 100}, marks, minimum=5),
                  RECORD, "close", marks, {"A": "1"})
    opened = step(closed, OPEN, "open", {"A": 10, "Z": 10}, suspended={"X": "10.05"})
    assert signed_fills(opened) == [("Z", -100, D(5)), ("A", 200, D(5))]
    assert D(opened["cash"]) == 0
    assert opened["positions"] == {"X": 100, "A": 200}


def test_mixed_pool_zero_net_order_charges_no_minimum_commission():
    # Different security codes, equal open market value, exactly at both targets.
    stock, etf = "000001.XSHE", "510300.XSHG"
    marks = {stock: 10, etf: 2}
    held = {stock: 100, etf: 500}
    closed = step(prior(0, held, marks, minimum=5), RECORD, "close", marks, {stock: ".5", etf: ".5"})
    opened = step(closed, OPEN, "open", marks)
    assert (signed_fills(opened), opened["positions"], D(opened["cash"]), D(opened["nav"])) == ([], held, 0, 2000)


def test_sell_funds_buy_after_actual_directional_tax_and_fees():
    marks = {"A": 10, "B": 10}
    closed = step(prior(0, {"B": 200}, marks, minimum=5, sale_tax=".001", transfer=".00001"),
                  RECORD, "close", marks, {"A": "1"})
    opened = step(closed, OPEN, "open", marks)
    assert signed_fills(opened) == [("B", -200, D("7.02")), ("A", 100, D("5.01"))]
    assert D(opened["cash"]) == D("987.97")
    assert [D(f["tax"]) for f in opened["fills"]] == [2, 0]


def test_t_plus_one_uses_each_acquisition_date():
    lots = {"A": [[RECORD, 100], [OPEN, 100]]}
    before = deepcopy(lots)
    with pytest.raises(ValueError, match="sellable"):
        settle_lots(lots, OPEN, "A", -200)
    assert lots == before
    settle_lots(lots, OPEN, "A", -100)
    assert lots == {"A": [[OPEN, 100]]}
    settle_lots(lots, NEXT, "A", -100)
    assert lots == {}


def test_context_does_not_share_mutable_holdings_or_nested_receipts():
    shares = {"A": 100}
    attempt = {"fills": [{"symbol": "A", "quantity": 100}]}
    context = contracts.DecisionContext(signal_date=RECORD, cash=0, shares=shares, equity=1000,
                                        month_session=1, week_start=True, rebalance_anchor_date=None,
                                        previous_order_attempted=attempt, last_filled_target=None,
                                        last_monthly_filled_target=None, prior_close_weights=None)
    shares["A"] = 500
    attempt["fills"][0]["quantity"] = 500
    assert context.shares["A"] == context.previous_order_attempted["fills"][0]["quantity"] == 100
    with pytest.raises(TypeError):
        context.previous_order_attempted["fills"][0]["quantity"] = 500
    with pytest.raises(TypeError):
        context.shares["A"] = 500


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_last_close_signal_does_not_invent_a_next_open(tmp_path, tmp_path_factory, sample, monkeypatch):
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(tmp_path_factory.mktemp("owner")))
    control(tmp_path, data_kind="synthetic")
    report = app.execute(tmp_path_factory.mktemp("results") / "book", "three", workspace=tmp_path, period=1)
    final = report["rows"][-1]
    symbol, = sample["symbols"]
    assert (final["day"], final["phase"], final["state"]["fills"]) == (sample["development"][-1], "close", [])
    assert final["scores"] == {symbol: pytest.approx(100006 / 100003 - 1)}
    assert final["target"] == {symbol: "1"}


def test_legacy_same_day_sale_locks_both_stock_and_etf_until_next_open():
    # The current FIFO entry takes no instrument terms. Record only the observed
    # lock. A dated T+0 override requires the D6 rule input and remains unverified.
    symbols = ("000001.XSHE", "511260.XSHG")
    lots = {}
    for symbol in symbols:
        settle_lots(lots, OPEN, symbol, 100)
    before = deepcopy(lots)
    for symbol in symbols:
        with pytest.raises(ValueError, match="sellable"):
            settle_lots(lots, OPEN, symbol, -100)
        assert lots == before
    for symbol in symbols:
        settle_lots(lots, NEXT, symbol, -100)
    assert lots == {}


@pytest.mark.parametrize("invalid", ["none", "empty", "all-zero", "cash-sentinel", "outside", "nan", "allocation-error"])
def test_invalid_callback_cannot_be_recorded_as_hold_or_liquidation(invalid):
    from test_rebuild_portfolio import DAYS, panel

    from prajna.decision import decide
    from prajna.market.pit import observed_signal_clock, observed_signal_cutoff

    def callback(context, state, *, history):
        if invalid == "none":
            return None, state
        if invalid == "allocation-error":
            return contracts.TargetAllocationIntent(), {"allocation_error": "insufficient_history"}
        weights = {"empty": {}, "all-zero": {"A": 0}, "cash-sentinel": {"CASH": 1},
                   "outside": {"outside": 1}, "nan": {"A": float("nan")}}
        return contracts.TargetAllocationIntent(weights=weights[invalid]), state

    book = step(initial(lot=100), DAYS[1], "close", {})
    unchanged = deepcopy(book)
    with pytest.raises(ValueError):
        decide(panel(), 0, observed_signal_cutoff(DAYS[1], observed_signal_clock()), 1, book, callback)
    assert book == unchanged
