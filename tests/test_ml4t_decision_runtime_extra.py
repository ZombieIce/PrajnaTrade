"""Optional, synthetic comparisons of pinned ML4T and authoritative A-share execution."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from test_stateful_rebalance_cli import make_bars_and_derived

from prajna_core.adapters.a_share import PrajnaTradeAShareAdapter
from prajna_core.adapters.ml4t_backtest import ML4TBacktestAdapter
from prajna_core.contracts import TargetAllocationIntent
from prajnatrade.trading_status import ETF_SYMBOLS

pytest.importorskip("ml4t.backtest")
pl = pytest.importorskip("polars")

A, B, *_ = ETF_SYMBOLS
SHANGHAI = ZoneInfo("Asia/Shanghai")


def prices(data):
    return pl.DataFrame([
        {
            "timestamp": datetime.fromisoformat(row["date"]).replace(tzinfo=SHANGHAI),
            "asset": row["symbol"],
            **{name: row[name] for name in ("open", "high", "low", "close", "volume")},
        }
        for row in data["raw_bars"]
    ])


def decide_from(targets):
    def decide(context, state, *, history):
        weights = targets.get(context.signal_date)
        return TargetAllocationIntent(weights=weights), [*(state or []), context.signal_date]

    return decide


@pytest.mark.parametrize("lot_size", [None, 100])
def test_normal_daily_cn_etf_smoke_one_reconciles_orders_fills_and_ledgers(lot_size):
    days = ["2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02"]
    data = make_bars_and_derived(days)
    decide = decide_from({
        days[0]: {A: 0.2, "CASH": 0.8}, days[1]: {B: 0.3, "CASH": 0.7},
        days[2]: {A: 0.1, B: 0.3, "CASH": 0.6},
    })
    legacy = PrajnaTradeAShareAdapter(decide).run(
        data, "synthetic", "synthetic", partition_name="discovery", initial_cash=10_000,
        transaction_cost_bps=0, execution_rule_version="actual-open-lot-v1" if lot_size else "actual-open-v1",
        lot_sizes=dict.fromkeys(ETF_SYMBOLS, lot_size) if lot_size else None,
    )
    native = ML4TBacktestAdapter(decide).run(prices(data), sessions=days, initial_cash=10_000, lot_size=lot_size)
    assert native.decisions == legacy.decisions
    assert native.strategy_state == legacy.strategy_state
    assert native.platform_state["rebalance_anchor_date"] == legacy.platform_state["rebalance_anchor_date"] == days[2]

    def keys(rows, *fields):
        return [tuple(row[field] for field in fields) for row in rows]

    v1, ml4t = legacy.receipt, native.receipt
    orders = ml4t["orders"]
    assert keys(orders, "submitted", "filled", "symbol", "side", "requested_quantity", "status") == [
        (days[0], days[1], A, "buy", 200, "filled"),
        (days[1], days[2], A, "sell", 200, "filled"),
        (days[1], days[2], B, "buy", 300, "filled"),
        (days[2], days[3], A, "buy", 100, "filled"),
    ]
    assert keys(ml4t["order_attempts"], "signal_date", "date", "status") == keys(
        v1["order_attempts"], "signal_date", "date", "status",
    )
    if lot_size is not None:
        assert keys(orders, "submitted", "filled", "symbol", "side", "requested_quantity", "status") == [
            (attempt["signal_date"], attempt["date"], leg["symbol"], leg["side"],
             leg["target_executable_lots"] * lot_size, leg["status"])
            for attempt in v1["order_attempts"] for leg in attempt["lot_orders"]
            if leg["status"] != "no_trade_required"
        ]
    assert keys(ml4t["fills"], "date", "symbol", "side", "quantity") == keys(v1["fills"], "date", "symbol", "side", "quantity")
    for left, right in zip(ml4t["fills"], v1["fills"], strict=True):
        for field in ("price", "fee"):
            assert left[field] == pytest.approx(right[field], rel=0, abs=0.01)
    assert keys(ml4t["equity_curve"], "date") == keys(v1["equity_curve"], "date")
    previous_nav = 10_000
    for left, right in zip(ml4t["equity_curve"], v1["equity_curve"], strict=True):
        for field in ("cash", "nav", "dividend_receivables"):
            assert left[field] == pytest.approx(right[field], rel=0, abs=0.01)
        assert left["shares"] == {symbol: item["quantity"] for symbol, item in right["holdings"].items()}
        assert left["return"] == pytest.approx(right["nav"] / previous_nav - 1, rel=0, abs=1e-6)
        assert left["weights"]["CASH"] == pytest.approx(right["cash"] / right["nav"], rel=0, abs=1e-6)
        for symbol, holding in right["holdings"].items():
            assert left["weights"][symbol] == pytest.approx(holding["market_value"] / right["nav"], rel=0, abs=1e-6)
        previous_nav = right["nav"]


def test_gap_open_executes_at_next_session_open_in_both_engines():
    days = ["2024-02-02", "2024-02-05", "2024-02-06"]
    data = make_bars_and_derived(days)
    for bar in data["raw_bars"]:
        if bar["date"] == days[1] and bar["symbol"] == A:
            bar.update(open=12.0, high=14.0, close=14.0)
    decide = decide_from({days[0]: {A: 0.2, "CASH": 0.8}})
    ashare = PrajnaTradeAShareAdapter(decide).run(
        data, "synthetic", "synthetic", partition_name="discovery", initial_cash=10_000, transaction_cost_bps=0,
    )
    ml4t = ML4TBacktestAdapter(decide).run(prices(data), sessions=days, initial_cash=10_000)

    assert ml4t.receipt["execution"]["mode"] == "next_bar"
    assert ml4t.receipt["execution"]["price"] == "open"
    for replay in (ashare, ml4t):
        (fill,) = replay.receipt["fills"]
        assert (fill["date"], fill["price"]) == (days[1], 12.0)
        assert replay.receipt["equity_curve"][0]["cash"] == 10_000
    assert ml4t.receipt["fills"][0]["quantity"] == 200  # Size from Friday's close, not Monday's open.


def test_ml4t_rejects_missing_next_session_instead_of_filling_a_day_late():
    days = ["2024-02-02", "2024-02-05", "2024-02-06"]
    data = make_bars_and_derived([days[0], days[2]])
    adapter = ML4TBacktestAdapter(decide_from({days[0]: {A: 0.2, "CASH": 0.8}}))
    with pytest.raises(ValueError, match="complete daily price panel"):
        adapter.run(prices(data), sessions=days)
