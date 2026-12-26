"""Descriptive single-asset time-series associations, not cross-sectional IC."""

from bisect import bisect_right
from random import Random

import numpy as np

from prajna_core.contracts.schema import digest

_METHODS = ("pearson", "spearman")


def diagnostic_policy(window, minimum):
    """Bind the complete policy before reading factor data."""
    window = 60 if window is None else window
    minimum = 20 if minimum is None else minimum
    if not 3 <= minimum <= window <= 252:
        raise ValueError("Require 3 <= rolling minimum pairs <= rolling sessions <= 252")
    return {
        "schema": "etf-ts-association-v1",
        "rolling_sessions": window, "rolling_min_pairs": minimum, "correlation_min_pairs": 3,
        "nonoverlap_anchor": "first_development_session",
        "uncertainty": {
            "method": "moving_block_percentile",
            "block_sessions": "max(5,2*horizon,lookback+horizon)", "seed": 741935,
            "replicates": 399, "min_valid_replicates": 360, "confidence_level": 0.95,
            "min_pairs": 32, "min_occupied_full_blocks": 8,
        },
    }


def _undefined(reason):
    return {method: {"value": None, "reason": reason} for method in _METHODS}


def _correlation(x, y):
    # Normalize before centering to avoid overflowing a squared return or variance.
    a, b = x / np.max(np.abs(x)), y / np.max(np.abs(y))
    a -= a.mean()
    b -= b.mean()
    denom = np.linalg.norm(a) * np.linalg.norm(b)
    if denom == 0:
        return {"value": None, "reason": "numerically_undefined"}
    value = float(np.dot(a, b) / denom)
    return {"value": round(float(np.clip(value, -1, 1)), 14), "reason": None}


def associations(values, minimum):
    if len(values) < minimum:
        return _undefined("insufficient_pairs")
    x, y = values.T
    if np.all(x == x[0]):
        return _undefined("constant_signal")
    if np.all(y == y[0]):
        return _undefined("constant_return")
    # Import the statistics backend only for a defined diagnostic, not during CLI startup.
    from scipy.stats import rankdata

    return {
        "pearson": _correlation(x, y),
        "spearman": _correlation(rankdata(x, method="average"), rankdata(y, method="average")),
    }


def _regression(values, minimum):
    if len(values) < minimum:
        reason = "insufficient_pairs"
    else:
        x, y = values.T
        reason = "constant_signal" if np.all(x == x[0]) else "constant_return" if np.all(y == y[0]) else None
    if reason is None:
        from scipy.stats import linregress

        model = linregress(x, y)
        estimates = {"slope": float(model.slope), "intercept": float(model.intercept),
                     "r_squared": float(model.rvalue ** 2)}
        if all(np.isfinite(value) for value in estimates.values()):
            return {**estimates, "reason": None}
        reason = "numerically_undefined"
    return {"slope": None, "intercept": None, "r_squared": None, "reason": reason}


def _rolling(values, starts, sessions, horizon, policy, *, regression=False):
    width = policy["rolling_sessions"]
    minimum = policy["rolling_min_pairs"]
    windows = []
    # Anchor by exit / label maturity, not by the decision that generated
    # the signal. A label admitted at close on t cannot enter the t-1 window.
    for end in range(width - 1, len(sessions)):
        left = bisect_right(starts, end - width - horizon)
        right = bisect_right(starts, end - horizon)
        sample = values[left:right]
        fit = {"regression": _regression(sample, minimum)} if regression else {}
        windows.append({"through_session": sessions[end], "pairs": right - left,
                        **associations(sample, minimum), **fit})
    summary = {}
    for method in _METHODS:
        valid = [w[method]["value"] for w in windows if w[method]["value"] is not None]
        summary[f"{method}_defined_windows"] = len(valid)
        summary[f"{method}_positive_fraction"] = sum(value > 0 for value in valid) / len(valid) if valid else None
    return {**summary, "windows": windows}


def _bootstrap(values, starts, candidate_days, horizon, lookback, policy, full):
    spec = policy["uncertainty"]
    block = max(5, 2 * horizon, lookback + horizon)
    seed = spec["seed"] + horizon
    blocks, rounds = candidate_days // block, spec["replicates"]
    axis = np.full((candidate_days, 2), np.nan)
    axis[starts] = values
    eligible = np.isfinite(axis[:, 0])
    occupied = sum(int(np.count_nonzero(eligible[i:i + block])) >= (block + 1) // 2
                   for i in range(0, blocks * block, block))
    summary = {"block_sessions": block, "seed": seed, "replicates": rounds, "support_blocks": occupied,
               "reason": None}
    if all(full[m]["value"] is None for m in _METHODS):
        return {**summary, "reason": "association_undefined",
                **{m: {"interval": None, "valid_replicates": 0} for m in _METHODS}}
    if len(starts) < spec["min_pairs"] or occupied < spec["min_occupied_full_blocks"]:
        return {**summary, "reason": "insufficient_block_support",
                **{m: {"interval": None, "valid_replicates": 0} for m in _METHODS}}
    rng = Random(seed)
    samples = {method: [] for method in _METHODS}
    for _ in range(rounds):
        chosen = np.concatenate([
            axis[i:i + block] for i in (rng.randrange(candidate_days - block + 1)
                                        for _ in range((candidate_days + block - 1) // block))
        ])[:candidate_days]
        # Keep missing sessions in the blocks. Only drop them when evaluating
        # the statistic, not when determining temporal distance.
        valid = chosen[np.isfinite(chosen[:, 0])]
        if len(valid) >= spec["min_pairs"]:
            for method, row in associations(valid, policy["correlation_min_pairs"]).items():
                if row["value"] is not None:
                    samples[method].append(row["value"])
    for method, sample in samples.items():
        interval = None
        if len(sample) >= spec["min_valid_replicates"]:
            tail = (1 - spec["confidence_level"]) / 2
            interval = np.quantile(sample, [tail, 1 - tail], method="linear").tolist()
        summary[method] = {"interval": interval, "valid_replicates": len(sample)}
    if any(summary[m]["interval"] is None for m in _METHODS):
        summary["reason"] = "insufficient_valid_replicates"
    return summary


def describe(pairs, sessions, horizon, lookback, policy, *, regression=False):
    """Pairs come exclusively from the existing matched, mature close-label cohort."""
    starts = [i for i, _, _ in pairs]
    values = np.asarray([(signal, outcome) for _, signal, outcome in pairs]).reshape((-1, 2))
    full = associations(values, policy["correlation_min_pairs"])
    chosen = [i for i, start in enumerate(starts) if start % horizon == 0]
    fit = {"regression": _regression(values, policy["correlation_min_pairs"])} if regression else {}
    return {
        **fit,
        "kind": "single_etf_time_series_association",
        "effective_pairs": len(pairs), "pair_identity": digest(
            [[sessions[i], value, target] for i, value, target in pairs]
        ),
        "full": full,
        "nonoverlap": {"pairs": len(chosen), "anchor_session": sessions[0], "stride_sessions": horizon,
                       **associations(values[chosen], policy["correlation_min_pairs"])},
        "rolling": _rolling(values, starts, sessions, horizon, policy, regression=regression),
        "uncertainty": _bootstrap(values, starts, max(0, len(sessions) - horizon), horizon, lookback, policy, full),
    }
