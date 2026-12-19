"""Exploratory summaries of authorized synthetic single-asset signal histories."""

from bisect import bisect_right
from collections import Counter
from statistics import fmean

import numpy as np

from prajna_core.factor.etf_diagnostics import associations
from prajna_core.factor.etf_stationarity import stationarity, stationarity_policy


def profile_policy(rule, *, quantile_lookback=None, quantile_min_history=None, event_spacing=None, stationarity_on=None):
    binary = rule["rule"] == "price_breakout"
    if binary:
        if quantile_lookback is not None or quantile_min_history is not None:
            raise ValueError("Binary price events do not use historical quantile strata")
        spacing = 5 if event_spacing is None else event_spacing
        if not 1 <= spacing <= 252:
            raise ValueError("Expected 1..252 sessions for minimum ETF event spacing")
        choice = {"event": {"min_spacing_sessions": spacing, "trigger": "observed_false_to_true_with_no_gap"}}
    else:
        if event_spacing is not None:
            raise ValueError("Event spacing requires the pinned ETF breakout study")
        width = 60 if quantile_lookback is None else quantile_lookback
        minimum = 20 if quantile_min_history is None else quantile_min_history
        if not 3 <= minimum <= width <= 252:
            raise ValueError("Require 3 <= quantile minimum history <= lookback sessions <= 252")
        choice = {"quantile_strata": {"probabilities": [0.25, 0.5, 0.75], "lookback_sessions": width,
                                     "min_history": minimum, "tie_policy": "upper_bucket_identical_cutoffs_missing"}}
    return {"schema": "synthetic-etf-factor-profile-v1", **choice,
            "stationarity": stationarity_policy() if stationarity_on else None,
            "regression": "descriptive_univariate_ols_with_intercept_on_matched_pairs",
            "summary_quantiles": [0.05, 0.25, 0.50, 0.75, 0.95], "std_ddof": 0,
            "quantile_method": "linear", "moments": "population_excess_kurtosis",
            "autocorrelation_lags": [1, 5, 20], "autocorrelation_min_pairs": 3}


def profile_options(policy):
    options = {"stationarity_on": policy["stationarity"] is not None}
    if "event" in policy:
        return {**options, "event_spacing": policy["event"]["min_spacing_sessions"]}
    return {**options, "quantile_lookback": policy["quantile_strata"]["lookback_sessions"],
            "quantile_min_history": policy["quantile_strata"]["min_history"]}


def _summary(values, policy):
    finite = values[np.isfinite(values)]
    count = len(finite)
    out = {"sessions": len(values), "observations": count, "missing": len(values) - count,
           "missing_rate": (len(values) - count) / len(values), "mean": None, "std": None, "quantiles": None,
           "skew": None, "excess_kurtosis": None, "shape_reason": "insufficient_observations"}
    if not count:
        return out
    scale = float(np.max(np.abs(finite))) or 1.0
    scaled = finite / scale
    q = np.quantile(finite, policy["summary_quantiles"], method=policy["quantile_method"])
    out.update(mean=float(scaled.mean()) * scale, std=float(scaled.std(ddof=policy["std_ddof"])) * scale,
               quantiles=dict(zip([f"{p:.2f}" for p in policy["summary_quantiles"]], q.tolist(), strict=True)))
    if len(finite) >= 4:
        if np.all(finite == finite[0]):
            out["shape_reason"] = "constant_signal"
        else:
            from scipy.stats import kurtosis, skew

            moments = (float(skew(scaled, bias=True)), float(kurtosis(scaled, fisher=True, bias=True)))
            if all(np.isfinite(x) for x in moments):
                out.update(skew=moments[0], excess_kurtosis=moments[1], shape_reason=None)
            else:
                out["shape_reason"] = "numerically_undefined"
    return out


def _autocorrelation(values, policy):
    rows = []
    for lag in policy["autocorrelation_lags"]:
        earlier, later = values[:-lag], values[lag:]
        present = np.isfinite(earlier) & np.isfinite(later)
        pairs = np.column_stack((earlier[present], later[present]))
        stats = associations(pairs, policy["autocorrelation_min_pairs"])["pearson"]
        rows.append({"lag_sessions": lag, "pairs": len(pairs), **stats})
    return rows


def _strata_signals(values, policy):
    rule = policy["quantile_strata"]
    width, minimum = rule["lookback_sessions"], rule["min_history"]
    result = []
    for i, current in enumerate(values):
        past = values[max(0, i - width):i]
        known = past[np.isfinite(past)]
        if not np.isfinite(current):
            result.append((None, "signal_missing"))
        elif len(known) < minimum:
            result.append((None, "insufficient_past_history"))
        else:
            cutoffs = np.quantile(known, rule["probabilities"], method=policy["quantile_method"]).tolist()
            if cutoffs != sorted(set(cutoffs)):
                result.append((None, "coincident_cutoffs"))
            else:
                result.append((bisect_right(cutoffs, float(current)), None))
    return result


def _event_signals(values, spacing):
    selected, ignored = set(), Counter()
    prior, last = None, None
    for i, value in enumerate(values):
        if not np.isfinite(value):
            prior = None
        elif not value:
            prior = False
        else:
            if prior is None:
                ignored["unconfirmed_edge"] += 1
            elif prior:
                ignored["continuing_episode"] += 1
            elif last is not None and i - last < spacing:
                ignored["minimum_spacing"] += 1
            else:
                selected.add(i)
                last = i
            prior = True
    return selected, dict(ignored)


def _mean(values):
    return fmean(values) if values else None


class FactorProfile:
    """Plan decisions without forward returns, then summarize only matched outcomes."""

    def __init__(self, decisions, policy):
        self.policy = policy
        self.values = np.asarray([np.nan if row["reason"] else row["value"] for row in decisions], dtype=float)
        self.missing = dict(Counter(row["reason"] for row in decisions if row["reason"]))
        self.strata = self.events = self.event_ignores = None
        if "event" in policy:
            self.events, self.event_ignores = _event_signals(self.values, policy["event"]["min_spacing_sessions"])
        else:
            self.strata = _strata_signals(self.values, policy)

    def report(self):
        profile = {"summary": _summary(self.values, self.policy), "autocorrelation": _autocorrelation(
            self.values, self.policy), "missing_reasons": self.missing}
        profile["stationarity"] = stationarity(self.values, self.policy["stationarity"], binary=self.events is not None)
        result = {"factor_profile": profile}
        if self.events is not None:
            result["price_event_signals"] = {"selected_on_decision_axis": len(self.events), "ignored": self.event_ignores}
        return result

    def matched(self, pairs, always_hold):
        if self.events is not None:
            outcomes = [value for i, _, value in pairs if i in self.events]
            average = _mean(outcomes)
            return {"quantile_strata": {"reason": "binary_price_event"},
                    "price_events": {"paired": len(outcomes), "mean": average, "always_hold_mean": always_hold,
                                     "event_minus_always_hold": average - always_hold if outcomes else None}}
        bins = [[] for _ in range(len(self.policy["quantile_strata"]["probabilities"]) + 1)]
        unassigned = Counter()
        for i, _, value in pairs:
            group, why = self.strata[i]
            if why:
                unassigned[why] += 1
            else:
                bins[group].append(value)
        means = [_mean(group) for group in bins]
        covered = [value for group in bins for value in group]
        return {"quantile_strata": {
            "groups": [{"bucket": i, "pairs": len(group), "mean": mean}
                       for i, (group, mean) in enumerate(zip(bins, means, strict=True), start=1)],
            "unassigned": dict(unassigned), "classified_pairs": len(covered),
            "hold_mean_on_classified": _mean(covered),
            "top_minus_bottom": means[-1] - means[0] if bins[-1] and bins[0] else None,
        }}
