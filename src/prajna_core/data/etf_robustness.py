"""Read-only parameter diagnostics over already compared ETF Discovery receipts."""

from collections import defaultdict
from datetime import date
from itertools import groupby, pairwise
from math import isfinite

from prajna_core.contracts.schema import canonical_json, sha256_text

_WINDOWS = (20, 60, 120)
_FREQUENCIES = ("monthly", "quarterly")
_ROLES = ("candidate", "benchmark", "buy_hold")
_RETURN_FIELDS = {
    "unadjusted_price_only": "raw_price_return",
    "gross_cash_distribution_total_return": "total_return",
}
_MEASURES = ("max_drawdown", "turnover", "fees", "slippage")
_METHODS = {"inverse_volatility", "erc"}


def _numeric(value):
    try:
        return value if type(value) in (int, float) and isfinite(value) else None
    except OverflowError:
        return None


def _periods(sessions, digits):
    periods = []
    for label, indices in groupby(range(len(sessions)), lambda i: sessions[i][:digits]):
        rows = list(indices)
        periods.append((label, rows[0], rows[-1]))
    return periods


def _nav(account, sessions):
    curve = account.get("equity_curve")
    if not isinstance(curve, list) or not curve:
        return None, "nav_not_recorded"
    marks = {}
    for point in curve:
        if point["date"] in marks:
            return None, "duplicate_nav_session"
        marks[point["date"]] = _numeric(point.get("nav"))
    if marks.keys() - set(sessions):
        return None, "nav_outside_scoring_interval"
    return [marks.get(day) for day in sessions], None


def _period_return(nav, initial, start, end, unavailable):
    if unavailable is not None:
        return {"return": None, "reason": unavailable}
    base = initial if start == 0 else nav[start - 1]
    if base is None or any(value is None for value in nav[start:end + 1]):
        return {"return": None, "reason": "missing_nav_in_period"}
    if base <= 0 or any(value < 0 for value in nav[start:end + 1]):
        return {"return": None, "reason": "invalid_nav_in_period"}
    result = _numeric(nav[end] / base - 1)
    return {"return": result, "reason": "invalid_period_return" if result is None else None}


def _account(account, sessions, annual, months, basis, initial):
    field = _RETURN_FIELDS.get(basis)
    nav, unavailable = _nav(account, sessions)
    if not account["settled"]:
        unavailable = "account_not_settled"
    elif field is None:
        unavailable = "return_basis_not_verified"
    elif initial is None or initial <= 0:
        unavailable = "initial_nav_not_recorded"
    elif _numeric(account["metrics"].get(field)) is None:
        unavailable = "recorded_return_unavailable"
    variant = account.get("variant")
    ratios = {
        width: [
            {"start": sessions[end + 1 - width], "through": sessions[end],
             **_period_return(nav, initial, end + 1 - width, end, unavailable)}
            for _, _, end in months if end + 1 >= width
        ]
        for width in _WINDOWS
    }
    return {
        "variant": variant if isinstance(variant, str) else None,
        "unavailable_reason": unavailable,
        "annual": [
            {"year": year, "start": sessions[start], "through": sessions[end],
             # Interior means bounded on both sides by the recorded calendar,
             # not proof of every exchange session in a calendar year.
             "coverage": "interior_span" if start > 0 and end < len(sessions) - 1 else "edge_year",
             **_period_return(nav, initial, start, end, unavailable)}
            for year, start, end in annual
        ],
        "rolling": [
            {"window_sessions": width, "observations": ratios[width],
             "reason": "insufficient_scoring_sessions" if not ratios[width] else None}
            for width in _WINDOWS
        ],
    }


def _configuration(source):
    parameters, identity = source["parameters"], source.get("package", {})
    template, window, frequency = (parameters.get(key) for key in ("template", "window", "frequency"))
    if template not in _METHODS or type(window) is not int or window not in _WINDOWS or frequency not in _FREQUENCIES:
        return None, "outside_recorded_grid"
    plugin = identity.get("plugin_id")
    try:
        code = sha256_text(identity.get("dependencies_hash"), "ETF strategy implementation")
    except ValueError:
        return None, "missing_code_identity"
    if not isinstance(plugin, str) or not plugin:
        return None, "missing_code_identity"
    return {
        "strategy_id": source["strategy_id"], "template": template, "plugin_id": plugin,
        "dependencies_hash": code, "fixed_parameters": {
            key: value for key, value in parameters.items() if key not in ("template", "window", "frequency")
        },
    }, (window, frequency)


def _assess_cell(rows, basis):
    names = [row["run_name"] for row in rows]
    if len(rows) != 1:
        return {"runs": names, "status": "multiple" if names else "not_recorded", "outcomes": None}
    (row,) = rows
    source = row.get("candidate", {}).get("metrics", {})
    key = _RETURN_FIELDS.get(basis)
    return {
        "runs": names, "status": row["status"],
        "outcomes": {
            "return": _numeric(source.get(key)), **{metric: _numeric(source.get(metric)) for metric in _MEASURES},
        } if row["status"] == "completed" and key is not None else None,
    }


def _neighborhood(rows, basis):
    cells = {
        (window, freq): {"window": window, "frequency": freq, **_assess_cell(rows.get((window, freq), []), basis)}
        for window in _WINDOWS for freq in _FREQUENCIES
    }
    pairs = [
        ((left, freq), (right, freq)) for freq in _FREQUENCIES for left, right in pairwise(_WINDOWS)
    ] + [((window, _FREQUENCIES[0]), (window, _FREQUENCIES[1])) for window in _WINDOWS]
    edges = []
    for left, right in pairs:
        a, b = cells[left], cells[right]
        values = {}
        for measure in ("return", *_MEASURES):
            x, y = (item["outcomes"].get(measure) if item["outcomes"] is not None else None for item in (a, b))
            values[measure] = _numeric(y - x) if x is not None and y is not None else None
        edges.append({
            "from": {"window": left[0], "frequency": left[1], "status": a["status"]},
            "to": {"window": right[0], "frequency": right[1], "status": b["status"]},
            "to_minus_from": values,
        })
    return {"cells": list(cells.values()), "adjacent_pairs": edges}


def _scoring(receipt):
    all_sessions = receipt["dev_calendar"]
    if (all_sessions != sorted(set(all_sessions))
            or any(date.fromisoformat(day).isoformat() != day for day in all_sessions)):
        raise ValueError("Invalid ETF scoring calendar")
    return all_sessions[all_sessions.index(receipt["score_start"]):]


def describe_trial(summary, receipt):
    """Keep only the derived view, not every full ledger in memory."""
    row = {"run_name": summary["run_name"], "status": summary["status"]}
    if "reason" in summary:
        row["reason"] = summary["reason"]
    if summary["status"] != "failed":
        days = _scoring(receipt)
        annual, months = _periods(days, 4), _periods(days, 7)
        basis = receipt.get("execution_policy", {}).get("return_basis")
        initial = _numeric(receipt["options"].get("initial_cash"))
        row["accounts"] = {
            role: _account(receipt[role], days, annual, months, basis, initial) for role in _ROLES
        }
    definition, configuration = _configuration(receipt)
    return row, definition, configuration


def describe(comparison, observations):
    """Describe verified cohorts; no writes, strategy ranking, or new inputs."""
    sessions = _scoring(comparison)
    basis = comparison.get("execution_policy", {}).get("return_basis")
    grouped, ungrouped, results = {}, [], []
    for summary, (row, definition, configuration) in zip(comparison["trials"], observations, strict=True):
        results.append(row)
        if definition is None:
            ungrouped.append({"run_name": summary["run_name"], "reason": configuration})
        else:
            _, by_cell = grouped.setdefault(canonical_json(definition), (definition, defaultdict(list)))
            by_cell[configuration].append(summary)
    return {
        "scope": comparison["scope"], "data_kind": comparison["data_kind"],
        "return_basis": basis if basis in _RETURN_FIELDS else None,
        "scoring": {"start": sessions[0], "through": sessions[-1], "sessions": len(sessions),
                    "compute_only_warmup_sessions": len(comparison["warmup"])},
        "configured_window_sessions": list(_WINDOWS),
        "configured_frequencies": list(_FREQUENCIES),
        "rolling_anchors": "last_scored_session_in_each_month",
        "warmup_policy": "compute_only_never_in_period_returns",
        "period_baseline": "previous_scored_close_or_initial_cash_at_start",
        "annual_grouping": "calendar_year_within_recorded_scoring_interval_not_annualized",
        "interpretation": "recorded_in_sample_diagnostics_not_strategy_selection",
        "observed_trials": results,
        "families": [{"definition": definition, **_neighborhood(cells, basis)} for definition, cells in grouped.values()],
        "ungrouped": ungrouped,
    }
