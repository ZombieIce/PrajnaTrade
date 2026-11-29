"""Read-only, multi-release operator overview."""

import itertools
import json
import math
from pathlib import Path
from typing import Any

from prajnatrade import operator_report, shadow
from prajnatrade.report_io import write_text_atomic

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


def _comparison_basis(report: dict[str, Any]) -> dict[str, Any]:
    run, baseline = _discovery_runs(report)
    execution = report.get("execution") or {}
    return {
        "scope": report.get("scope"),
        "snapshot_id": run.get("snapshot_id"),
        "partition_content_hash": run.get("partition_content_hash"),
        "interval": [run.get("start_date"), run.get("end_date")],
        "costs": {
            "initial_cash": execution.get("initial_cash"),
            "transaction_cost_bps": execution.get("transaction_cost_bps"),
            "slippage_bps": execution.get("slippage_bps"),
        },
        "execution_rules": execution.get("execution_rules"),
        "baseline_interval": [
            baseline.get("start_date") if isinstance(baseline, dict) else None,
            baseline.get("end_date") if isinstance(baseline, dict) else None,
        ],
    }


def _discovery_runs(report: dict[str, Any]) -> tuple[dict, dict | None]:
    discovery = report["discovery"]
    if "candidate" in discovery:
        return discovery["candidate"] or {}, discovery.get("baseline")
    run = discovery["discovery"]
    return run, (run.get("baseline_comparison") or {}).get("baseline")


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
    return {key: metrics.get(key) for key in _DISCOVERY_METRICS}


def _difference(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, float] | None:
    if left is None or right is None:
        return None
    differences: dict[str, float] = {}
    for key in _DISCOVERY_METRICS:
        first, second = left.get(key), right.get(key)
        if (
            isinstance(first, bool)
            or isinstance(second, bool)
            or not isinstance(first, (int, float))
            or not isinstance(second, (int, float))
            or not math.isfinite(first)
            or not math.isfinite(second)
        ):
            continue
        differences[key] = float(first) - float(second)
    return differences


def compare_discovery(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare selected candidate records only when their frozen basis matches."""
    entries = []
    for left, right in itertools.combinations(reports, 2):
        left_id, right_id = left["release"]["release_id"], right["release"]["release_id"]
        left_run, left_base = _discovery_runs(left)
        right_run, right_base = _discovery_runs(right)
        reason = _mismatch(_comparison_basis(left), _comparison_basis(right))
        left_candidate = _run_summary(left_run)
        right_candidate = _run_summary(right_run)
        left_baseline = _run_summary(left_base)
        right_baseline = _run_summary(right_base)
        entries.append({
            "versions": [left_id, right_id],
            "comparable": reason is None,
            "reason": reason,
            "basis": _comparison_basis(left) if reason is None else None,
            "costs": {
                left_id: _comparison_basis(left)["costs"],
                right_id: _comparison_basis(right)["costs"],
            },
            "per_version": {
                left_id: {"candidate": left_candidate, "baseline": left_baseline},
                right_id: {"candidate": right_candidate, "baseline": right_baseline},
            },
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


def assemble_overview(
    reports: list[dict[str, Any]], shadow_comparison: dict[str, Any]
) -> dict[str, Any]:
    """Assemble deterministic overview data from independently verified reports."""
    ordered = sorted(reports, key=lambda report: report["release"]["release_id"])
    return {
        "schema_version": 1,
        "kind": "operator_multi_release_overview",
        "scope": sorted({report.get("scope", "unknown") for report in ordered}),
        "release_ids": [report["release"]["release_id"] for report in ordered],
        "discovery_comparisons": compare_discovery(ordered),
        "shadow_comparison": shadow_comparison,
        "releases": ordered,
    }


def _shadow_coverage(report: dict[str, Any]) -> dict[str, Any]:
    details = report.get("overview_shadow", report["shadow"])
    days = details.get("days", [])
    return {
        "sessions": len(days),
        "first_committed_date": days[0]["date"] if days else None,
        "last_committed_date": days[-1]["date"] if days else None,
        "progress": details.get("progress"),
    }


def write_overview(
    project: str | Path,
    store: str | Path,
    ledger: str | Path,
    data: str | Path,
    release_ids: str | list[str] | tuple[str, ...],
    output: str | Path,
    *,
    html: str | Path | None = None,
) -> dict[str, Any]:
    """Write a deterministic, self-contained view of the selected releases."""
    if isinstance(release_ids, str):
        requested = [item.strip() for item in release_ids.split(",")]
    else:
        requested = [item.strip() for item in release_ids if isinstance(item, str)]
    if not requested or any(not item for item in requested):
        raise ValueError("An overview needs at least one release ID.")
    if len(set(requested)) != len(requested):
        raise ValueError("Each selected release may be requested only once.")

    project_path, store_path, ledger_path, data_path = map(
        Path, (project, store, ledger, data)
    )
    inputs = [project_path, store_path, ledger_path, data_path]
    destinations = [Path(output)] + ([Path(html)] if html is not None else [])
    for destination in destinations:
        operator_report.validate_destinations(destination, inputs)
    if len({destination.resolve() for destination in destinations}) != len(destinations):
        raise ValueError("Overview outputs must be distinct.")

    histories = operator_report.read_ledger_batch(ledger_path, requested)
    reports = [
        operator_report.build_report(
            project_path, store_path, ledger_path, release_id,
            ledger_history=histories[release_id], format_version="compact-v1",
            overview_details=True,
        )
        for release_id in requested
    ]
    coverage = {
        report["release"]["release_id"]: _shadow_coverage(report)
        for report in reports
    }
    committed = [
        release_id for release_id, item in coverage.items()
        if item["sessions"] or item["progress"] is not None
    ]
    if len(committed) >= 2:
        shadow_comparison = shadow.compare_histories(
            shadow.load_feed(data_path), committed, histories
        )
        shadow_comparison["requested_versions"] = sorted(coverage)
        shadow_comparison.setdefault("per_version", {}).update({
            release_id: {
                "release_id": release_id,
                "committed_coverage": item,
                "included": False,
                "reason": "NO_COMMITTED_COMPARISON_HISTORY",
            }
            for release_id, item in coverage.items()
            if release_id not in shadow_comparison["per_version"]
        })
    else:
        shadow_comparison = {
            "kind": "shadow_forward_comparison",
            "comparable": False,
            "reason": "INSUFFICIENT_TRACKING_HISTORY",
            "requested_versions": sorted(coverage),
            "common_interval": {"start": None, "end": None, "sessions": 0},
            "per_version": {
                release_id: {
                    "release_id": release_id,
                    "committed_coverage": item,
                    "included": False,
                    "reason": "NO_COMMITTED_COMPARISON_PARTNER",
                }
                for release_id, item in coverage.items()
            },
        }
    document = assemble_overview(reports, shadow_comparison)
    encoded = json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"
    destination = Path(output)
    write_text_atomic(destination, encoded)
    if html is not None:
        from prajnatrade.operator_html import render_overview_html

        html_path = Path(html)
        write_text_atomic(html_path, render_overview_html(document))
    return {
        "schema_version": 1,
        "status": "written",
        "kind": document["kind"],
        "release_ids": document["release_ids"],
        "output": str(destination),
        "html": str(html) if html is not None else None,
    }
