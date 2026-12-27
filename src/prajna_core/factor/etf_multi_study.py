"""Thin time-series comparator over authorized per-ETF Discovery projections."""

from prajna_core.contracts.schema import digest
from prajna_core.factor.etf_study import _window


def common_windows(series, *, fit_at, lookback, diagnostics, horizons=(1, 5, 20)):
    """Intersect mature (signal, exit) date pairs separately per horizon.

    Each asset's own slot axis and original signal/label validity remain intact.
    The only new loss is a usable local label absent for another selected ETF.
    This comparator performs no data access, trading, or cross-sectional IC.
    """
    if not series:
        raise ValueError("Select at least one ETF")
    result = []
    for horizon in horizons:
        eligible = {}
        for symbol, (decisions, cells, status) in series.items():
            dates = set()
            _window(horizon, decisions, cells, status, len(decisions), fit_at, None, lookback,
                    matched_dates=dates)
            eligible[symbol] = dates
        cohort = set.intersection(*eligible.values())
        rows = {}
        for symbol, (decisions, cells, status) in series.items():
            report = _window(horizon, decisions, cells, status, len(decisions), fit_at, diagnostics,
                             lookback, cohort=cohort)
            if report["matched"] != len(cohort):
                raise ValueError("ETF comparison did not preserve the common mature date pairs")
            rows[symbol] = {**report, "local_matched": len(eligible[symbol]),
                            "timing_minus_hold": (report["timing_mean"] - report["hold_mean"] if cohort else None)}
        ordered = sorted(cohort)
        result.append({"sessions": horizon, "matched": len(cohort),
                       "first_signal": ordered[0][0] if ordered else None,
                       "last_signal": ordered[-1][0] if ordered else None,
                       "last_exit": max(d[1] for d in ordered) if ordered else None,
                       "cohort_id": digest(ordered), "assets": rows})
    return result
