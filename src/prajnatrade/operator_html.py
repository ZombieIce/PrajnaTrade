"""Offline presentation of verified operator evidence."""

import html
import math

from prajnatrade import tracking_dashboard
from prajnatrade.discovery_compare import assess_discovery
from prajnatrade.discovery_projection import discovery_runs
from prajnatrade.evaluation_report import _definition_list, _table
from prajnatrade.report_html_components import (
    STYLE,
    chart,
    daily_details,
    details,
    drawdown_points,
    metric_comparison,
    percent,
    stats,
)

RELEASE_STYLE = """
<style>
.release-report{max-width:1120px}
.release-report h1{font-size:2rem;line-height:1.15;margin:0 0 .55rem}
.release-header{margin:0 0 1.4rem}
.release-header p{margin:.2rem 0}
.release-header code{overflow-wrap:anywhere}
.release-identity{font-weight:600;color:#e2e8f0}
.release-id{color:#94a3b8}
.release-report .warning{margin:.9rem 0 0;border-radius:.4rem}
.release-report h2{font-size:1.25rem;margin:0 0 .8rem}
.latest-shadow .stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));
gap:1rem;padding:1rem 1.1rem;border:1px solid #253044;border-radius:.5rem;background:#0f1522}
.latest-shadow .stats strong{display:block;margin-top:.25rem;font-size:1.35rem}
.release-attention{margin:.8rem 0;padding:.75rem 1.05rem;border:1px solid #253044;border-radius:.5rem}
.release-attention h3{margin:0 0 .2rem;font-size:1rem}
.release-attention ul{display:flex;flex-wrap:wrap;gap:.25rem 2rem;margin:.15rem 0;padding-left:1.2rem}
.release-attention p{margin:.15rem 0}
.release-attention.has-issues{border-color:#86622f;background:#2a2017;color:#fde68a}
.release-attention.has-issues h3{color:inherit}
.release-disclosures>details{margin:.45rem 0;border:1px solid #253044;border-radius:.4rem;
background:#0f1522;overflow:auto}
.release-disclosures>details>summary{padding:.65rem .9rem;color:#dbeafe;font-weight:600}
.release-disclosures>details>summary:hover{background:#162234}
.release-disclosures>details>div{padding:0 .9rem}
.shadow-trend>svg{display:block;max-height:18rem;border-radius:.4rem}
@media(max-width:650px){.release-report{padding:1rem}.latest-shadow .stats{grid-template-columns:1fr}}
</style>
"""


def render_html(report: dict, trusted_receipt: dict | None = None) -> str:
    """Present verified single-release evidence in the shared tracking shell."""
    return tracking_dashboard.render_dashboard(
        [report], _render_release_audit(report, trusted_receipt),
        summary=(
            '<p class="banner">Controlled operator output. This confidential file includes '
            'Trusted Validation curves (mode 0600).</p>' if trusted_receipt is not None else ""
        ) + _latest_summary(
            report["shadow"], (report.get("approval") or {}).get("observation") or {},
        ),
    )


def render_overview_html(overview: dict, shadow_annotations: dict | None = None) -> str:
    """Present the read model's locked interval, never reselecting it in HTML."""
    return tracking_dashboard.render_dashboard(
        overview["releases"], _render_overview_audit(overview, shadow_annotations),
        benchmark=overview.get("benchmark_release_id"),
        interval=overview.get("common_interval") or overview["shadow_comparison"].get(
            "common_interval", {"start": None, "end": None, "sessions": 0},
        ),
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


def _shadow_issues(result: dict) -> list[list]:
    rows = [
        [
            anomaly.get("code") or "recorded_anomaly", anomaly.get("symbol"),
            anomaly.get("reason"), None,
        ]
        for anomaly in result.get("anomalies") or []
    ]
    rows.extend([
        [order["status"], order.get("symbol"), order.get("reason"), order.get("order_id")]
        for order in result.get("orders") or []
        if order.get("status") not in (None, "filled", "no_trade_required")
    ])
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
                ("NAV (recorded precision)", str(nav) if nav is not None else None),
                ("Fees", result.get("fees")),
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
        issues = _shadow_issues(result)
        if issues or result.get("status") == "committed_with_anomalies":
            parts.extend([
                "<h4>Recorded anomalies</h4>",
                _table(["Code or order status", "Symbol", "Reason", "Order ID"], issues)
                if issues else "<p>Anomaly details unavailable.</p>",
            ])
    return "".join(parts)


def _release_details(label: str, content: str) -> str:
    return details(label, "<div>" + content + "</div>")


def _latest_positions(result: dict, count: int) -> str:
    rows = [
        [symbol, position["quantity"], position.get("close"), position.get("valuation_price"), market, weight]
        for symbol, position, _, market, weight, _ in _shadow_positions(result)
        if (position.get("quantity") or 0) > 0
    ]
    if rows:
        return _table(
            ["Symbol", "Shares", "Close", "Valuation price", "Close market value", "Close actual weight"], rows,
        )
    if result.get("positions") is not None:
        return "<p>No positions held at this close.</p>"
    return "<p>Closing positions unavailable.</p>" if count else "<p>No Shadow close recorded yet.</p>"


def _pending_order_details(orders: list[dict] | None) -> str:
    if orders is None:
        return "<p>Pending order evidence unavailable.</p>"
    if not orders:
        return "<p>No pending orders.</p>"
    rows = []
    for order in orders:
        intended = order.get("intended") or {}
        rows.append([
            intended.get("symbol"), intended.get("side"), intended.get("quantity"),
            intended.get("target_weight"), order.get("signal_date"), intended.get("execution_date"),
            order.get("order_id"),
        ])
    return _table(["Symbol", "Side", "Shares", "Target weight", "Signal date", "Execution date", "Order"], rows)


def _latest_summary(shadow: dict, observation: dict) -> str:
    days = shadow.get("days", [])
    count = shadow["committed_days"]
    term = observation.get("observation_sessions")
    latest = days[-1] if days else {}
    result = latest.get("result", {})
    nav = result.get("nav")
    empty_value = "Not yet recorded" if count == 0 else "Unavailable"
    close = f"¥{nav:,.2f}" if nav is not None else empty_value
    orders = shadow.get("orders", [] if count == 0 else None)
    pending = (
        [order for order in orders if order.get("status") == "pending_next_day"]
        if orders is not None else None
    )
    issues = _shadow_issues(result)
    anomalous = bool(issues) or result.get("status") == "committed_with_anomalies"
    if count == 0:
        attention = "<p>No Shadow days recorded yet.</p>"
    else:
        anomaly_status = "Anomaly evidence unavailable"
        if issues:
            code, symbol, _, _ = issues[0]
            label = str(code).replace("_", " ").capitalize()
            if symbol:
                label = f"{label} ({symbol})"
            issue_count = len(issues)
            anomaly_status = f"{issue_count} recorded {'anomaly' if issue_count == 1 else 'anomalies'} · {label}"
        elif anomalous:
            anomaly_status = "Anomalies recorded. Details unavailable."
        elif result.get("status") == "committed" and result.get("anomalies") == []:
            anomaly_status = "No recorded anomalies"
        if pending is None:
            pending_status = "Pending order evidence unavailable"
        elif pending:
            pending_status = f"{len(pending)} pending {'order' if len(pending) == 1 else 'orders'}"
        else:
            pending_status = "No pending orders"
        attention = f"<ul><li>{html.escape(anomaly_status)}</li><li>{pending_status}</li></ul>"
    attention_class = "release-attention has-issues" if anomalous or pending else "release-attention"
    return (
        '<section class="latest-shadow" aria-labelledby="latest-shadow"><h2 id="latest-shadow">Latest Shadow close</h2>'
        + stats([
            ("Latest booked date", latest.get("date") or empty_value),
            ("Observation progress", f"{count} / {term} sessions" if term is not None else f"{count} sessions"),
            ("Closing NAV", close),
        ])
        + f'<div class="{attention_class}"><h3>Attention</h3>{attention}</div>'
        + '<div class="release-disclosures">'
        + _release_details("Latest closing positions", _latest_positions(result, count))
        + _release_details("Pending orders", _pending_order_details(pending))
        + "</div></section>"
    )


def _render_release_audit(report: dict, trusted_receipt: dict | None = None) -> str:
    discovery = report["discovery"]
    run = discovery["discovery"]
    baseline = run["baseline_comparison"]["baseline"]
    validation = report["validation"]
    approval = report["approval"]
    observation = approval.get("observation") or {}
    release = report["release"]
    shadow = report["shadow"]
    candidate_points = run.get("equity_curve", [])
    baseline_points = baseline.get("equity_curve", [])
    curves = (trusted_receipt or {}).get("curves") or {}
    validation_metrics = validation.get("metrics") or {}
    days = shadow.get("days", [])
    identity = (
        (discovery.get("strategy") or {}).get("family"), release["state"], report.get("scope"),
    )
    points = [{"date": day["date"], "nav": day["result"].get("nav")} for day in days]
    validation_content = [
        _definition_list([(label, validation.get(key)) for label, key in (
            ("Outcome", "outcome"),
            ("Reason", "reason"), ("Scoring interval", "scoring"),
        )]),
        "<h3>Official Validation metrics and derived display metrics</h3>",
        metric_comparison(validation_metrics.get("candidate"), curves.get("candidate") or [],
                          validation_metrics.get("benchmark"), curves.get("benchmark") or [],
                          preserve_sharpe_precision=True),
        "<h3>Validation hard conditions</h3>",
        _table(["Condition", "Metric", "Operator", "Threshold", "Observed", "Status"], [
            [condition.get(key) for key in ("id", "metric", "operator", "value", "observed", "status")]
            for condition in (validation.get("checks") or {}).get("hard_conditions", [])
        ]),
    ]
    if trusted_receipt is not None:
        validation_content.extend([
            "<h3>Trusted Validation daily curves (controlled operator output)</h3>",
            _overlay("Validation", [(side.title(), curves.get(side) or [])
                                    for side in ("candidate", "benchmark")]),
        ])
    approval_content = (
        _definition_list([
            ("Approval", approval.get("decision")),
            ("Reviewer", approval.get("reviewer")), ("Reason", approval.get("reason")),
            ("Enabled signal date", release["enabled_signal_date"]),
            ("Observation sessions", observation.get("observation_sessions")),
            ("Minimum opportunities", observation.get("minimum_opportunities")),
        ])
        + details("Frozen approval and execution parameters", _definition_list([
            ("Review conditions", observation.get("review_conditions")),
            ("Accepted risks", observation.get("accepted_risks")),
            ("Observation reason", observation.get("observation_reason")),
            ("Transaction cost bps", report["execution"].get("transaction_cost_bps")),
            ("Slippage bps", report["execution"].get("slippage_bps")),
            ("Execution rules", report["execution"].get("execution_rules")),
        ]))
    )
    audit_content = _definition_list([
        ("Evidence scope", report.get("scope")),
        ("Release artifact hash", release.get("artifact_hash")),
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
    ])
    preview_content = (
        "<p>Not supplied.</p>" if report["historical_preview"] is None
        else _definition_list([
            (label, report["historical_preview"]["summary"].get(key)) for label, key in (
                ("Days", "days"), ("First date", "first_committed_date"),
                ("Last date", "last_committed_date"), ("Ending NAV", "ending_nav"),
                ("Fills", "fills"), ("Fees", "fees_total"),
            )
        ])
    )
    history_content = (
        "<p>Close actual weight is market value divided by closing NAV. "
        "Target weights apply on the next signal execution session. Weights are unavailable when NAV is zero. "
        "An n/a value indicates unavailable evidence or an undefined weight.</p>"
        + _shadow_days(days)
        + _table(["Date", "Result hash"], [[day.get("date"), day.get("result_hash")] for day in days])
    )
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>PrajnaTrade release review</title>",
        STYLE,
        RELEASE_STYLE,
        '</head><body class="release-report"><main><header class="release-header"><h1>Release review</h1>',
        f'<p class="release-identity">{" · ".join(html.escape(str(value)) for value in identity if value)}</p>',
        f'<p class="release-id">Release <code>{html.escape(release["release_id"])}</code></p>',
        ('<p class="warning">Controlled operator output. This confidential file includes '
         'Trusted Validation curves (mode 0600).</p>' if trusted_receipt is not None else ""),
        "</header>",
        _latest_summary(shadow, observation),
        '<section class="shadow-trend" aria-labelledby="shadow-nav"><h2 id="shadow-nav">Shadow NAV trend</h2>',
        chart("Shadow NAV", [("Shadow", points)]),
        "</section>",
        '<section class="release-disclosures" aria-labelledby="history"><h2 id="history">History and evidence</h2>',
        _release_details("Shadow close accounts and audit hashes", history_content),
        _release_details(
            "Committed-day halt and anomaly evidence",
            _table(["Date", "Evidence"], list((report.get("daily_annotations") or {}).items())),
        ),
        _release_details(
            "Shadow daily NAV and drawdown",
            daily_details("Shadow daily values", [("Shadow", points)]) + _drawdown(points, "Shadow"),
        ),
        _release_details(
            "Discovery candidate and same-cost baseline",
            metric_comparison(run.get("metrics"), candidate_points, baseline.get("metrics"), baseline_points,
                              preserve_sharpe_precision=True)
            + _overlay("Discovery", [("Candidate", candidate_points), ("Baseline", baseline_points)]),
        ),
        _release_details("Published Validation", "".join(validation_content)),
        _release_details("Approval and frozen observation", approval_content),
        _release_details("Audit metadata and frozen parameters", audit_content),
        _release_details("Independent historical preview", preview_content),
        "</section></main></body></html>\n",
    ]
    return "".join(parts)


def _render_overview_audit(overview: dict, shadow_annotations: dict[str, dict[str, str]] | None = None) -> str:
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
                if (isinstance(entry, dict) and entry.get("symbol") in report.get("symbols", latest.get("positions", {}))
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
