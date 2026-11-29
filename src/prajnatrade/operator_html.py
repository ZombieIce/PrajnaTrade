"""Offline presentation of verified operator evidence."""

import html
import math

from prajnatrade.evaluation_report import _definition_list, _svg_plot, _table

METRIC_KEYS = (
    "total_return", "ending_equity", "max_drawdown", "sharpe", "fees_paid",
    "slippage_paid", "fills", "orders_filled", "orders_unfilled", "turnover",
    "sessions", "valued_sessions", "valuation_gaps", "signal_gaps",
)


def _metrics(metrics: dict | None) -> str:
    metrics = metrics or {}
    return _table(["Official metric", "Value"], [[key, metrics.get(key)] for key in METRIC_KEYS])


def _series(points: list[dict], label: str) -> str:
    navs = [p.get("nav") for p in points]
    valid = [float(v) for v in navs if isinstance(v, (int, float)) and math.isfinite(v)]
    dates = _table(["Trading session", "Value"], [[p.get("date"), p.get("nav")] for p in points])
    if not valid:
        return f"<p>{html.escape(label)} unavailable: no valued sessions.</p>{dates}"
    if len(valid) == len(points) and len(valid) >= 2:
        return _svg_plot([(p.get("date"), p["nav"]) for p in points], "#2665a8", label) + dates
    low, high = min(valid), max(valid)
    segments: list[list[str]] = []
    current: list[str] = []
    for index, value in enumerate(navs):
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            if current:
                segments.append(current)
                current = []
            continue
        x = 12 + 676 * index / max(1, len(navs) - 1)
        y = 168 - 156 * (value - low) / (high - low or 1)
        current.append(f"{x:.1f},{y:.1f}")
    if current:
        segments.append(current)
    lines = "".join(
        f'<polyline points="{" ".join(segment)}" fill="none" stroke="#2665a8" stroke-width="2.5"/>'
        + "".join(f'<circle cx="{point.split(",")[0]}" cy="{point.split(",")[1]}" r="3" />'
                  for point in segment)
        for segment in segments
    )
    return (
        f'<svg viewBox="0 0 700 180" role="img" aria-label="{html.escape(label)} NAV">'
        f"{lines}</svg>{dates}"
    )


def _drawdown(points: list[dict], label: str) -> str:
    peak = None
    gap = False
    rows = []
    for point in points:
        nav = point.get("nav")
        if not isinstance(nav, (float, int)) or not math.isfinite(nav):
            gap = True
            value = None
        elif gap or nav <= 0:
            gap = True
            value = None
        else:
            peak = max(peak or nav, nav)
            value = nav / peak - 1
        rows.append({"date": point.get("date"), "nav": value})
    return (
        "<p>Drawdown is NAV / running peak - 1, starting at the first displayed session; "
        "after a valuation gap it is unavailable because the peak is unknown; "
        "non-positive NAV also makes it unavailable. "
        "This is a derived series, not an official full-period metric.</p>"
        + _series(rows, f"{label} Drawdown")
    )


def _shadow_days(days: list[dict]) -> str:
    parts = []
    for day in days:
        result = day["result"]
        nav = result.get("nav")
        signal = result.get("signal") or {}
        targets = signal.get("target_weights") or {}
        rows = []
        for symbol, position in sorted(result.get("positions", {}).items()):
            market = position.get("market_value")
            weight = market / nav if market is not None and nav else None
            carry = position.get("carry_forward") or {}
            rows.append([
                symbol, position.get("quantity"), position.get("close"),
                position.get("valuation_price"), position.get("valuation_basis"),
                carry.get("source_close_date"), carry.get("source_close_price"),
                (carry.get("source_close_evidence") or {}).get("availability_evidence"),
                market, weight, targets.get(symbol),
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
    parts = [
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">",
        "<title>PrajnaTrade release review</title>",
        "<style>body{font:16px sans-serif;max-width:1100px;margin:auto;padding:1em}"
        "table{border-collapse:collapse}td,th{border:1px solid #bbb;padding:.3em}"
        "svg{width:100%;height:auto}dt{font-weight:bold}dd{margin-bottom:.5em}</style>",
        "</head><body><h1>Release review</h1>",
        _definition_list([
            ("Release", report["release"]["release_id"]),
            ("State", report["release"]["state"]),
            ("Evidence scope", report.get("scope")),
            ("Enabled signal date", report["release"]["enabled_signal_date"]),
            ("Discovery experiment", discovery["experiment_id"]),
            ("Hypothesis", discovery.get("hypothesis")),
            ("Strategy family", (discovery.get("strategy") or {}).get("family")),
            ("Parameters", discovery.get("parameters")),
        ]),
        "<h2>Discovery candidate and same-cost baseline</h2>",
    ]
    for label, result in (("Candidate", run), ("Baseline", baseline)):
        parts.extend([
            f"<h3>{label}</h3>",
            _definition_list([
                ("Interval start", result.get("start_date")),
                ("Interval end", result.get("end_date")),
                ("Snapshot", result.get("snapshot_id")),
                ("Partition content hash", result.get("partition_content_hash")),
            ]),
            _metrics(result.get("metrics")),
            _series(result.get("equity_curve", []), f"Discovery {label}"),
            _drawdown(result.get("equity_curve", []), f"Discovery {label}"),
        ])
    parts.extend([
        "<h2>Published Validation</h2>",
        _definition_list([(label, validation.get(key)) for label, key in (
            ("Receipt hash", "receipt_hash"), ("Outcome", "outcome"),
            ("Reason", "reason"), ("Scoring interval", "scoring"),
        )]),
        "<h3>Official Validation metrics — candidate</h3>",
        _metrics((validation.get("metrics") or {}).get("candidate")),
        "<h3>Official Validation metrics — benchmark</h3>",
        _metrics((validation.get("metrics") or {}).get("benchmark")),
        "<h3>Validation hard conditions</h3>",
        _table(["Condition", "Metric", "Operator", "Threshold", "Observed", "Status"], [
            [condition.get(key) for key in ("id", "metric", "operator", "value", "observed", "status")]
            for condition in (validation.get("checks") or {}).get("hard_conditions", [])
        ]),
    ])
    if trusted_receipt is not None:
        parts.append("<h3>Trusted Validation daily curves (controlled operator output)</h3>")
        curves = trusted_receipt.get("curves") or {}
        for side in ("candidate", "benchmark"):
            points = curves.get(side) or []
            parts.append(f"<h4>{side.title()}</h4>")
            parts.append(_series(points, f"Validation {side}"))
            parts.append(_drawdown(points, f"Validation {side}"))
    parts.extend([
        "<h2>Approval and frozen observation</h2>",
        _definition_list([
            ("Reviewer", approval.get("reviewer")), ("Reason", approval.get("reason")),
            ("Observation sessions", (approval.get("observation") or {}).get("observation_sessions")),
            ("Minimum opportunities", (approval.get("observation") or {}).get("minimum_opportunities")),
            ("Review conditions", (approval.get("observation") or {}).get("review_conditions")),
            ("Accepted risks", (approval.get("observation") or {}).get("accepted_risks")),
            ("Observation reason", (approval.get("observation") or {}).get("observation_reason")),
            ("Transaction cost bps", report["execution"].get("transaction_cost_bps")),
            ("Slippage bps", report["execution"].get("slippage_bps")),
            ("Execution rules", report["execution"].get("execution_rules")),
        ]),
        "<h2>Formal Shadow</h2>",
        f"<p>{shadow['committed_days']} committed days"
        + ("; zero committed days" if not shadow["committed_days"] else "") + "</p>",
        "<p>Close actual weight is market value divided by closing NAV; "
        "target weights apply on the next signal execution session. n/a means the "
        "value or its required source was not recorded, or NAV is zero.</p>",
        _series([{"date": d["date"], "nav": d["result"].get("nav")}
                 for d in shadow.get("days", [])], "Shadow"),
        _drawdown([{"date": d["date"], "nav": d["result"].get("nav")}
                   for d in shadow.get("days", [])], "Shadow"),
        _shadow_days(shadow.get("days", [])),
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
