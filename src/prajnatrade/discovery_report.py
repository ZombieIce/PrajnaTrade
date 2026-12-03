"""Read the project's committed Discovery attempts for its offline report."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from prajnatrade.discovery_compare import assess_discovery
from prajnatrade.discovery_summary import summarize_signal_pauses
from prajnatrade.performance_html import audit_json, performance_series, render_performance_html
from prajnatrade.report_io import refresh_report


def _fingerprint(value: object) -> str:
    content = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _campaign(connection: sqlite3.Connection, campaign_id: str) -> tuple[dict, dict, tuple[str, ...]]:
    row = connection.execute(
        "SELECT snapshot, snapshot_hash, evaluation_json, evaluation_hash, baseline_json "
        "FROM campaigns WHERE campaign_id = ?", (campaign_id,),
    ).fetchone()
    evaluation = json.loads(row["evaluation_json"])
    if _fingerprint(evaluation) != row["evaluation_hash"]:
        raise ValueError("Frozen Campaign evaluation fingerprint differs.")
    snapshot = bytes(row["snapshot"])
    if hashlib.sha256(snapshot).hexdigest() != row["snapshot_hash"]:
        raise ValueError("Frozen Campaign snapshot fingerprint differs.")
    baseline = json.loads(row["baseline_json"])
    sessions = tuple(item["date"] for item in json.loads(snapshot)["calendar"])
    return evaluation, baseline, sessions


def _add_attempt(
    row: sqlite3.Row,
    campaign: tuple[dict, dict, tuple[str, ...]],
    groups: dict[str, dict],
    warnings: list[str],
    audits: list[tuple[str, str]],
) -> str:
    evaluation, baseline, calendar = campaign
    identifier = row["experiment_id"]
    label = f'{row["submission_id"]} ({identifier})'
    candidate = {}
    start, end = baseline["start_date"], baseline["end_date"]
    sessions = [day for day in calendar if start <= day <= end]
    cost = evaluation["transaction_cost_bps"]
    slippage = evaluation["slippage_bps"]
    costs = {
        key: evaluation.get(key)
        for key in ("initial_cash", "transaction_cost_bps", "slippage_bps")
    }
    scope = evaluation.get("data_kind")
    benchmark = baseline.get("dividend_baseline") or evaluation.get("dividend_baseline") or {}
    benchmark_name = benchmark.get("name") or baseline.get("name") or "Equal-weight benchmark"
    basis_id = _fingerprint({
        "snapshot": row["snapshot_hash"],
        "scope": scope,
        "snapshot_id": evaluation.get("snapshot_id"),
        "partition_content_hash": evaluation.get("partition_content_hash"),
        "interval": [start, end],
        "calendar": sessions,
        "costs": costs,
        "execution_rules": evaluation.get("execution_rules"),
        "valuation_policy": evaluation.get("valuation_policy"),
        "decision_policy": evaluation.get("decision_policy"),
        "history_policy": evaluation.get("history_policy"),
        "benchmark": baseline,
        "benchmark_identity": benchmark,
    })
    status = row["status"]
    if status == "succeeded":
        result = json.loads(row["result_json"])
        candidate = result["discovery"]
        assessment = assess_discovery({
            "subject_id": identifier,
            "candidate": candidate,
            "baseline": baseline,
            "scope": scope,
            "snapshot_id": evaluation.get("snapshot_id"),
            "partition_content_hash": evaluation.get("partition_content_hash"),
            "interval": [start, end],
            "calendar": sessions,
            "costs": costs,
            "execution_rules": evaluation.get("execution_rules"),
        })
        fingerprints = result.get("fingerprints") or {}
        embedded = (candidate.get("baseline_comparison") or {}).get("baseline")
        if (
            assessment["baseline_status"] == "conflict"
            or fingerprints.get("snapshot") != row["snapshot_hash"]
            or fingerprints.get("evaluation") != row["evaluation_hash"]
            or fingerprints.get("partition") != evaluation.get("partition_content_hash")
            or result.get("data_kind") != scope
            or (
                baseline.get("dividend_baseline")
                and evaluation.get("dividend_baseline")
                and baseline["dividend_baseline"] != evaluation["dividend_baseline"]
            )
            or (embedded is not None and embedded != baseline)
        ):
            warnings.append(f"{label}: conflicting frozen Discovery evidence.")
            status = "basis conflict"
            candidate = {}
        else:
            warnings.extend(f"{label}: {message}" for message in assessment["basis_warnings"])
            audits.append((f"{label} · Signal-pause audit", audit_json({
                "candidate": summarize_signal_pauses(candidate),
                "benchmark": summarize_signal_pauses(baseline),
            })))
    else:
        error = json.loads(row["error_json"]) if row["error_json"] else {}
        warnings.append(f'{label}: Discovery {status} ({error.get("code", "no result")}).')

    if basis_id not in groups:
        groups[basis_id] = {
            "basis_id": basis_id,
            "label": f"{cost:g} bps fee / {slippage:g} bps slippage",
            "scope": scope,
            "interval": [start, end],
            "series": [performance_series(
                benchmark_name, baseline.get("equity_curve") or (),
                initial_cash=costs["initial_cash"], metrics=baseline.get("metrics"),
                sessions=sessions, role="benchmark", series_id=f"{basis_id}-benchmark",
            )],
        }
    series = performance_series(
        label, candidate.get("equity_curve") or (), initial_cash=costs["initial_cash"],
        metrics=candidate.get("metrics"), sessions=sessions if candidate else (),
        series_id=identifier, status=status,
    )
    series["comparable"] = bool(candidate and assessment["strict_ranking_eligible"])
    if candidate:
        gaps = [day["date"] for day in series["points"] if day["normalized"] is None]
        if gaps:
            warnings.append(f"{label}: incomplete valuation on {len(gaps)} session(s).")
        if carried := (candidate.get("valuation_summary") or {}).get("carried_forward_sessions"):
            warnings.append(f"{label}: carry-forward valuation on {carried} session(s).")
    groups[basis_id]["series"].append(series)
    return status


def build_discovery_report(project: Path) -> dict:
    """Project a consistent SQLite snapshot, allowing concurrent CLI commits."""
    database = (project / ".prajnatrade" / "project.sqlite").resolve()
    if not database.is_relative_to(project.resolve()):
        raise ValueError("The Discovery database must be inside the project.")
    groups: dict[str, dict] = {}
    warnings: list[str] = []
    statuses: list[str] = []
    audits: list[tuple[str, str]] = []
    # SQLite coordinates this ordinary read transaction with experiment writes.
    # The stricter export reader rejects active writers instead of waiting.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=30)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        campaigns: dict[str, tuple[dict, dict, tuple[str, ...]]] = {}
        for row in connection.execute(
            "SELECT e.experiment_id, e.submission_id, e.campaign_id, e.status, "
            "e.result_json, e.error_json, c.snapshot_hash, c.evaluation_hash "
            "FROM experiments AS e JOIN campaigns AS c USING (campaign_id) "
            "WHERE e.status IN ('succeeded', 'failed', 'aborted') "
            "AND (e.result_json IS NOT NULL OR e.error_json IS NOT NULL) "
            "ORDER BY e.submission_id, e.experiment_id"
        ):
            campaign_id = row["campaign_id"]
            if campaign_id not in campaigns:
                campaigns[campaign_id] = _campaign(connection, campaign_id)
            statuses.append(_add_attempt(row, campaigns[campaign_id], groups, warnings, audits))

    ordered = sorted(groups.values(), key=lambda group: (group["label"], group["basis_id"]))
    label_counts = Counter(group["label"] for group in ordered)
    for group in ordered:
        if label_counts[group["label"]] > 1:
            group["label"] += f' · {group["basis_id"][:8]}'
    scopes = sorted({group["scope"] for group in ordered if group["scope"]})
    return {
        "title": "Discovery performance report",
        "sections": [{
            "label": "Committed experiments", "stage": "Discovery", "scope": ", ".join(scopes),
            "status": (
                f"{statuses.count('succeeded')} succeeded · "
                f"{len(statuses) - statuses.count('succeeded')} flagged"
            ),
            "interval": (
                [min(group["interval"][0] for group in ordered),
                 max(group["interval"][1] for group in ordered)] if ordered else [None, None]
            ),
            "groups": ordered,
        }],
        "warnings": warnings,
        "audit_sections": audits,
    }


def render_discovery_report(project: Path) -> str:
    """Render the project's fixed Discovery report from committed receipts."""
    return render_performance_html(**build_discovery_report(project))


def refresh_discovery_report(project: Path) -> None:
    """Refresh the fixed project artifact after a Discovery commit."""
    refresh_report(project / "reports" / "discovery_report.html", lambda: render_discovery_report(project))
