"""Close-to-close momentum on synchronized histories visible at the decision time."""

from math import isfinite

STRATEGIES = ("momentum", "reversal")


def _finite(value):
    return type(value) in (int, float) and isfinite(value)


def _rank(item):
    symbol, score = item
    if not isinstance(symbol, str) or not symbol.strip() or not _finite(score):
        raise ValueError(f"Invalid score or symbol for {symbol!r}")
    return -score, symbol


def momentum(closes: dict[str, list[float]], period: int = 20) -> dict[str, float]:
    return rank_returns(closes, period, "momentum")


def rank_returns(closes: dict[str, list[float]], period: int, strategy: str) -> dict[str, float]:
    """Rank trailing returns or their negation on the same visible window."""
    if strategy not in STRATEGIES:
        raise ValueError("Unknown strategy")
    if type(period) is not int or period < 1 or not closes:
        raise ValueError("Expected a positive period and a nonempty pool")
    scores = {}
    for symbol, history in closes.items():
        if not history or len(history) <= period:
            raise ValueError(f"Insufficient visible closes for {symbol}")
        window = history[-period - 1:]
        if any(not _finite(price) or price <= 0 for price in window):
            raise ValueError(f"Missing or invalid close for {symbol}")
        change = window[-1] / window[0] - 1
        scores[symbol] = -change if strategy == "reversal" else change
    return dict(sorted(scores.items(), key=_rank))


def select(scores: dict[str, float]) -> str:
    """Select the highest score, breaking ties by ascending symbol."""
    if not scores:
        raise ValueError("Expected at least one score")
    return min(scores.items(), key=_rank)[0]


def fixed_scores(spec, sessions, panels):
    """Recompute on the current pool and prefix without accepting research report fields."""
    from .features.comparison import _fixed
    from .features.expression import _evaluate

    plan = _fixed(spec)
    if not panels or plan.fields not in ({"close"}, {"etf_close"}):
        raise ValueError("Expected a close-only factor and a nonempty pool")
    scores = {}
    for symbol, panel in panels.items():
        if panel.keys() != {"fields", "available_at"}:
            raise ValueError("Unexpected decision inputs")
        scores[symbol] = _evaluate(plan, sessions, **panel)[-1]["value"]
    return dict(sorted(scores.items(), key=_rank))
