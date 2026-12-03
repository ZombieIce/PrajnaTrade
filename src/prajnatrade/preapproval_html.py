"""Offline presentation of pre-approval Discovery comparisons."""

import math

from prajnatrade.performance_html import audit_json, render_performance_html
from prajnatrade.report_html_components import derived, percent, table


def _number(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _decimal(value: object) -> str:
    return f"{value:.2f}" if _number(value) else "n/a"


def _excess(item: dict) -> str:
    delta = item.get("vs_baseline")
    if not isinstance(delta, dict):
        return "n/a"
    parts = []
    for metric in ("total_return", "max_drawdown", "sharpe", "turnover", "fees_paid"):
        value = delta.get(metric)
        if _number(value):
            formatted = (
                f"{value * 100:+.2f} pp"
                if metric in ("total_return", "max_drawdown", "turnover")
                else f"{value:+.2f}"
            )
            parts.append(f"{metric}: {formatted}")
    return "; ".join(parts) or "n/a"


def _label(group: dict) -> str:
    costs = group["costs"]
    start, end = group["basis"]["interval"]
    return (
        f"{costs.get('transaction_cost_bps'):g} bps fee / "
        f"{costs.get('slippage_bps'):g} bps slippage · "
        f"{start or 'n/a'}–{end or 'n/a'} · {group['group_id'][:8]}"
    )


def _group_audit(group: dict, by_id: dict[str, dict]) -> str:
    items = [by_id[identifier] for identifier in group["experiment_ids"]]
    metric_rows = []
    for item in items:
        candidate = item["candidate"] or {}
        metrics = candidate.get("metrics") or {}
        annual, calmar = derived(metrics, candidate.get("equity_curve") or [])
        metric_rows.append([
            item["experiment_id"], item["strategy"]["family"],
            percent(metrics.get("total_return")), percent(annual),
            percent(metrics.get("max_drawdown")), _decimal(calmar),
            _decimal(metrics.get("sharpe")), percent(metrics.get("turnover")),
            _decimal(metrics.get("fees_paid")), item["baseline_status"], _excess(item),
        ])
    rank_metrics = ("total_return", "abs_max_drawdown", "sharpe", "excess_total_return")
    rank_maps = {
        metric: {row["experiment_id"]: row for row in group["rankings"][metric]["rows"]}
        for metric in rank_metrics
    }

    def rank(identifier: str, metric: str) -> str:
        row = rank_maps[metric].get(identifier)
        if row is None:
            return "n/a"
        return f"{row['rank']}{' (tie)' if row['tied'] else ''}"

    rank_rows = [
        [item["experiment_id"], *[rank(item["experiment_id"], metric) for metric in rank_metrics]]
        for item in items
    ]
    return "".join([
        "<h3>Official metrics and derived display metrics</h3>",
        table([
            "Experiment", "Strategy", "total_return", "Annualized Return (derived)",
            "max_drawdown", "Calmar Ratio (derived)", "sharpe", "turnover",
            "fees_paid", "Baseline status", "vs_baseline (same cost)",
        ], metric_rows),
        "<h3>Within-group objective ranks</h3>",
        table(["Experiment", "Return", "|Drawdown|", "Sharpe", "Excess return"], rank_rows),
    ])


def _validation_value(value: object) -> str:
    if not _number(value):
        return "n/a"
    if isinstance(value, int):
        return str(value)
    return f"{value:.2f}"


def _validation_percent_pair(metrics: dict, field: str) -> str:
    candidate = metrics.get("candidate") or {}
    benchmark = metrics.get("benchmark") or {}
    return f"{percent(candidate.get(field))} / {percent(benchmark.get(field))}"


def _validation_decimal_pair(metrics: dict, field: str) -> str:
    candidate = metrics.get("candidate") or {}
    benchmark = metrics.get("benchmark") or {}
    return f"{_validation_value(candidate.get(field))} / {_validation_value(benchmark.get(field))}"


def _validation_panel(comparison: dict) -> str:
    round_info = comparison["round"]
    usage = round_info["usage"]
    reuse = round_info["reuse_disclosure"]
    interval = round_info.get("validation_interval")
    interval_text = (
        f"{interval.get('start') or 'n/a'}–{interval.get('end') or 'n/a'}"
        if isinstance(interval, dict)
        else "n/a"
    )
    round_row = [
        [
            round_info["round_id"],
            round_info["campaign_id"],
            interval_text,
            (
                f"automatic {usage['automatic_used']} / manual {usage['manual_used']} / "
                f"total {usage['total_used']} (limit {usage['auto_limit'] if usage['auto_limit'] is not None else 'n/a'})"
            ),
            reuse["previous_round_count"],
            reuse["feedback_reference_count"],
        ]
    ]
    rows = []
    for item in comparison["experiments"]:
        metrics = item.get("metrics") or {}
        derived_values = item.get("derived_reference") or {}
        annualized = derived_values.get("annualized_return") or {}
        calmar = derived_values.get("calmar_ratio") or {}
        candidate = metrics.get("candidate") or {}
        benchmark = metrics.get("benchmark") or {}
        excess = metrics.get("excess_total_return_pp")
        excess_text = f"{excess:+.2f} pp" if _number(excess) else "n/a"
        fill_summary = (
            "candidate "
            f"{_validation_value(candidate.get('fills'))} / "
            f"{_validation_value(candidate.get('orders_partially_filled'))} / "
            f"{_validation_value(candidate.get('shortfall_lots'))}; benchmark "
            f"{_validation_value(benchmark.get('fills'))} / "
            f"{_validation_value(benchmark.get('orders_partially_filled'))} / "
            f"{_validation_value(benchmark.get('shortfall_lots'))}"
        )
        gap_summary = (
            f"{_validation_value(candidate.get('signal_gaps'))} / "
            f"{_validation_value(candidate.get('valuation_gaps'))}; "
            f"{_validation_value(benchmark.get('signal_gaps'))} / "
            f"{_validation_value(benchmark.get('valuation_gaps'))}"
        )
        conditions = (
            "; ".join(
                (
                    f"{condition.get('id')}: {condition.get('metric')} "
                    f"{condition.get('operator')} {condition.get('threshold')} / "
                    f"{condition.get('measured')} / {condition.get('result')}"
                )
                for condition in item.get("hard_conditions", [])
            )
            or "n/a"
        )
        revalidation = item.get("revalidation") or {}
        source = revalidation.get("evidence_source") or {}
        source_text = (
            f"{revalidation.get('status', 'n/a')}; "
            f"validation {revalidation.get('current_validation_id') or 'n/a'}; "
            f"revalidation {revalidation.get('revalidation_id') or 'n/a'}; "
            f"reason {revalidation.get('reason') or 'n/a'}; "
            f"snapshot {source.get('snapshot_id') or 'n/a'}"
        )
        state_detail = item.get("outcome") if item["status"] == "validated" else item.get("phase")
        rows.append(
            [
                item["experiment_id"],
                f"{item['status']} / {state_detail or 'n/a'}",
                item.get("validation_id") or "n/a",
                _validation_percent_pair(metrics, "total_return"),
                excess_text,
                _validation_percent_pair(metrics, "max_drawdown"),
                _validation_decimal_pair(metrics, "sharpe"),
                _validation_percent_pair(metrics, "turnover"),
                _validation_decimal_pair(metrics, "fees_paid"),
                fill_summary,
                gap_summary,
                (
                    f"{percent(annualized.get('candidate'))} / "
                    f"{percent(annualized.get('benchmark'))}"
                ),
                (
                    f"{_validation_value(calmar.get('candidate'))} / "
                    f"{_validation_value(calmar.get('benchmark'))}"
                ),
                conditions,
                source_text,
                item.get("message") or "",
            ]
        )
    return "".join(
        [
            "<section>",
            "<p>Existing read-only receipts only; no Validation is run, no quota is "
            "consumed, and no Validation daily curves are exported. No automatic "
            "candidate recommendation is made.</p>",
            "<h3>Round and allowance</h3>",
            table(
                [
                    "Round",
                    "Campaign",
                    "Trailing interval",
                    "Validation usage",
                    "Prior rounds",
                    "Feedback references",
                ],
                round_row,
            ),
            "<h3>Candidate vs benchmark</h3>",
            "<p>Annualized return and Calmar Ratio are derived reference metrics; "
            "n/a means the required complete evidence is unavailable. Paired values "
            "are candidate / same-interval benchmark.</p>",
            table(
                [
                    "Experiment",
                    "Status",
                    "Current validation_id",
                    "Net return",
                    "Excess return",
                    "Max drawdown",
                    "Sharpe",
                    "Turnover",
                    "Fees",
                    "Fills / partial / shortfall lots",
                    "Signal / valuation gaps",
                    "Annualized return (derived)",
                    "Calmar Ratio (derived)",
                    "Hard conditions (threshold / measured / result)",
                    "Revalidation source",
                    "Applicability",
                ],
                rows,
            ),
            "</section>",
        ]
    )


def _dashboard_groups(document: dict, charts: dict, by_id: dict, validated: set) -> tuple[list, list]:
    warnings = []
    panels = []
    for group in document["cost_groups"]:
        by_basis = {}
        for identifier in group["experiment_ids"]:
            evidence = charts[identifier]
            series = {**evidence["candidate"], "validated": identifier in validated}
            panel = by_basis.setdefault(evidence["basis"], {"candidates": [], "benchmark": None})
            panel["candidates"].append(series)
            if evidence["benchmark"]:
                panel["benchmark"] = evidence["benchmark"]
            item = by_id[identifier]
            if series["excluded"]:
                warnings.append(f"{identifier}: conflicting frozen Discovery evidence.")
            warnings.extend(f"{identifier}: {warning}" for warning in item["basis_warnings"])
            if any(point["normalized"] is None for point in series["points"]) and not series["excluded"]:
                warnings.append(f"{identifier}: incomplete valuation evidence.")
            if evidence["carried"]:
                warnings.append(f'{identifier}: carry-forward valuation on {evidence["carried"]} session(s).')
        for basis, panel in sorted(by_basis.items()):
            label, basis_id = _label(group), group["group_id"]
            if len(by_basis) > 1:
                label += f" · {basis[:8]}"
                basis_id += f"-{basis}"
            series = panel["candidates"]
            if panel["benchmark"]:
                series = [panel["benchmark"], *series]
            panels.append({
                "label": label, "basis_id": basis_id,
                "scope": group["basis"]["scope"], "interval": group["basis"]["interval"],
                "series": series,
            })
    return panels, warnings


def render_preapproval_html(document: dict, charts: dict) -> str:
    """Render Discovery charts and the allowed aggregate evidence from the comparison."""
    groups = document["cost_groups"]
    by_id = {item["experiment_id"]: item for item in document["experiments"]}
    labels = {group["group_id"]: _label(group) for group in groups}
    validation = document.get("validation_comparison")
    validated = {
        item["experiment_id"] for item in validation["experiments"] if item["status"] == "validated"
    } if validation else set()
    panels, warnings = _dashboard_groups(document, charts, by_id, validated)
    reversal_rows = []
    issue_rows = []
    for comparison in document["stress_comparisons"]:
        base = labels[comparison["base_cost_group_id"]]
        stress = labels[comparison["stress_cost_group_id"]]
        for reversal in comparison["ranking_reversals"]:
            reversal_rows.append([
                base, stress, reversal["metric"],
                ", ".join(reversal["base_order"] or []) or "n/a",
                ", ".join(reversal["stress_order"] or []) or "n/a",
                str(reversal["flipped"]).lower() if reversal["flipped"] is not None else "n/a",
                reversal["reason"] or "",
            ])
        for issue in comparison["pairing_issues"]:
            issue_rows.append([base, stress, issue["experiment_id"], issue["reason"]])
    excluded_rows = [
        [
            *(labels[identifier] for identifier in entry["cost_group_ids"]),
            entry["reason"], ", ".join(entry["mismatched_dimensions"]),
        ]
        for entry in document["excluded_cost_comparisons"]
    ]
    trust_rows = [
        [
            item["experiment_id"],
            "verified" if item["trust"]["campaign_evaluation_hash_verified"] else "not verified",
            "consistent" if item["trust"]["project_campaign_membership"] else "not verified",
            ", ".join(item["trust"]["cross_checked_records"]) or "not cross-checked",
        ]
        for item in document["experiments"]
    ]
    audit_sections = [
        (
            "Evidence trust",
            "<p>This comparison records Discovery evidence without an automated recommendation. "
            "Report-time hashes establish project-local frozen identity and configuration.</p>"
            + table(["Experiment", "Campaign evaluation hash verified", "Project/Campaign membership",
                     "Locked identity cross-check"], trust_rows),
        ),
        *[(f"Discovery metrics and ranks · {labels[group['group_id']]}", _group_audit(group, by_id))
          for group in groups],
        ("Ranking reversals", table(
            ["Base cost", "Stress cost", "Metric", "Base order", "Stress order",
             "Flipped", "Unavailable reason"], reversal_rows,
        )),
        ("Strict pairing disclosures", table(
            ["Base cost", "Stress cost", "Experiment", "Reason"], issue_rows,
        )),
        ("Excluded group comparisons", table(
            ["Cost group", "Cost group", "Reason", "Differing basis"], excluded_rows,
        )),
    ]
    audit_sections.extend(
        (f"Experiment {identifier} · Signal-pause audit", audit_json(evidence["signal_pauses"]))
        for identifier, evidence in charts.items()
    )
    if validation is not None:
        audit_sections.append(("Validation comparison", _validation_panel(validation)))
    return render_performance_html(
        "Pre-approval Discovery comparison",
        [{
            "label": "Selected experiments", "stage": "Discovery",
            "status": f"{len(by_id)} succeeded", "groups": panels,
        }],
        warnings=warnings,
        audit_sections=audit_sections,
    )
