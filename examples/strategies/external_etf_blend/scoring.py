"""Optional local postprocessing of an existing portfolio ledger, not a simulator."""

from math import isfinite, sqrt
from statistics import mean, stdev


def derived_sharpe(ledger):
    """Close-to-close, sample SD, 252 sessions/year; zero risk-free rate."""
    if not ledger["settled"]:
        return None
    nav = [point["nav"] for point in ledger["equity_curve"]]
    if len(nav) < 3 or any(v is None or not isfinite(v) or v <= 0 for v in nav):
        return None
    returns = [b / a - 1 for a, b in zip(nav[:-1], nav[1:], strict=True)]
    deviation = stdev(returns)
    return mean(returns) / deviation * sqrt(252) if deviation > 0 else None
