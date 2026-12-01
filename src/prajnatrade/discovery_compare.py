"""Comparison of recorded Discovery subjects and their same-cost baselines."""

import itertools
import math
from datetime import date
from typing import Any

from prajnatrade.discovery_projection import discovery_runs

_DISCOVERY_METRICS = (
    "total_return",
    "ending_equity",
    "max_drawdown",
    "fees_paid",
    "slippage_paid",
    "sessions",
    "valued_sessions",
    "valuation_gaps",
)
_EXTRA_METRICS = ("sharpe", "turnover")
_RANKING_METRICS = ("total_return", "ending_equity", "max_drawdown", *_EXTRA_METRICS)


def _finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _valid_cost(key: str, value: object) -> bool:
    if not _finite_number(value):
        return False
    if key == "initial_cash":
        return value > 0
    return 0 <= value < 10_000


def _subject_id(subject: dict[str, Any]) -> str:
    release = subject.get("release")
    release = release if isinstance(release, dict) else {}
    discovery = subject.get("discovery")
    discovery = discovery if isinstance(discovery, dict) else {}
    identifier = (
        subject.get("subject_id")
        or subject.get("release_id")
        or release.get("release_id")
        or subject.get("experiment_id")
        or discovery.get("experiment_id")
    )
    if not isinstance(identifier, str) or not identifier.strip():
        raise ValueError("A Discovery subject needs a non-empty subject ID.")
    return identifier


def _runs(subject: dict[str, Any]) -> tuple[Any, Any]:
    discovery = subject.get("discovery")
    if "candidate" in subject:
        container = subject
    elif isinstance(discovery, dict) and ("candidate" in discovery or "discovery" in discovery):
        container = discovery
    else:
        container = subject
    if "candidate" not in container:
        run = container.get("discovery")
        if run is None:
            return {}, None
        if not isinstance(run, dict):
            return run, None
        comparison = run.get("baseline_comparison")
        if comparison is not None and not isinstance(comparison, dict):
            return run, comparison
    return discovery_runs(container)


def _frozen_interval(subject: dict[str, Any]) -> list[Any]:
    interval = subject.get("interval")
    if isinstance(interval, dict):
        return [
            interval.get("start_date", interval.get("start")),
            interval.get("end_date", interval.get("end")),
        ]
    if isinstance(interval, (list, tuple)) and len(interval) == 2:
        return list(interval)
    return [None, None]


def _comparison_basis(subject: dict[str, Any]) -> dict[str, Any]:
    run, baseline = _runs(subject)
    run = run if isinstance(run, dict) else {}
    execution = subject.get("execution") or {}
    execution = execution if isinstance(execution, dict) else {}
    costs = subject.get("costs") or execution
    costs = costs if isinstance(costs, dict) else {}
    interval = _frozen_interval(subject)
    return {
        "scope": subject.get("scope") or subject.get("data_kind"),
        "snapshot_id": run.get("snapshot_id", subject.get("snapshot_id")),
        "partition_content_hash": run.get(
            "partition_content_hash", subject.get("partition_content_hash")
        ),
        "interval": [
            run.get("start_date", interval[0]),
            run.get("end_date", interval[1]),
        ],
        "costs": {
            "initial_cash": costs.get("initial_cash"),
            "transaction_cost_bps": costs.get("transaction_cost_bps"),
            "slippage_bps": costs.get("slippage_bps"),
        },
        "execution_rules": subject.get("execution_rules", execution.get("execution_rules")),
        "baseline_interval": [
            baseline.get("start_date") if isinstance(baseline, dict) else None,
            baseline.get("end_date") if isinstance(baseline, dict) else None,
        ],
    }


def _mismatch(left: dict[str, Any], right: dict[str, Any]) -> str | None:
    if (
        not left["snapshot_id"]
        or not left["partition_content_hash"]
        or not left["interval"][0]
        or not left["interval"][1]
        or not left["costs"]["initial_cash"]
        or left["costs"]["transaction_cost_bps"] is None
        or left["costs"]["slippage_bps"] is None
        or left["execution_rules"] is None
        or not right["snapshot_id"]
        or not right["partition_content_hash"]
        or not right["interval"][0]
        or not right["interval"][1]
        or not right["costs"]["initial_cash"]
        or right["costs"]["transaction_cost_bps"] is None
        or right["costs"]["slippage_bps"] is None
        or right["execution_rules"] is None
    ):
        return "DISCOVERY_BASIS_UNAVAILABLE"
    if left["scope"] != right["scope"]:
        return "DATA_SCOPE_MISMATCH"
    if left["snapshot_id"] != right["snapshot_id"]:
        return "SNAPSHOT_MISMATCH"
    if left["partition_content_hash"] != right["partition_content_hash"]:
        return "PARTITION_MISMATCH"
    if left["interval"] != right["interval"]:
        return "SCORING_INTERVAL_MISMATCH"
    if left["costs"] != right["costs"]:
        return "COST_MISMATCH"
    if left["execution_rules"] != right["execution_rules"]:
        return "EXECUTION_RULE_MISMATCH"
    if left["baseline_interval"] != left["interval"] or right["baseline_interval"] != right["interval"]:
        return "BASELINE_MISMATCH"
    return None


def _run_summary(run: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(run, dict):
        return None
    metrics = run.get("metrics")
    if not isinstance(metrics, dict):
        return None
    return {
        **{key: metrics.get(key) for key in _DISCOVERY_METRICS},
        **{key: metrics[key] for key in _EXTRA_METRICS if key in metrics},
    }


def _difference(
    left: dict[str, Any] | None,
    right: dict[str, Any] | None,
    *,
    metrics: tuple[str, ...] = _DISCOVERY_METRICS,
) -> dict[str, float] | None:
    if left is None or right is None:
        return None
    differences: dict[str, float] = {}
    for key in metrics:
        first, second = left.get(key), right.get(key)
        if not _finite_number(first) or not _finite_number(second):
            continue
        delta = float(first) - float(second)
        if math.isfinite(delta):
            differences[key] = delta
    return differences


def _is_date(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _calendar_dates(
    subject: dict[str, Any], basis: dict[str, Any],
) -> tuple[list[str] | None, bool]:
    calendar = subject.get("calendar")
    if calendar is None:
        return None, False
    if isinstance(calendar, dict):
        data_kind = calendar.get("data_kind")
        expected = subject.get("data_kind")
        if expected is None and basis["scope"] in ("synthetic", "real"):
            expected = basis["scope"]
        if data_kind is not None and expected is not None and data_kind != expected:
            return None, True
        calendar = calendar.get("sessions")
    if not isinstance(calendar, list) or not calendar:
        return None, True
    dates = [item.get("date") if isinstance(item, dict) else item for item in calendar]
    if not all(_is_date(day) for day in dates) or dates != sorted(set(dates)):
        return None, True
    if all(basis["interval"]):
        if not all(_is_date(day) for day in basis["interval"]):
            return None, True
        dates = [day for day in dates if basis["interval"][0] <= day <= basis["interval"][1]]
        if not dates or [dates[0], dates[-1]] != basis["interval"]:
            return None, True
    return dates, False


def _calendar_evidence(
    subject: dict[str, Any],
    run: object,
    baseline: object,
    basis: dict[str, Any],
) -> tuple[list[str] | None, bool, bool]:
    frozen, invalid = _calendar_dates(subject, basis)
    calendars = [frozen] if frozen is not None else []
    for item in (run, baseline):
        if not isinstance(item, dict):
            continue
        recorded, malformed = _calendar_dates(item, basis)
        invalid = invalid or malformed
        if recorded is not None:
            calendars.append(recorded)
    if calendars and any(days != calendars[0] for days in calendars[1:]):
        invalid = True
    return (calendars[0] if calendars else None), invalid, frozen is not None


def _recorded_object(
    parent: dict[str, Any], key: str, label: str, conflicts: list[str],
) -> dict[str, Any]:
    value = parent.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        conflicts.append(f"{label}.{key}")
        return {}
    return value


def _per_version(
    subject: dict[str, Any],
    run: Any,
    baseline: Any,
    basis: dict[str, Any],
) -> dict[str, Any]:
    unverified = []
    conflicts = []
    if not isinstance(run, dict):
        conflicts.append("candidate")
        run = {}
    if baseline is not None and not isinstance(baseline, dict):
        conflicts.append("baseline")
        baseline = None
    candidate_summary = _run_summary(run)
    baseline_summary = _run_summary(baseline)
    if not basis["scope"]:
        unverified.append("scope")
    for key in ("scope", "data_kind"):
        values = [
            item.get(key) for item in (subject, run, baseline)
            if isinstance(item, dict) and item.get(key) is not None
        ]
        if key == "data_kind" and basis["scope"] in ("synthetic", "real"):
            values.insert(0, basis["scope"])
        if values and any(value != values[0] for value in values[1:]):
            conflicts.append(key)
    for key in ("snapshot_id", "partition_content_hash"):
        if not run.get(key) or not isinstance(baseline, dict) or not baseline.get(key):
            unverified.append(key)
        values = [
            value for value in (
                subject.get(key), run.get(key),
                baseline.get(key) if isinstance(baseline, dict) else None,
            ) if value
        ]
        if values and any(value != values[0] for value in values[1:]):
            conflicts.append(key)
    recorded_cost_sources = []
    for label, item in (("subject", subject), ("candidate", run), ("baseline", baseline)):
        if not isinstance(item, dict):
            continue
        if label != "subject":
            _recorded_object(item, "metrics", label, conflicts)
        recorded_costs = _recorded_object(item, "costs", label, conflicts)
        execution = _recorded_object(item, "execution", label, conflicts)
        price_roles = _recorded_object(item, "price_roles", label, conflicts)
        execution_role = _recorded_object(price_roles, "execution", f"{label}.price_roles", conflicts)
        frozen_costs = _recorded_object(
            execution_role, "costs_frozen_at_run", f"{label}.price_roles.execution", conflicts,
        )
        recorded_cost_sources.append((item, recorded_costs, execution, frozen_costs))
    for key, frozen in basis["costs"].items():
        values = [frozen] if frozen is not None else []
        if frozen is None:
            unverified.append(f"costs.{key}")
        for item, recorded_costs, execution, frozen_costs in recorded_cost_sources:
            values.extend(
                value for value in (
                    item.get(key), recorded_costs.get(key), execution.get(key),
                    frozen_costs.get(key),
                ) if value is not None
            )
        if any(not _valid_cost(key, value) for value in values) or (
            values and any(value != values[0] for value in values[1:])
        ):
            conflicts.append(f"costs.{key}")
    rules = [
        value for value in (
            subject.get("execution_rules"),
            _recorded_object(subject, "execution", "subject", conflicts).get("execution_rules"),
            run.get("execution_rules"),
            baseline.get("execution_rules") if isinstance(baseline, dict) else None,
        ) if value is not None
    ]
    if not rules:
        unverified.append("execution_rules")
    elif any(value != rules[0] for value in rules[1:]):
        conflicts.append("execution_rules")
    calendar_dates, invalid_calendar, frozen_calendar = _calendar_evidence(
        subject, run, baseline, basis,
    )
    if invalid_calendar:
        conflicts.append("calendar")
    elif not frozen_calendar:
        unverified.append("calendar")
    valuation_dates = []
    for label, item in (("candidate", run), ("baseline", baseline)):
        if not isinstance(item, dict):
            unverified.append(f"{label}.valuation_dates")
            valuation_dates.append(None)
            continue
        curve = item.get("equity_curve")
        explicit_dates = item.get("valid_valuation_dates")
        if explicit_dates is not None and (
            not isinstance(explicit_dates, list)
            or not all(_is_date(day) for day in explicit_dates)
            or len(explicit_dates) != len(set(explicit_dates))
        ):
            conflicts.append(f"{label}.valuation_dates")
            explicit_dates = None
        if curve is not None:
            if (
                not isinstance(curve, list)
                or not curve
                or any(
                    not isinstance(point, dict)
                    or not _is_date(point.get("date"))
                    or "nav" not in point
                    or (
                        point["nav"] is not None
                        and (
                            not _finite_number(point["nav"])
                            or point["nav"] <= 0
                        )
                    )
                    for point in curve
                )
            ):
                conflicts.append(f"{label}.valuation_dates")
                valuation_dates.append(None)
                continue
            curve_dates = [point["date"] for point in curve]
            if curve_dates != sorted(set(curve_dates)):
                conflicts.append(f"{label}.valuation_dates")
            for index in (0, 1):
                boundary = basis["interval"][index]
                if boundary is not None and curve_dates[0 if index == 0 else -1] != boundary:
                    conflicts.append("interval")
            if calendar_dates is not None and curve_dates != calendar_dates:
                conflicts.append("calendar")
            dates = {
                point["date"] for point in curve if point["nav"] is not None
            }
            if isinstance(explicit_dates, list) and set(explicit_dates) != dates:
                conflicts.append(f"{label}.valuation_dates")
            valuation_dates.append(dates)
        elif isinstance(explicit_dates, list):
            valuation_dates.append(set(explicit_dates))
        else:
            unverified.append(f"{label}.valuation_dates")
            valuation_dates.append(None)
    if calendar_dates is not None and any(
        dates is not None and not dates <= set(calendar_dates) for dates in valuation_dates
    ):
        conflicts.append("calendar")
    start, end = basis["interval"]
    if any(
        (_is_date(start) and day < start) or (_is_date(end) and day > end)
        for dates in valuation_dates if dates is not None for day in dates
    ):
        conflicts.append("interval")
    for label, item, dates in zip(
        ("candidate", "baseline"), (run, baseline), valuation_dates, strict=True,
    ):
        if not isinstance(item, dict) or dates is None:
            continue
        metrics = _recorded_object(item, "metrics", label, conflicts)
        if basis["interval"][1] and basis["interval"][1] not in dates:
            for key in ("total_return", "ending_equity"):
                if metrics.get(key) is not None:
                    conflicts.append(f"{key} coverage")
        observed_curve = item.get("equity_curve")
        session_dates = calendar_dates
        if session_dates is None and observed_curve:
            session_dates = [point["date"] for point in observed_curve]
        if (
            session_dates is not None
            and metrics.get("sessions") is not None
            and metrics["sessions"] != len(session_dates)
        ):
            conflicts.append("sessions coverage")
        if (
            metrics.get("valued_sessions") is not None
            and metrics["valued_sessions"] != len(dates)
        ):
            conflicts.append("valued_sessions coverage")
        if (
            session_dates is not None
            and set(session_dates) - dates
            and metrics.get("max_drawdown") is not None
        ):
            conflicts.append("max_drawdown coverage")
        if (
            session_dates is not None
            and metrics.get("sharpe") is not None
            and sum(
                left in dates and right in dates
                for left, right in zip(session_dates, session_dates[1:], strict=False)
            ) < 2
        ):
            conflicts.append("sharpe coverage")
    # Sharpe uses adjacent returns; turnover uses traded notional and initial cash.
    sharpe_limited = False
    if (
        candidate_summary is not None
        and baseline_summary is not None
        and any(
            _finite_number(summary.get("sharpe"))
            for summary in (candidate_summary, baseline_summary)
        )
        and all(dates is not None for dates in valuation_dates)
    ):
        sessions = calendar_dates
        if sessions is None:
            curves = [item.get("equity_curve") for item in (run, baseline)]
            if all(isinstance(curve, list) and curve for curve in curves):
                curve_sessions = [[point["date"] for point in curve] for curve in curves]
                if curve_sessions[0] == curve_sessions[1]:
                    sessions = curve_sessions[0]
        if sessions is None:
            sharpe_limited = valuation_dates[0] != valuation_dates[1]
        else:
            windows = [
                {
                    (left, right)
                    for left, right in zip(sessions, sessions[1:], strict=False)
                    if left in dates and right in dates
                }
                for dates in valuation_dates
            ]
            sharpe_limited = windows[0] != windows[1]
        if sharpe_limited:
            unverified.append("sharpe coverage")
    if not all(basis["interval"]) or not all(basis["baseline_interval"]):
        unverified.append("interval")

    frozen_interval = _frozen_interval(subject)
    if any(
        day is not None and not _is_date(day)
        for day in (*frozen_interval, *basis["interval"], *basis["baseline_interval"])
    ) or (
        all(_is_date(day) for day in basis["interval"])
        and basis["interval"][0] > basis["interval"][1]
    ):
        conflicts.append("interval")
    if any(
        values and any(value != values[0] for value in values[1:])
        for values in (
            [value for value in (frozen_interval[index], basis["interval"][index],
                                 basis["baseline_interval"][index]) if value is not None]
            for index in (0, 1)
        )
    ):
        conflicts.append("interval")
    conflicts = list(dict.fromkeys(conflicts))
    unverified = list(dict.fromkeys(unverified))
    status = "conflict" if conflicts else "limited_evidence" if unverified else "verified"
    excess = (
        _difference(
            candidate_summary, baseline_summary, metrics=_DISCOVERY_METRICS + _EXTRA_METRICS,
        )
        if (
            status != "conflict"
            and all(basis["interval"])
            and all(basis["baseline_interval"])
            and all(value is not None for value in basis["costs"].values())
            and basis["execution_rules"] is not None
        )
        else None
    )
    if excess is not None and sharpe_limited:
        excess.pop("sharpe", None)
    ranking_eligible = status == "verified" and any(
        metric in (excess or {}) for metric in _RANKING_METRICS
    )
    warnings = []
    if status == "limited_evidence":
        warnings.append(
            f"Unverified: {', '.join(unverified)}; strict ranking is not eligible."
        )
    elif status == "conflict":
        warnings.append(f"Conflicting candidate/baseline basis: {', '.join(conflicts)}.")
    elif not ranking_eligible:
        warnings.append("No comparable financial metric is available for strict ranking.")
    return {
        **({"subject_kind": subject["subject_kind"]} if subject.get("subject_kind") is not None else {}),
        "candidate": candidate_summary,
        "baseline": baseline_summary,
        "vs_baseline": excess,
        "baseline_status": status,
        "basis_warnings": warnings,
        "unverified_dimensions": unverified,
        "strict_ranking_eligible": ranking_eligible,
    }


def assess_discovery(subject: dict[str, Any]) -> dict[str, Any]:
    """Assess one subject's recorded candidate and same-cost baseline."""
    _subject_id(subject)
    run, baseline = _runs(subject)
    return _per_version(subject, run, baseline, _comparison_basis(subject))


def _copy_entry(entry: dict[str, Any]) -> dict[str, Any]:
    result = dict(entry)
    for key in ("candidate", "baseline", "vs_baseline"):
        if isinstance(entry[key], dict):
            result[key] = dict(entry[key])
    result["basis_warnings"] = list(entry["basis_warnings"])
    result["unverified_dimensions"] = list(entry["unverified_dimensions"])
    return result


def _copy_basis(basis: dict[str, Any]) -> dict[str, Any]:
    return {
        **basis,
        "interval": list(basis["interval"]),
        "baseline_interval": list(basis["baseline_interval"]),
        "costs": dict(basis["costs"]),
    }


def compare_discovery(subjects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare recorded Discovery subjects only when their frozen basis matches."""
    identifiers = [_subject_id(subject) for subject in subjects]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("Discovery subject IDs must be unique.")
    prepared = []
    for subject_id, subject in zip(identifiers, subjects, strict=True):
        run, baseline = _runs(subject)
        basis = _comparison_basis(subject)
        calendar, _, _ = _calendar_evidence(subject, run, baseline, basis)
        prepared.append((subject_id, basis, _per_version(subject, run, baseline, basis), calendar))

    entries = []
    for left, right in itertools.combinations(prepared, 2):
        left_id, left_basis, left_assessment, left_calendar = left
        right_id, right_basis, right_assessment, right_calendar = right
        reason = _mismatch(left_basis, right_basis)
        left_entry = _copy_entry(left_assessment)
        right_entry = _copy_entry(right_assessment)
        if reason is None and (
            left_entry["baseline_status"] == "conflict"
            or right_entry["baseline_status"] == "conflict"
        ):
            reason = "BASELINE_MISMATCH"
        if reason is None and left_calendar is not None and right_calendar is not None:
            if left_calendar != right_calendar:
                reason = "CALENDAR_MISMATCH"
        if reason == "COST_MISMATCH":
            for entry in (left_entry, right_entry):
                if entry["vs_baseline"] is not None:
                    entry["basis_warnings"].append(
                        "Costs differ across versions; excess is against this version's own baseline."
                    )
        if reason == "CALENDAR_MISMATCH":
            for entry in (left_entry, right_entry):
                if entry["vs_baseline"] is not None:
                    entry["basis_warnings"].append(
                        "Frozen calendars differ across versions; excess is against this version's own baseline."
                    )
        if left_entry["baseline_status"] == "conflict" and right_entry["vs_baseline"] is not None:
            right_entry["basis_warnings"].append(
                "The partner baseline conflicts; this excess is only for this version."
            )
        if right_entry["baseline_status"] == "conflict" and left_entry["vs_baseline"] is not None:
            left_entry["basis_warnings"].append(
                "The partner baseline conflicts; this excess is only for this version."
            )
        left_candidate, right_candidate = left_entry["candidate"], right_entry["candidate"]
        left_baseline, right_baseline = left_entry["baseline"], right_entry["baseline"]
        entries.append({
            "versions": [left_id, right_id],
            "comparable": reason is None,
            "reason": reason,
            "basis": _copy_basis(left_basis) if reason is None else None,
            "costs": {
                left_id: dict(left_basis["costs"]),
                right_id: dict(right_basis["costs"]),
            },
            "per_version": {left_id: left_entry, right_id: right_entry},
            "candidate_delta": (
                _difference(left_candidate, right_candidate) if reason is None else None
            ),
            "baseline_delta": (
                _difference(left_baseline, right_baseline) if reason is None else None
            ),
            "candidate_vs_baseline": (
                {
                    left_id: _difference(left_candidate, left_baseline),
                    right_id: _difference(right_candidate, right_baseline),
                }
                if reason is None else None
            ),
        })
    return entries
