"""Synthetic dashboard initializer. No external strategy, quote feed or live account."""

from dataclasses import replace

from prajna_core.adapters.observed_replay import ObservedReplay, run_observed
from prajna_core.data.dashboard_replay_quotes import SAMPLE_DAYS, SAMPLE_SYMBOLS, sample_panel
from prajna_core.registry.portfolio import PORTFOLIO_DEFAULTS
from prajna_core.registry.portfolio_example import decide

_WEIGHTS = {"510880": .125, "513500": .20, "511010": .30, "518880": .225, "159985": .15}


def trades(fills):
    return [
        {"date": f["date"], "symbol": f["symbol"], "side": "买入" if f["side"] == "buy" else "卖出",
         "quantity": int(f["quantity"]), "price": f["price"], "fee": f["fee"]}
        for f in fills
    ]


def holdings(shares, fills, previous_costs):
    costs = previous_costs.copy()
    positions = {s: int(q) for s, q in shares.items()}
    for fill in fills:
        symbol, quantity = fill["symbol"], fill["quantity"]
        if fill["side"] == "buy":
            previous = positions[symbol] - quantity
            costs[symbol] = (previous * costs[symbol] + quantity * fill["price"] + fill["fee"]) / positions[symbol]
        elif not positions[symbol]:
            costs[symbol] = 0.0
    return positions, costs


def curve_points(sessions, backtest, *, prior_costs=None):
    costs = prior_costs.copy() if prior_costs else dict.fromkeys(SAMPLE_SYMBOLS, 0.0)
    curve = []
    for row, comparison in zip(sessions, backtest["equity_curve"], strict=True):
        equity = row["equity"]
        if row["date"] != comparison["date"] or equity["nav"] is None or comparison["nav"] is None:
            raise ValueError("Synthetic pair requires common settled sessions")
        positions, costs = holdings(equity["shares"], row["fills"], costs)
        curve.append({
            "date": row["date"], "tracking": equity["nav"], "backtest": comparison["nav"],
            "cash": equity["cash"], "positions": positions, "costs": costs.copy(),
            "closes": {s: mark["price"] for s, mark in equity["marks"].items()},
        })
    return curve


def _parameters(index):
    if type(index) is not int or index not in range(10):
        raise ValueError("Choose a synthetic dashboard example from 0 to 9")
    weights = dict.fromkeys(SAMPLE_SYMBOLS, 0.0) | _WEIGHTS
    shift = (0, .02, -.12, .06, -.08, .03, -.105, .1, -.055, -.15)[index]
    weights["518880"] = round(weights["518880"] + shift, 3)
    weights["511010"] = round(weights["511010"] - shift, 3)
    if index == 8:
        weights.update({"512100": .1, "159985": .05})
    band = index in (3, 7)
    return {"template": "fixed", "frequency": "band" if band else "monthly",
            "band": .008 if band else .1, "weights": weights}


def pending_orders(last):
    # Indicative lots for a real emitted intent, never a fill or an invented future bar.
    if not last["signal"]:
        return []
    equity = last["equity"]
    legs = []
    for symbol, weight in last["signal"]["target_weights"].items():
        price = equity["marks"][symbol]["price"]
        change = 100 * int(equity["nav"] * weight / price / 100) - int(equity["shares"][symbol])
        if change:
            legs.append({"symbol": symbol, "side": "买入" if change > 0 else "卖出", "quantity": abs(change)})
    return legs


def replay_options(index):
    params = _parameters(index)

    def decision(context, state, *, history):
        return decide(context, state, params)

    return dict(PORTFOLIO_DEFAULTS, decision=decision, benchmark=None, history_counts={},
                   schedule={"signal_note_key": "note"}, trading_cost_policy=None)


def tracking_panel(market, index):
    # Only the simulated execution quote changes. Keep every shared close and cost rule.
    key = market.dates[1], "513500"
    quote = market.bars[key]
    delayed = {**quote, "open": round(quote["open"] * (1.003 + index * .0005), 3)}
    panel = replace(market.for_ledger(), bars={**market.bars, key: delayed})
    return panel, (f"11 月 3 日模拟首单延迟，513500 成交参考价由 {quote['open']:.3f} 变为 {delayed['open']:.3f} 元。"
                   "两账均按 100 份一手、佣金 1 bp、滑点 2 bp 计算，成交份数、费用和后续收益随之变化。")


def replay(index=0):
    """Initialize a settled pair once. Quote refreshes consume the returned snapshots."""
    options = replay_options(index)
    market = sample_panel(SAMPLE_DAYS)
    backtest = run_observed(market.for_ledger(), **options)
    panel, reason = tracking_panel(market, index)
    tracking = ObservedReplay(panel, open_ended=True, **options)
    sessions = [tracking.step() for _ in tracking.sessions]
    book = tracking.result()
    return paired_row(index, sessions, backtest, book, reason)


def paired_row(index, sessions, backtest, book, reason):
    params = _parameters(index)
    curve = curve_points(sessions, backtest)
    rebalance = "带宽触发，按收盘价估算，待下次开盘撮合" if params["frequency"] == "band" else "月度调仓"
    return {
        "data_kind": "synthetic", "symbols": list(SAMPLE_SYMBOLS), **params, **PORTFOLIO_DEFAULTS,
        **{key: curve[-1][key] for key in ("cash", "positions", "closes", "costs")},
        "previous_nav": curve[-2]["tracking"], "curve": curve,
        "trades": trades(book["fills"]), "backtest_trades": trades(backtest["fills"]),
        "signals": [{"date": signal["date"], "text": "首次建仓" if signal["purpose"] == "initial" else rebalance}
                    for signal in book["signals"]],
        "pending": pending_orders(sessions[-1]),
        "reason": reason,
    }


def observation_allocations():
    """Only the fixed example allocation rules. No replay prices or economic decisions."""
    return [{**_parameters(i), "symbols": list(SAMPLE_SYMBOLS)} for i in range(10)]
