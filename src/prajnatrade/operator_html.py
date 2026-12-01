"""Offline presentation of verified operator evidence."""

import html
import math

from prajnatrade.data import ETF_SYMBOLS
from prajnatrade.discovery_compare import assess_discovery
from prajnatrade.discovery_projection import discovery_runs
from prajnatrade.evaluation_report import _definition_list, _table
from prajnatrade.report_html_components import (
    STYLE,
    chart,
    daily_details,
    derived,
    details,
    drawdown_points,
    metric_comparison,
    percent,
    stats,
)


def _series(points: list[dict], label: str) -> str:
    series = [(label, points)]
    return chart(label, series) + daily_details(f"{label} daily values", series)


def _drawdown(points: list[dict], label: str) -> str:
    rows = drawdown_points(points)
    return (
        "<p>Drawdown is NAV / running peak - 1, starting at the first displayed session; "
        "after a valuation gap it is unavailable because the peak is unknown; "
        "non-positive NAV also makes it unavailable. "
        "This is a derived series, not an official full-period metric.</p>"
        + chart(f"{label} Drawdown", [(label, rows)], drawdown=True)
        + daily_details(f"{label} daily drawdown", [(label, rows)])
    )


def _overlay(label: str, series: list[tuple[str, list[dict]]]) -> str:
    drawdowns = [(name, drawdown_points(points)) for name, points in series]
    return (
        chart(f"{label} NAV", series)
        + chart(f"{label} Drawdown", drawdowns, drawdown=True)
        + "<p>Drawdown is derived from the displayed running peak; after a valuation gap "
          "it is unavailable because the peak is unknown.</p>"
        + daily_details(f"{label} daily NAV", series)
        + daily_details(f"{label} daily drawdown", drawdowns)
    )


def _summary_metrics(label: str, metrics: dict | None, points: list[dict]) -> list[tuple[str, str]]:
    metrics = metrics or {}
    annual, calmar = derived(metrics, points)
    sharpe = metrics.get("sharpe")
    return [
        (f"{label} return", percent(metrics.get("total_return"))),
        (f"{label} Sharpe", str(sharpe) if sharpe is not None else "n/a"),
        (f"{label} annualized (derived)", percent(annual)),
        (f"{label} Calmar (derived)", f"{calmar:.2f}" if calmar is not None else "n/a"),
        (f"{label} turnover", percent(metrics.get("turnover"))),
    ]


def _vs_baseline_text(entry: dict, comparison: dict, version_id: str) -> str:
    delta = entry.get("vs_baseline")
    if "vs_baseline" in entry and delta is None:
        return "n/a"
    if delta is None:
        delta = (comparison.get("candidate_vs_baseline") or {}).get(version_id)
    if delta is None:
        candidate, baseline = entry.get("candidate") or {}, entry.get("baseline") or {}
        delta = {}
        for key in ("total_return", "max_drawdown"):
            first, second = candidate.get(key), baseline.get(key)
            if (isinstance(first, (int, float)) and not isinstance(first, bool)
                    and isinstance(second, (int, float)) and not isinstance(second, bool)
                    and math.isfinite(first) and math.isfinite(second)):
                delta[key] = first - second
    if not isinstance(delta, dict):
        return "n/a"
    parts = []
    for key, value in delta.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            parts.append(f"{key}: {value * 100:+.2f} pp" if key in (
                "total_return", "max_drawdown") else f"{key}: {value:.6f}")
    return "; ".join(parts) or "n/a"


def _shadow_positions(result: dict) -> list[tuple]:
    positions = result.get("positions") or {}
    targets = (result.get("signal") or {}).get("target_weights") or {}
    nav = result.get("nav")
    rows = []
    for symbol in sorted(set(positions) | set(targets)):
        position = positions.get(symbol) or {}
        carry = position.get("carry_forward") or {}
        market = position.get("market_value")
        weight = (
            market / nav
            if isinstance(market, (int, float))
            and isinstance(nav, (int, float))
            and nav != 0
            else None
        )
        rows.append((symbol, position, carry, market, weight, targets.get(symbol)))
    return rows


def _shadow_days(days: list[dict]) -> str:
    parts = []
    for day in days:
        result = day["result"]
        nav = result.get("nav")
        signal = result.get("signal") or {}
        rows = []
        for symbol, position, carry, market, weight, target in _shadow_positions(result):
            rows.append([
                symbol, position.get("quantity"), position.get("close"),
                position.get("valuation_price"), position.get("valuation_basis"),
                carry.get("source_close_date"), carry.get("source_close_price"),
                (carry.get("source_close_evidence") or {}).get("availability_evidence"),
                market, weight, target,
            ])
        parts.extend([
            f"<h3>Close {html.escape(day['date'])}</h3>",
            _definition_list([
                ("Cash", result.get("cash")), ("Market value", result.get("market_value")),
                ("Dividend receivables", result.get("dividend_receivables")),
                ("NAV", nav), ("Fees", result.get("fees")),
                ("Slippage", result.get("slippage")),
                ("Fills", len(result.get("fills", []))),
                ("Next target effective session", signal.get("execution_date")),
                ("Signal status", "available" if signal else "unavailable or paused"),
            ]),
            _table(["Symbol", "Shares", "Close", "Valuation price", "Valuation basis",
                    "Carry source date", "source_close_price", "Carry source evidence",
                    "Close market value", "Close actual weight",
                    "Next-session target weight"], rows),
            "<h4>Execution fills</h4>",
            _table(["Symbol", "Side", "Shares", "Price", "Fee", "Slippage"], [
                [fill.get(key) for key in ("symbol", "side", "quantity", "price", "fee", "slippage")]
                for fill in result.get("fills", [])
            ]),
        ])
    return "".join(parts)


def render_html(report: dict, trusted_receipt: dict | None = None) -> str:
    discovery = report["discovery"]
    run = discovery["discovery"]
    baseline = run["baseline_comparison"]["baseline"]
    validation = report["validation"]
    approval = report["approval"]
    shadow = report["shadow"]
    candidate_points = run.get("equity_curve", [])
    baseline_points = baseline.get("equity_curve", [])
    curves = (trusted_receipt or {}).get("curves") or {}
    validation_metrics = validation.get("metrics") or {}
    days = shadow.get("days", [])
    anomalies = [d for d in days if d["result"].get("status") == "committed_with_anomalies"
                 or d["result"].get("anomalies")]
    parts = [
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">",
        "<title>PrajnaTrade release review</title>",
        STYLE,
        "</head><body><h1>Release review</h1>",
        ('<p class="warning">Controlled operator output: Trusted Validation curves; '
         'protect this confidential file (mode 0600).</p>' if trusted_receipt is not None else ""),
        stats([
            ("Release", str(report["release"]["release_id"])),
            ("State", str(report["release"]["state"])),
            ("Approval", str(approval.get("decision") or "n/a")),
            ("Enabled signal date", str(report["release"]["enabled_signal_date"])),
            ("Validation outcome", str(validation.get("outcome") or "n/a")),
            ("Shadow progress", f"{shadow['committed_days']} / "
             f"{(approval.get('observation') or {}).get('observation_sessions', 'n/a')} sessions"),
            ("Shadow anomalies", str(len(anomalies))),
        ] + _summary_metrics("Discovery", run.get("metrics"), candidate_points)
          + _summary_metrics("Validation", validation_metrics.get("candidate"),
                             curves.get("candidate") or [])),
        '<nav><a href="#discovery">Discovery</a><a href="#validation">Validation</a>'
        '<a href="#approval">Approval</a><a href="#shadow">Shadow</a></nav>',
        details("Audit metadata and frozen parameters",
        _definition_list([
            ("Evidence scope", report.get("scope")),
            ("Release artifact hash", report["release"].get("artifact_hash")),
            ("Discovery experiment", discovery["experiment_id"]),
            ("Hypothesis", discovery.get("hypothesis")),
            ("Strategy family", (discovery.get("strategy") or {}).get("family")),
            ("Parameters", discovery.get("parameters")),
            ("Candidate snapshot", run.get("snapshot_id")),
            ("Candidate partition content hash", run.get("partition_content_hash")),
            ("Candidate interval", f"{run.get('start_date')} – {run.get('end_date')}"),
            ("Baseline snapshot", baseline.get("snapshot_id")),
            ("Baseline partition content hash", baseline.get("partition_content_hash")),
            ("Baseline interval", f"{baseline.get('start_date')} – {baseline.get('end_date')}"),
            ("Validation receipt hash", validation.get("receipt_hash")),
        ])),
        '<h2 id="discovery">Discovery candidate and same-cost baseline</h2>',
        metric_comparison(run.get("metrics"), candidate_points,
                          baseline.get("metrics"), baseline_points),
        _overlay("Discovery", [("Candidate", candidate_points), ("Baseline", baseline_points)]),
    ]
    parts.extend([
        '<h2 id="validation">Published Validation</h2>',
        _definition_list([(label, validation.get(key)) for label, key in (
            ("Outcome", "outcome"),
            ("Reason", "reason"), ("Scoring interval", "scoring"),
        )]),
        "<h3>Official Validation metrics and derived display metrics</h3>",
        metric_comparison(validation_metrics.get("candidate"), curves.get("candidate") or [],
                          validation_metrics.get("benchmark"), curves.get("benchmark") or []),
        "<h3>Validation hard conditions</h3>",
        _table(["Condition", "Metric", "Operator", "Threshold", "Observed", "Status"], [
            [condition.get(key) for key in ("id", "metric", "operator", "value", "observed", "status")]
            for condition in (validation.get("checks") or {}).get("hard_conditions", [])
        ]),
    ])
    if trusted_receipt is not None:
        parts.append("<h3>Trusted Validation daily curves (controlled operator output)</h3>")
        parts.append(_overlay("Validation", [(side.title(), curves.get(side) or [])
                                              for side in ("candidate", "benchmark")]))
    parts.extend([
        '<h2 id="approval">Approval and frozen observation</h2>',
        _definition_list([
            ("Reviewer", approval.get("reviewer")), ("Reason", approval.get("reason")),
            ("Observation sessions", (approval.get("observation") or {}).get("observation_sessions")),
            ("Minimum opportunities", (approval.get("observation") or {}).get("minimum_opportunities")),
        ]),
        details("Frozen approval and execution parameters", _definition_list([
            ("Review conditions", (approval.get("observation") or {}).get("review_conditions")),
            ("Accepted risks", (approval.get("observation") or {}).get("accepted_risks")),
            ("Observation reason", (approval.get("observation") or {}).get("observation_reason")),
            ("Transaction cost bps", report["execution"].get("transaction_cost_bps")),
            ("Slippage bps", report["execution"].get("slippage_bps")),
            ("Execution rules", report["execution"].get("execution_rules")),
        ])),
        '<h2 id="shadow">Formal Shadow</h2>',
        f"<p>{shadow['committed_days']} committed days"
        + ("; zero committed days" if not shadow["committed_days"] else "") + "</p>",
        "<p>Close actual weight is market value divided by closing NAV; "
        "target weights apply on the next signal execution session. n/a means the "
        "value or its required source was not recorded, or NAV is zero.</p>",
        _series([{"date": d["date"], "nav": d["result"].get("nav")}
                 for d in shadow.get("days", [])], "Shadow"),
        _drawdown([{"date": d["date"], "nav": d["result"].get("nav")}
                   for d in shadow.get("days", [])], "Shadow"),
        details("Shadow close accounts and audit hashes",
                _shadow_days(days) + _table(["Date", "Result hash"], [
                    [day.get("date"), day.get("result_hash")] for day in days
                ])),
        "<h2>Independent historical preview</h2>",
        "<p>Not supplied.</p>" if report["historical_preview"] is None
        else _definition_list([
            (label, report["historical_preview"]["summary"].get(key)) for label, key in (
                ("Days", "days"), ("First date", "first_committed_date"),
                ("Last date", "last_committed_date"), ("Ending NAV", "ending_nav"),
                ("Fills", "fills"), ("Fees", "fees_total"),
            )
        ]),
        "</body></html>\n",
    ])
    return "".join(parts)


def render_overview_html(overview: dict, shadow_annotations: dict[str, dict[str, str]] | None = None) -> str:
    """Render a self-contained, read-only view of selected release reports."""
    interval = overview["shadow_comparison"].get("common_interval") or {}
    start, end = interval.get("start"), interval.get("end")
    scopes = overview.get("scope")
    if isinstance(scopes, list):
        scopes = ", ".join(str(scope) if scope else "unknown" for scope in scopes)
    shadow_series = []
    management_rows = []
    display_flags = {}
    for report in overview["releases"]:
        release_info = report["release"]
        shadow = {**report["shadow"], **report.get("overview_shadow", {})}
        days = shadow.get("days", [])
        latest = days[-1]["result"] if days else {}
        nav, cash = latest.get("nav"), latest.get("cash")
        cash_ratio = percent(cash / nav) if (isinstance(cash, (int, float))
                                             and isinstance(nav, (int, float)) and nav) else "n/a"
        pending = sum(item.get("status") == "pending_next_day" for item in shadow.get("orders", []))
        date = days[-1]["date"] if days else None
        flags = (f"{date}: current-day halt/anomaly evidence unavailable" if date
                 else "no committed days; halt/anomaly evidence unavailable")
        for pause in report["shadow"].get("pauses") or []:
            if pause.get("date") != date:
                continue
            for entry in (pause.get("evidence") or []) + (pause.get("confirmed_no_trade") or []):
                if (isinstance(entry, dict) and entry.get("symbol") in ETF_SYMBOLS
                        and entry.get("trading_status") in ("partial_halt", "suspended")):
                    flags += f"; {entry['symbol']}: {entry['trading_status']} (signal pause)"
        flags = (shadow_annotations or {}).get(release_info["release_id"], {}).get(date, flags)
        display_flags[release_info["release_id"]] = flags
        family = (report["discovery"].get("strategy") or {}).get("family")
        management_rows.append([
            family, release_info["release_id"], release_info.get("state"),
            release_info.get("enabled_signal_date"), shadow.get("progress"),
            shadow.get("committed_days", 0), nav, cash_ratio, pending, flags,
        ])
        points = [{"date": day["date"], "nav": day["result"].get("nav")}
                  for day in days if start and end and start <= day["date"] <= end]
        shadow_series.append((release_info["release_id"], points))
    parts = [
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">",
        "<title>PrajnaTrade multi-release overview</title>",
        STYLE,
        "</head><body><h1>Read-only multi-release overview</h1>",
        "<p>All evidence is read from the selected committed records. No strategy "
        "is run and no missing session is interpolated.</p>",
        _definition_list([("Overview evidence scope", scopes or "unknown")]),
        '<nav><a href="#shadow-live">Shadow Live</a><a href="#discovery-comparisons">'
        "Discovery comparisons</a></nav>",
        '<h2 id="shadow-live">Shadow Live multi-strategy management</h2>',
        '<p>Common committed interval; missing valuations are never interpolated.</p>',
        _overlay("Common Shadow", shadow_series),
        "<h3>Managed strategies</h3>",
        _table(
            ["Strategy", "Release", "State", "Enabled signal date", "Observation progress", "Committed days",
             "Latest NAV", "Cash ratio", "Pending orders", "Halt / anomalies"],
            management_rows,
        ).replace("<table>", '<table id="management">', 1),
        '<label>Filter status <select id="state-filter"><option value="">All</option>',
    ]
    for state in sorted({str(r["release"].get("state") or "") for r in overview["releases"]}):
        parts.append(f'<option value="{html.escape(state, quote=True)}">{html.escape(state)}</option>')
    parts.append('</select></label> <label>Select strategy <select id="release-filter">'
                 '<option value="">All</option>')
    for report in overview["releases"]:
        release_id = report["release"]["release_id"]
        parts.append(f'<option value="{html.escape(release_id, quote=True)}">'
                     f'{html.escape(release_id)}</option>')
    parts.append('</select></label><noscript>Filters require JavaScript; all strategy details '
                 'remain visible.</noscript>')
    for report in overview["releases"]:
        release_info = report["release"]
        approval = report["approval"]
        shadow = {**report["shadow"], **report.get("overview_shadow", {})}
        pending = [
            item for item in shadow.get("orders", [])
            if item.get("status") == "pending_next_day"
        ]
        parts.extend([
            '<section class="release-detail" data-release="'
            + html.escape(release_info["release_id"], quote=True)
            + '" data-state="' + html.escape(str(release_info.get("state") or ""), quote=True)
            + '"><h2>Release ' + html.escape(release_info["release_id"]) + "</h2>",
            _definition_list([
                ("Evidence scope", report.get("scope") or "unknown"),
                ("Data kind", report.get("data_kind") or "unknown"),
                ("Current state", release_info.get("state")),
                ("Enabled signal date", release_info.get("enabled_signal_date")),
                ("Approved by", approval.get("reviewer")),
                ("Approval reason", approval.get("reason")),
                ("Committed days", shadow.get("committed_days", 0)),
                ("Pending next-session orders", len(pending)),
                ("Latest committed-day halt / anomaly evidence", display_flags[release_info["release_id"]]),
            ]),
            details("Frozen review conditions", _definition_list([
                ("Frozen review conditions", (approval.get("observation") or {}).get("review_conditions")),
                ("Release artifact hash", release_info.get("artifact_hash")),
            ])),
            "<h3>Lifecycle events</h3>",
            _table(["Action", "Effective signal date", "Reason"], [
                [event.get("action"), event.get("effective_signal_date"), event.get("reason")]
                for event in release_info.get("timeline", [])
            ]),
            "<h3>Discovery and its same-cost baseline</h3>",
        ])
        discovery_info = report["discovery"]
        discovery, baseline = discovery_runs(discovery_info)
        discovery, baseline = discovery or {}, baseline or {}
        assessment = assess_discovery(report)
        parts.extend([
            _definition_list([
                ("Baseline status", assessment["baseline_status"]),
                ("Basis warnings", "; ".join(assessment["basis_warnings"])),
            ]),
            metric_comparison(discovery.get("metrics"), discovery.get("equity_curve", []),
                              baseline.get("metrics"), baseline.get("equity_curve", []),
                              allow_difference=assessment["vs_baseline"] is not None),
            _overlay("Discovery " + release_info["release_id"], [
                ("Candidate", discovery.get("equity_curve", [])),
                ("Baseline", baseline.get("equity_curve", [])),
            ]),
        ])
        for label, run in (
            ("Candidate", discovery),
            ("Baseline", baseline),
        ):
            run = run or {}
            parts.extend([
                "<h4>" + html.escape(label) + "</h4>",
                details(f"{label} audit metadata", _definition_list([
                    ("Interval", f"{run.get('start_date')} – {run.get('end_date')}"),
                    ("Snapshot", run.get("snapshot_id", discovery.get("snapshot_id"))),
                    ("Initial cash", report["execution"].get("initial_cash")),
                    ("Transaction cost bps", report["execution"].get("transaction_cost_bps")),
                    ("Slippage bps", report["execution"].get("slippage_bps")),
                    ("Official metrics", run.get("metrics")),
                ])),
            ])
        shadow_rows = []
        for day in shadow.get("days", []):
            result = day["result"]
            nav = result.get("nav")
            positions = _shadow_positions(result)
            for symbol, position, carry, market_value, actual_weight, target in positions:
                shadow_rows.append([
                    day["date"], (result.get("signal") or {}).get("execution_date"),
                    result.get("cash"), result.get("market_value"),
                    result.get("dividend_receivables"), nav, symbol,
                    position.get("quantity"), position.get("close"),
                    position.get("valuation_price"), position.get("valuation_basis"),
                    carry.get("source_close_date"), market_value, actual_weight, target,
                ])
            if not positions:
                shadow_rows.append([
                    day["date"], (result.get("signal") or {}).get("execution_date"),
                    result.get("cash"), result.get("market_value"),
                    result.get("dividend_receivables"), nav,
                ] + [None] * 9)
        parts.extend([
            "<h3>Shadow committed NAV</h3>",
            _series([
                {"date": day["date"], "nav": day["result"].get("nav")}
                for day in shadow.get("days", [])
            ], f"{release_info['release_id']} Shadow NAV"),
            "<h3>Shadow close account and next-session target</h3>",
            "<p>Actual close weight is market value divided by closing NAV; target "
            "weight applies on its displayed next-session execution date. "
            "Cash, total market value and dividend receivables reconcile to closing NAV; "
            "n/a means the value was not recorded.</p>",
            _table([
                "Date", "Target execution date", "Cash", "Market value",
                "Dividend receivables", "NAV", "Symbol", "Shares", "Close",
                "Valuation price", "Valuation basis", "Carry source date",
                "Close market value", "Actual close weight", "Next-session target weight",
            ], shadow_rows),
            details("Committed-day halt and anomaly evidence", _table(["Date", "Evidence"], [
                [day["date"], (shadow_annotations or {}).get(release_info["release_id"], {}).get(
                    day["date"], "current-day halt/anomaly evidence unavailable"
                )]
                for day in shadow.get("days", [])
            ])),
            "<h3>Pending orders</h3>",
            _table(["Order", "Signal date", "Execution date", "Status"], [[
                item["order_id"], item["signal_date"],
                item["intended"].get("execution_date"), item["status"],
            ] for item in pending]),
            "</section>",
        ])
    parts.extend([
        '<h2 id="discovery-comparisons">Discovery comparisons</h2>',
        _table(["Versions", "Comparable", "Reason", "Cost bases", "Candidate delta", "Baseline delta"], [[
            ", ".join(item["versions"]),
            item["comparable"],
            item.get("reason"),
            item.get("costs"),
            item.get("candidate_delta"),
            item.get("baseline_delta"),
        ] for item in overview["discovery_comparisons"]]),
        "<h3>Candidate versus its matching baseline</h3>",
        _table([
            "Release", "Candidate metrics", "Same-cost baseline metrics",
            "Candidate minus baseline", "Baseline status", "Basis warnings",
        ], [
            [
                version_id,
                entry.get("candidate"),
                entry.get("baseline"),
                _vs_baseline_text(entry, comparison, version_id),
                entry.get("baseline_status"),
                "; ".join(entry.get("basis_warnings") or []),
            ]
            for comparison in overview["discovery_comparisons"]
            for version_id in comparison["versions"]
            if (entry := comparison.get("per_version", {}).get(version_id)) is not None
        ]),
        "<h2>Common committed Shadow comparison</h2>",
        _definition_list([
            ("Comparable", overview["shadow_comparison"].get("comparable")),
            ("Reason", overview["shadow_comparison"].get("reason")),
            ("Common interval", overview["shadow_comparison"].get("common_interval")),
        ]),
        _table(["Release", "Included", "Coverage", "Return", "Max drawdown"], [[
            version_id,
            entry.get("included"),
            entry.get("committed_coverage"),
            entry.get("cumulative_return"),
            entry.get("max_drawdown"),
        ] for version_id, entry in sorted(
            overview["shadow_comparison"].get("per_version", {}).items()
        )]),
        "<p>Discovery and Shadow charts are inline SVG. No external resources or "
        "trusted Validation daily curves are included.</p>",
        "<script>"
        "const s=document.getElementById('state-filter'),r=document.getElementById('release-filter');"
        "function filter(){const rows=document.querySelectorAll('#management tbody tr');"
        "document.querySelectorAll('.release-detail').forEach((e,i)=>{"
        "e.hidden=!!((s.value&&e.dataset.state!==s.value)||(r.value&&e.dataset.release!==r.value));"
        "if(rows[i])rows[i].hidden=e.hidden;});}"
        "s.addEventListener('change',filter);r.addEventListener('change',filter);"
        "</script></body></html>\n",
    ])
    return "".join(parts)
