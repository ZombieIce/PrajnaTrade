"""Raw close and volume expressions on point-in-time projections."""

from .comparison import compare, definition
from .expression import evaluate, evaluate_context, required_history

__all__ = ["compare", "definition", "evaluate", "evaluate_context", "market_formula", "required_history"]


def market_formula(name, *, etf=False):
    """Select daily price and volume expressions. Bind the positive integer parameter days at evaluation."""
    price, volume = ("etf_close", "etf_volume") if etf else ("close", "volume")
    daily = f"{price} / lag({price}, 1) - 1"
    flat = f"rolling_min({price}, days) == rolling_max({price}, days)"
    formulas = {
        "volatility": f"rolling_std({daily}, days)",
        "price_volume": f"rolling_sum(({daily}) * {volume}, days) / rolling_sum({volume}, days)",
        "downside_risk": f"rolling_rms(where({daily} < 0, {daily}, 0), days)",
        "trend": f"{price} / where({flat}, {price}, rolling_mean({price}, days)) - 1",
        "breakout": f"{price} > rolling_max(lag({price}, 1), days)",
    }
    if name not in formulas:
        raise ValueError("Unknown market expression")
    return formulas[name]
