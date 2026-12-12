"""Allocate cash for native A-share lot orders without changing the fill matcher."""

from math import fsum


def _buy_cost(quantity, raw, band, slip, fee, policy):
    """Quote an exact quantity before selecting native matcher amount envelopes."""
    price = raw * (1 + slip)
    if band is not None:
        price = min(band["upper"], max(band["lower"], price))
    notional = quantity * price
    if policy is None:
        return notional + notional * fee
    commission = max(notional * policy["commission_rate"], policy["minimum_commission"])
    return notional + commission + notional * policy["buy_tax_rate"] + notional * policy["transfer_fee_rate"]


def buy_costs(day, demands, prices, bars, fee, slip, trading_cost_policy):
    """Quote unscaled, all-in budgets for desired share quantities."""
    policy = None
    if trading_cost_policy is not None:
        policy = next((entry for entry in reversed(trading_cost_policy["schedule"])
                       if entry["effective_from"] <= day), None)
        if policy is None:
            raise ValueError(f"No trading cost policy is effective on {day}.")
    return {
        symbol: _buy_cost(quantity, prices[symbol], bars[day, symbol].get("price_limits"), slip, fee, policy)
        for symbol, quantity in demands.items()
    }


def buy_envelopes(day, demands, prices, bars, cash, fee, slip, trading_cost_policy, *, amount_budgets=None):
    """Fund whole-share targets at all-in cost, respecting explicit money budgets."""
    amount_budgets = amount_budgets or {}
    caps = buy_costs(day, demands, prices, bars, fee, slip, trading_cost_policy)
    caps.update(amount_budgets)
    if fsum(caps.values()) <= cash:
        return caps
    deficits = {symbol: quantity * prices[symbol] for symbol, quantity in demands.items()}
    deficits.update(amount_budgets)
    scale = max(0.0, cash) / fsum(deficits.values()) if deficits else 0.0
    return {symbol: min(caps[symbol], deficit * scale) for symbol, deficit in deficits.items()}
