"""Optional, fixed-regression ADF and KPSS for a contiguous synthetic signal segment."""

from importlib.metadata import PackageNotFoundError, version
from math import isfinite
from warnings import catch_warnings, simplefilter

import numpy as np

_VERSION = "0.15.0"


def stationarity_policy():
    try:
        observed = version("statsmodels")
    except PackageNotFoundError:
        observed = None
    if observed != _VERSION:
        raise ValueError("Stationarity requires the locked PrajnaTrade factor-diagnostics extra (statsmodels 0.15.0)")
    return {"backend": "statsmodels", "version": _VERSION, "regression": "c", "adf_maxlag": 1,
            "adf_autolag": None, "kpss_nlags": 4, "min_contiguous_sessions": 40,
            "segment": "longest_contiguous_finite_run_first_on_tie"}


def _segment(values):
    # No dropping gaps and stitching different dates into a new time series.
    longest = values[:0]
    start = 0
    for i, valid in enumerate(np.append(np.isfinite(values), False)):
        if not valid:
            if i - start > len(longest):
                longest = values[start:i]
            start = i + 1
    return longest


def _null(reason):
    return {"statistic": None, "p_value": None, "lag_sessions": None, "reason": reason}


def _test(run):
    from statsmodels.tools.sm_exceptions import InterpolationWarning

    try:
        with catch_warnings(record=True) as notes:
            simplefilter("always")
            statistic, p_value, lag, *_ = run()
    except (ValueError, np.linalg.LinAlgError, ZeroDivisionError, FloatingPointError):
        return _null("test_failed")
    if not isfinite(statistic) or not isfinite(p_value):
        return _null("numerically_undefined")
    bounds = any(issubclass(note.category, InterpolationWarning) for note in notes)
    # KPSS tabulates a bounded p-value; report the direction of that bound,
    # not the printed cap as an exact p-value.
    bound = ("actual_at_least_reported" if p_value > 0.05 else "actual_at_most_reported") if bounds else None
    return {"statistic": float(statistic), "p_value": float(p_value), "p_value_bound": bound,
            "lag_sessions": int(lag), "reason": None,
            "test_warning": any(not issubclass(note.category, InterpolationWarning) for note in notes)}


def stationarity(values, policy, *, binary=False):
    if policy is None:
        return {"status": "not_requested"}
    segment = _segment(values)
    reason = None
    if binary:
        reason = "binary_price_event"
    elif len(segment) < policy["min_contiguous_sessions"]:
        reason = "insufficient_contiguous_history"
    elif np.all(segment == segment[0]):
        reason = "constant_signal"
    if reason is not None:
        return {"segment_sessions": len(segment), "adf": _null(reason), "kpss": _null(reason)}
    from statsmodels.tsa.stattools import adfuller, kpss

    return {
        "segment_sessions": len(segment),
        "adf": _test(lambda: adfuller(segment, maxlag=policy["adf_maxlag"], regression=policy["regression"],
                                      autolag=policy["adf_autolag"], result_object=False)),
        "kpss": _test(lambda: kpss(segment, regression=policy["regression"], nlags=policy["kpss_nlags"],
                                  result_object=False)),
    }
