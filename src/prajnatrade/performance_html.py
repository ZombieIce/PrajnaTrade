"""Performance projection and self-contained HTML for committed report evidence."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from html import escape
from typing import Any

_SUFFIX_HASH = re.compile(r"\s+·\s+[0-9a-f]{8,16}$")
_SUFFIX_UUID = re.compile(r"\s+\([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\)$")


def _clean_base_label(label: str) -> str:
    stripped = _SUFFIX_HASH.sub("", label)
    stripped = _SUFFIX_UUID.sub("", stripped)
    return stripped or label


def _number(value: Any) -> float | int | None:
    try:
        return value if type(value) in (int, float) and math.isfinite(value) else None
    except OverflowError:
        return None


def _has_cash_flows(point: Mapping) -> bool:
    flows = point.get("external_cash_flows") or {}
    return bool(flows.get("entries") or flows.get("inflow") or flows.get("outflow"))


def performance_series(
    label: str,
    points: Iterable[Mapping],
    *,
    initial_cash: float | None,
    metrics: Mapping | None = None,
    sessions: Iterable[str] = (),
    role: str = "candidate",
    series_id: str | None = None,
    status: str | None = None,
    validated: bool = False,
) -> dict:
    """Normalize a scored segment from its pre-open base and preserve gap slots."""
    by_day = {point["date"]: point for point in points if isinstance(point.get("date"), str)}
    use_wealth = any(_has_cash_flows(point) for point in by_day.values())
    opening = _number(initial_cash)
    anchor = 1 if use_wealth or (opening is not None and opening > 0) else None
    peak = anchor
    rows = []
    for day in sorted(set(sessions) | by_day.keys()):
        point = by_day.get(day, {})
        nav = _number(point.get("nav"))
        value = None
        if nav is not None and anchor is not None:
            if use_wealth:
                value = _number((point.get("investment") or {}).get("wealth_index"))
            else:
                value = _number(nav / opening)
        drawdown = None
        if value is not None:
            peak = max(peak, value)
            drawdown = value / peak - 1
        row = {"date": day, "normalized": value, "nav": nav, "drawdown": drawdown}
        if point.get("valuation_basis") == "carried_forward":
            row["valuation_basis"] = "Carry-forward valuation"
        rows.append(row)
    return {
        "label": label,
        "id": series_id or label,
        "role": role,
        "status": status,
        "validated": validated,
        "anchor": anchor,
        "method": "wealth_index" if use_wealth else "opening_cash",
        "metrics": {key: _number(value) for key, value in (metrics or {}).items()},
        "points": rows,
    }



def chain_performance_series(development: Mapping, trailing: Mapping) -> dict:
    """Link one account's normalized returns and recompute drawdown from observed peaks."""
    start, end = development["points"], trailing["points"]
    base = start[-1]["normalized"] if start else None
    if (
        development["anchor"] != 1 or trailing["anchor"] != 1 or not end
        or base is None or base <= 0 or end[0]["normalized"] is None
    ):
        raise ValueError("A valued opening and split boundary are required for chain-linking.")
    if start[-1]["date"] >= end[0]["date"]:
        raise ValueError("The scoring intervals overlap at the split boundary.")

    peak = development["anchor"]
    points = []
    for rows, multiplier in ((start, 1), (end, base)):
        for point in rows:
            normalized = point["normalized"]
            value = _number(normalized * multiplier) if normalized is not None else None
            if value is None:
                drawdown = None
            else:
                peak = max(peak, value)
                drawdown = value / peak - 1
            points.append({**point, "normalized": value, "drawdown": drawdown})
    last = points[-1]["normalized"]
    return {
        **trailing,
        "anchor": development["anchor"],
        "method": "chain_linked",
        "points": points,
        "metrics": {
            "total_return": last - 1 if last is not None else None,
            "max_drawdown": min(point["drawdown"] for point in points if point["drawdown"] is not None),
        },
    }


def _text(value: object) -> str:
    return "—" if value is None else escape(str(value))


def _display(value: Any, *, percent: bool = False) -> str:
    number = _number(value)
    if number is None:
        return "—"
    return f"{number:.2%}" if percent else f"{number:,.2f}"


def _excess(candidate: Any, benchmark: Any) -> float | None:
    candidate, benchmark = _number(candidate), _number(benchmark)
    if candidate is None or benchmark is None:
        return None
    return _number((candidate - benchmark) * 100)


def _max_underwater(points: Sequence[Mapping], anchor: float | int | None) -> dict | None:
    """Compute the longest peak-to-recovery underwater duration in trading sessions."""
    peak: float | int | None = anchor
    peak_idx = -1
    peak_date = "Pre-open"
    in_dd = False
    ep_idx = -1
    ep_date = "Pre-open"
    best_sessions = 0
    best_span = ""
    best_recovered = True
    last_idx = -1
    last_date = ""

    for idx, point in enumerate(points):
        value = _number(point.get("normalized"))
        if value is None:
            continue
        day = str(point["date"])
        last_idx, last_date = idx, day
        if peak is None:
            peak, peak_idx, peak_date = value, idx, day
            continue
        if value >= peak:
            if in_dd:
                dur = idx - ep_idx if ep_idx >= 0 else idx + 1
                if dur > best_sessions:
                    best_sessions = dur
                    best_span = f"{ep_date} → {day}"
                    best_recovered = True
                in_dd = False
            peak, peak_idx, peak_date = value, idx, day
        elif not in_dd:
            in_dd = True
            ep_idx, ep_date = peak_idx, peak_date

    if last_idx < 0:
        return None
    if in_dd:
        dur = last_idx - ep_idx if ep_idx >= 0 else last_idx + 1
        if dur > best_sessions:
            best_sessions = dur
            best_span = f"{ep_date} → {last_date} (open)"
            best_recovered = False
    return {
        "sessions": best_sessions,
        "span": best_span or "No drawdown",
        "recovered": best_recovered,
    }


def _format_underwater(info: Mapping | None) -> str:
    if not info:
        return "—"
    days = int(info["sessions"])
    return f"{days}d" if info.get("recovered", True) or days == 0 else f"{days}d (open)"


def _prepare_group(group: Mapping) -> dict:
    series = group["series"]
    benchmarks = {item["id"]: item for item in series if item["role"] == "benchmark"}
    normalized = {
        identifier: {point["date"]: point["normalized"] for point in item["points"]}
        for identifier, item in benchmarks.items()
    }
    fallback_id = next(iter(benchmarks)) if len(benchmarks) == 1 else None
    plotted = []
    for item in series:
        benchmark_id = item["id"] if item["role"] == "benchmark" else item.get(
            "benchmark_id", fallback_id,
        )
        benchmark = benchmarks.get(benchmark_id, {})
        by_date = normalized.get(benchmark_id, {})
        pts = [
            {**point, "excess_pp": _excess(point["normalized"], by_date.get(point["date"]))}
            for point in item["points"]
        ] if not item.get("excluded") else []
        candidate = {
            **item,
            "benchmark_id": benchmark_id,
            "excess_pp": (
                _excess(item["metrics"].get("total_return"), benchmark.get("metrics", {}).get("total_return"))
                if item.get("comparable", True) and not item.get("excluded") else None
            ),
            "underwater": _max_underwater(pts, item.get("anchor")),
            "points": pts,
        }
        candidate["plottable"] = any(point["normalized"] is not None for point in candidate["points"])
        plotted.append(candidate)
    ranked = sorted(
        (item for item in plotted if item["role"] == "candidate"
         and item["plottable"] and item["excess_pp"] is not None),
        key=lambda item: (-item["excess_pp"], item["id"]),
    )[:5]
    base_counts = Counter(_clean_base_label(str(item["label"])) for item in plotted)
    for item in plotted:
        raw_label = str(item["label"])
        base = _clean_base_label(raw_label)
        item["display_label"] = base if base_counts[base] == 1 else raw_label
    default = [item["id"] for item in plotted if item["role"] == "benchmark" and item["plottable"]]
    default.extend(item["id"] for item in ranked)
    return {**group, "series": plotted, "default_selection": default}


_METRICS = (
    ("Total return", "total_return", True),
    ("Max drawdown", "max_drawdown", True),
    ("Sharpe", "sharpe", False),
    ("Turnover", "turnover", True),
    ("Fees paid", "fees_paid", False),
    ("Slippage paid", "slippage_paid", False),
)


def _tone_class(key: str, value: float | int | None) -> str:
    if value is None:
        return ""
    if key in ("total_return", "excess_pp"):
        return ' class="num pos"' if value > 0 else (' class="num neg"' if value < 0 else ' class="num"')
    if key == "max_drawdown":
        if value < -0.12:
            return ' class="num neg"'
        if value < -0.10:
            return ' class="num warn"'
        return ' class="num"'
    return ' class="num"'


def _metrics_table(
    series: Sequence[Mapping], caption: str = "Recorded performance metrics", *, show_basis: bool = False,
) -> str:
    rows = []
    for item in series:
        metrics = item["metrics"]
        valued = sum(point["normalized"] is not None for point in item["points"])
        coverage = f'{valued} / {len(item["points"])}' if item["points"] else "—"
        uw = item.get("underwater")
        uw_sort = str(uw["sessions"]) if uw else "—"
        uw_cls = "num warn" if (uw and (uw["sessions"] >= 120 or not uw.get("recovered", True))) else "num"
        uw_title = f' title="{_text(uw["span"])}"' if uw else ""
        uw_cell = f'<td class="{uw_cls}" data-sort="{uw_sort}"{uw_title}>{_format_underwater(uw)}</td>'

        metric_cells_list = []
        for _, key, percent in _METRICS:
            val = _number(metrics.get(key))
            metric_cells_list.append(
                f'<td{_tone_class(key, val)} data-sort="{_text(val)}">'
                f'{_display(val, percent=percent)}</td>'
            )
            if key == "max_drawdown":
                metric_cells_list.append(uw_cell)
        metric_cells = "".join(metric_cells_list)
        excess = item["excess_pp"]
        excess_text = f"{excess:+.2f} pp" if excess is not None else "—"
        basis = f'<td>{_text(item["comparison_basis"])}</td>' if show_basis else ""
        role_cls = ' class="bench-row"' if item.get("role") == "benchmark" else ""
        status_val = _text(item.get("status"))
        status_cls = "badge ok" if status_val in ("passed", "succeeded") else (
            "badge bad" if status_val in ("failed", "basis conflict") else "badge"
        )
        disp_name = item.get("display_label", item["label"])
        id_title = f' title="{_text(item["id"])}"' if item.get("id") and item["id"] != disp_name else ""
        rows.append(
            f"<tr{role_cls}>"
            f'<th scope="row"{id_title}>{_text(disp_name)}</th>'
            f'{basis}<td><span class="{status_cls}">{status_val}</span></td>{metric_cells}'
            f'<td{_tone_class("excess_pp", excess)} data-sort="{_text(excess)}">{excess_text}</td>'
            f'<td class="num muted" data-sort="{valued if item["points"] else "—"}">{coverage}</td></tr>'
        )
    metric_headers = []
    for label, key, _ in _METRICS:
        metric_headers.append(label)
        if key == "max_drawdown":
            metric_headers.append("Max underwater")
    headers = ["Series", "Status", *metric_headers, "Excess return", "Coverage"]
    if show_basis:
        headers.insert(1, "Frozen basis")
    num_start = 3 if show_basis else 2
    heading = "".join(
        f'<th scope="col"{" class=\"num\"" if idx >= num_start else ""}>{label}</th>'
        for idx, label in enumerate(headers)
    )
    return (
        f'<div class="table-wrap"><table data-sortable><caption>{_text(caption)}</caption>'
        f'<thead><tr>{heading}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )


def _nav_audit(series: Sequence[Mapping], label: str = "Daily valuation audit") -> str:
    rows = []
    for item in series:
        for point in item["points"]:
            rows.append(
                f'<tr><td>{_text(item["label"])}</td><td class="num">{_text(point["date"])}</td>'
                f'<td class="num">{_display(point["nav"])}</td><td class="num">{_display(point["normalized"])}</td>'
                f'<td class="num">{_display(point["drawdown"], percent=True)}</td>'
                f'<td>{_text(point.get("valuation_basis"))}</td></tr>'
            )
    if not rows:
        return ""
    return (
        f'<details><summary>{_text(label)}</summary><div class="table-wrap"><table>'
        '<caption>Daily monetary NAV and investment performance</caption><thead>'
        '<tr><th scope="col">Series</th><th scope="col">Session</th>'
        '<th scope="col">Monetary NAV</th><th scope="col">Normalized value</th>'
        '<th scope="col">Underwater drawdown</th><th scope="col">Valuation disclosure</th></tr>'
        f'</thead><tbody>{"".join(rows)}</tbody></table></div></details>'
    )


_CHARTS = (
    ("normalized", "1. Normalized NAV / Wealth Index", "Start = 1.000"),
    ("excess_pp", "2. Cumulative Excess Return vs Benchmark (pp)", "0.00 pp reference"),
    ("drawdown", "3. Underwater Drawdown", "Peak-to-trough decline"),
)


def _chart_panel(series: Sequence[Mapping]) -> str:
    validated = ""
    if any(item.get("validated") for item in series if item["plottable"]):
        validated = '<button type="button" data-preset="validated">Validated Only</button>'
    figures = "".join(
        f'<figure class="chart-card"><figcaption><div class="fig-title"><span>{label}</span>'
        f'<span class="fig-hint"{" data-range-hint" if key == "normalized" else ""}>{hint}</span></div>'
        f'<div class="fig-vals" data-vals="{key}"></div></figcaption>'
        f'<div class="canvas-box canvas-{key}"><canvas data-metric="{key}" width="1000" height="235" tabindex="0" '
        f'aria-label="{label}. Use the arrow keys to inspect sessions." role="img"></canvas>'
        f'<div class="chart-tooltip" data-tip="{key}" hidden></div></div></figure>'
        for key, label, hint in _CHARTS
    )
    return (
        '<div class="chart-panel" hidden><div class="chart-controls">'
        '<div class="presets" aria-label="Series presets">'
        '<button type="button" data-preset="default">Top 5</button>'
        f'<button type="button" data-preset="all">All Curves</button>{validated}</div>'
        '<div class="chart-right">'
        '<div class="range-pills" role="group" aria-label="Time range">'
        '<button type="button" data-range="21" aria-pressed="false">1M</button>'
        '<button type="button" data-range="63" aria-pressed="false">3M</button>'
        '<button type="button" data-range="252" aria-pressed="false">1Y</button>'
        '<button type="button" data-range="all" aria-pressed="true">All</button>'
        '</div>'
        '<select data-window hidden aria-label="Time range">'
        '<option value="all">All</option><option value="252">1Y</option>'
        '<option value="63">3M</option><option value="21">1M</option></select>'
        '<label class="guide-toggle"><input type="checkbox" data-guides> '
        'Guide lines (visual reference only) · -10% / -12%</label>'
        '</div></div><div class="chips" aria-label="Plotted series"></div>'
        f'<div class="charts-stack">{figures}</div>'
        '<div class="readout" aria-label="Crosshair readout"></div></div>'
        '<noscript><p class="muted">Daily values are available in the valuation audit below.</p></noscript>'
    )


def _kpis(group: Mapping) -> str:
    series = group["series"]
    lead_id = next(
        (identifier for identifier in group["default_selection"]
         if any(item["id"] == identifier and item["role"] == "candidate" for item in series)),
        None,
    )
    lead = next((item for item in series if item["id"] == lead_id), {})
    metrics = lead.get("metrics", {})
    tr = _number(metrics.get("total_return"))
    mdd = _number(metrics.get("max_drawdown"))
    shp = _number(metrics.get("sharpe"))
    uw = lead.get("underwater")
    excess = lead.get("excess_pp")
    label = lead.get("display_label") or lead.get("label")
    uw_tone = "warn" if (uw and (uw["sessions"] >= 120 or not uw.get("recovered", True))) else "accent"
    uw_sub = uw["span"] if uw else ""
    cards = (
        ("Total return", _display(tr, percent=True), "pos" if (tr or 0) > 0 else ("neg" if (tr or 0) < 0 else "accent"), ""),
        ("Excess return", f"{excess:+.2f} pp" if excess is not None else "—", "pos" if (excess or 0) > 0 else ("neg" if (excess or 0) < 0 else "accent"), ""),
        ("Max drawdown", _display(mdd, percent=True), "neg" if (mdd is not None and mdd < -0.12) else ("warn" if (mdd is not None and mdd < -0.10) else "accent"), ""),
        ("Max underwater", _format_underwater(uw), uw_tone, uw_sub),
        ("Sharpe", _display(shp), "accent", ""),
    )
    return (
        (f'<p class="lead"><span>Lead candidate</span><strong>{_text(label)}</strong></p>' if label else "")
        + '<dl class="summary">'
        + "".join(
            f'<div class="kpi kpi-{tone}"><dt>{key}</dt><dd>{value}</dd>'
            f'{f"<span class=\"kpi-sub\">{_text(sub)}</span>" if sub else ""}</div>'
            for key, value, tone, sub in cards
        )
        + "</dl>"
    )


def _scope(section: Mapping, group: Mapping) -> str:
    start, end = group.get("interval") or section.get("interval") or (None, None)
    return (
        '<dl class="scope">'
        f'<div><dt>Stage</dt><dd>{_text(section["stage"])}</dd></div>'
        f'<div><dt>Scope</dt><dd>{_text(group.get("scope", section.get("scope")))}</dd></div>'
        f'<div><dt>Data range</dt><dd class="num">{_text(start)} → {_text(end)}</dd></div>'
        f'<div><dt>Status</dt><dd>{_text(group.get("status", section.get("status")))}</dd></div></dl>'
    )


def _section_html(section: Mapping, section_index: int) -> tuple[str, list[str]]:
    groups = []
    comparison = section.get("comparison_caption")
    comparison_series = []
    section_audits: list[str] = []
    for group_index, group in enumerate(section["groups"]):
        series = group["series"]
        curve = _chart_panel(series) if any(item["plottable"] for item in series) else ""
        divider = group.get("divider", section.get("divider")) or {}
        disclosure = divider.get("disclosure")
        if comparison:
            comparison_series.extend({**item, "comparison_basis": group["label"]} for item in series)
            audit_block = _nav_audit(series, f'Daily valuation audit · {group["label"]}')
            if audit_block:
                section_audits.append(audit_block)
            details = ""
        else:
            details = _metrics_table(series, group.get("metrics_caption", "Recorded performance metrics"))
            audit_block = _nav_audit(series, f'Daily valuation audit · {section["label"]} · {group["label"]}')
            if audit_block:
                section_audits.append(audit_block)
        groups.append(
            f'<article id="basis-{section_index}-{group_index}" data-cost-group="{_text(group.get("basis_id"))}">'
            f'<div class="card-head"><h3>{_text(group["label"])}</h3>{_scope(section, group)}</div>'
            f'{_kpis(group)}{curve}'
            f'{f"<p class=\"note\">{_text(disclosure)}</p>" if disclosure else ""}'
            f'{details}</article>'
        )
    description = section.get("disclosure")
    comparison_table = _metrics_table(comparison_series, comparison, show_basis=True) if comparison_series else ""
    html = (
        f'<section id="view-{section_index}"><div class="sec-head"><h2>{_text(section["label"])}</h2>'
        f'{f"<p class=\"sec-desc\">{_text(description)}</p>" if description else ""}</div>'
        f'{"".join(groups) if groups else _scope(section, {}) + _kpis({"series": [], "default_selection": []})}'
        f'{comparison_table}</section>'
    )
    return html, section_audits


def audit_json(details: Mapping | list) -> str:
    """Render structured evidence as escaped text for an audit section."""
    body = escape(json.dumps(details, indent=2, sort_keys=True, ensure_ascii=False))
    return f"<pre>{body}</pre>"


def render_performance_html(
    title: str,
    sections: Sequence[Mapping],
    *,
    warnings: Sequence[str] = (),
    audit_sections: Sequence[tuple[str, str]] = (),
) -> str:
    """Render native tables and opt-in Canvas enhancement.

    Audit section bodies are rendered HTML supplied by the trusted adapter;
    evidence passed through other fields is treated as text.
    """
    sections = [
        {**section, "groups": [_prepare_group(group) for group in section["groups"]]}
        for section in sections
    ]
    payload = json.dumps(
        {"sections": sections}, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    alerts = ""
    if warnings:
        alerts = '<aside aria-label="Evidence warnings"><ul>' + "".join(
            f"<li>{_text(warning)}</li>" for warning in warnings
        ) + "</ul></aside>"
    rendered = [_section_html(section, index) for index, section in enumerate(sections)]
    sections_html = "".join(part for part, _ in rendered)
    all_audits = [block for _, blocks in rendered for block in blocks]
    all_audits.extend(
        f"<details><summary>{_text(label)}</summary>{body}</details>"
        for label, body in audit_sections
    )
    audit_footer = ""
    if all_audits:
        audit_footer = (
            '<footer class="audit-zone"><details><summary>'
            f'Audit &amp; daily valuation records ({len(all_audits)} collapsed)'
            f'</summary><div class="audit-inner">{"".join(all_audits)}</div></details></footer>'
        )
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{_CSS}</style></head><body>"
        f'<main><header class="top-bar"><div class="title-wrap"><h1>{escape(title)}</h1></div>'
        '<div id="report-controls" hidden>'
        '<div id="view-tabs" class="seg-tabs" role="tablist" aria-label="Report views" hidden></div>'
        '<label id="view-control" hidden><span>View</span>'
        '<select id="view-select"></select></label>'
        '<label id="basis-control" hidden><span>Cost basis</span>'
        '<select id="basis-select"></select></label>'
        '<button type="button" id="theme-toggle" aria-pressed="false">Dark theme</button></div>'
        f"</header>{alerts}{sections_html}{audit_footer}</main>"
        f'<script type="application/json" id="performance-data">{payload}</script>'
        f"<script>{_SCRIPT}</script></body></html>\n"
    )


_CSS = """
:root {
  color-scheme: light dark;
  --font-sans: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", system-ui, sans-serif;
  --font-mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
  --bg: light-dark(#f4f7fb, #090e1a);
  --surface: light-dark(#ffffff, #0f172a);
  --surface-2: light-dark(#f8fafc, #162033);
  --surface-hover: light-dark(#f1f5f9, #1e293b);
  --edge: light-dark(#e2e8f0, #1e293b);
  --edge-strong: light-dark(#cbd5e1, #334155);
  --ink: light-dark(#0f172a, #f1f5f9);
  --muted: light-dark(#64748b, #94a3b8);
  --accent: light-dark(#2563eb, #38bdf8);
  --accent-bg: light-dark(rgba(37, 99, 235, 0.10), rgba(56, 189, 248, 0.14));
  --pos: light-dark(#059669, #34d399);
  --pos-bg: light-dark(rgba(5, 150, 105, 0.10), rgba(52, 211, 153, 0.14));
  --neg: light-dark(#e11d48, #fb7185);
  --neg-bg: light-dark(rgba(225, 29, 72, 0.10), rgba(251, 113, 133, 0.14));
  --warn: light-dark(#d97706, #fbbf24);
  --warn-bg: light-dark(rgba(217, 119, 6, 0.10), rgba(251, 191, 36, 0.14));
  --alert: light-dark(#fff7ed, rgba(245, 158, 11, 0.10));
  --alert-edge: light-dark(#ea580c, #f59e0b);
  --shadow: light-dark(0 1px 3px rgba(15, 23, 42, 0.06), 0 4px 20px rgba(0, 0, 0, 0.35));
}
:root[data-theme=light] { color-scheme: light; }
:root[data-theme=dark] { color-scheme: dark; }
*, *::before, *::after { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--ink);
  font: 14px/1.5 var(--font-sans); -webkit-font-smoothing: antialiased;
}
main { max-width: 1280px; margin: 0 auto; padding: clamp(1rem, 2.5vw, 1.75rem); }
[hidden] { display: none !important; }

/* Header */
.top-bar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: .75rem 1.25rem; padding-bottom: 1rem; margin-bottom: 1rem;
  border-bottom: 1px solid var(--edge);
}
h1 { font-size: clamp(1.25rem, 2.2vw, 1.55rem); font-weight: 700; letter-spacing: -.02em; margin: 0; }
h2 { font-size: 1.05rem; font-weight: 650; margin: 0; letter-spacing: -.01em; }
h3 { font-size: .95rem; font-weight: 650; margin: 0; }
.sec-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: .4rem 1rem; margin-bottom: .65rem; }
.sec-desc { margin: 0; font-size: .82rem; color: var(--muted); }

#report-controls, .chart-controls, .chart-right, .presets, .chips, .seg-tabs {
  display: flex; flex-wrap: wrap; align-items: center; gap: .45rem;
}
#report-controls label { display: inline-flex; align-items: center; gap: .4rem; font-size: .8rem; color: var(--muted); }
.seg-tabs {
  background: var(--surface-2); border: 1px solid var(--edge); border-radius: .6rem; padding: .2rem; gap: .2rem;
}
.seg-tabs button {
  border: 0; background: transparent; color: var(--muted); font-size: .8rem; font-weight: 500;
  padding: .36rem .72rem; border-radius: .42rem;
}
.seg-tabs button:hover { color: var(--ink); background: var(--surface-hover); }
.seg-tabs button[aria-selected=true] {
  background: var(--surface); color: var(--ink); font-weight: 600;
  box-shadow: 0 1px 2px rgba(0, 0, 0, .18);
}

button, select {
  font: inherit; color: var(--ink); background: var(--surface-2);
  padding: .34rem .7rem; border: 1px solid var(--edge-strong); border-radius: .48rem;
  cursor: pointer; transition: border-color .15s, background .15s, color .15s, opacity .15s;
}
button:hover, select:hover { border-color: var(--accent); }
button[aria-pressed=true] {
  background: var(--accent-bg); border-color: var(--accent); color: var(--ink); font-weight: 600;
}
#theme-toggle { font-size: .8rem; padding: .36rem .75rem; border-radius: 999px; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

/* Card & Scope Ribbon */
article {
  background: var(--surface); border: 1px solid var(--edge); border-radius: .85rem;
  padding: 1.15rem 1.25rem; margin-block: .75rem; box-shadow: var(--shadow);
}
.card-head {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: .6rem 1rem; padding-bottom: .85rem; margin-bottom: .9rem; border-bottom: 1px solid var(--edge);
}
.scope {
  display: flex; flex-wrap: wrap; align-items: center; gap: .4rem .65rem; margin: 0;
}
.scope div {
  display: inline-flex; align-items: center; gap: .38rem;
  background: var(--surface-2); border: 1px solid var(--edge); border-radius: 999px;
  padding: .2rem .65rem; font-size: .76rem;
}
.scope dt { color: var(--muted); font-weight: 500; }
.scope dt::after { content: ":"; }
.scope dd { margin: 0; font-weight: 600; color: var(--ink); }

/* Lead + KPI Strip */
.lead {
  display: inline-flex; align-items: center; gap: .5rem; margin: 0 0 .65rem;
  font-size: .78rem; color: var(--muted);
}
.lead strong { color: var(--ink); font-weight: 600; }
.summary {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(9.5rem, 1fr));
  gap: .7rem; margin: 0 0 1.1rem;
}
.kpi {
  background: var(--surface-2); border: 1px solid var(--edge); border-top: 2px solid var(--accent);
  border-radius: .65rem; padding: .72rem .9rem;
}
.kpi-pos { border-top-color: var(--pos); }
.kpi-neg { border-top-color: var(--neg); }
.kpi-warn { border-top-color: var(--warn); }
.kpi dt { font-size: .75rem; color: var(--muted); font-weight: 500; margin-bottom: .22rem; }
.kpi dd {
  margin: 0; font-family: var(--font-mono); font-size: 1.38rem; font-weight: 700;
  letter-spacing: -.02em; font-variant-numeric: tabular-nums;
}
.kpi-sub {
  display: block; margin-top: .2rem; font-family: var(--font-mono); font-size: .68rem;
  color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.kpi-pos dd { color: var(--pos); }
.kpi-neg dd { color: var(--neg); }
.kpi-warn dd { color: var(--warn); }

/* Alerts */
aside {
  background: var(--alert); border: 1px solid var(--alert-edge); border-inline-start-width: 4px;
  border-radius: .6rem; padding: .55rem .9rem; margin-bottom: .9rem; font-size: .82rem;
}
aside ul { margin: 0; padding-left: 1.1rem; }

/* Charts */
.chart-controls {
  justify-content: space-between; gap: .6rem 1rem;
  padding: .65rem .8rem; background: var(--surface-2); border: 1px solid var(--edge);
  border-radius: .65rem; margin-bottom: .65rem;
}
.presets button { font-size: .78rem; padding: .3rem .65rem; }
.range-pills {
  display: inline-flex; align-items: center; gap: .18rem;
  background: var(--surface); border: 1px solid var(--edge-strong); border-radius: .5rem; padding: .16rem;
}
.range-pills button {
  border: 0; background: transparent; color: var(--muted); font-size: .76rem; font-weight: 500;
  padding: .24rem .58rem; border-radius: .36rem;
}
.range-pills button:hover { color: var(--ink); background: var(--surface-hover); }
.range-pills button[aria-pressed=true] {
  background: var(--accent-bg); color: var(--accent); font-weight: 700;
}
.guide-toggle {
  display: inline-flex; align-items: center; gap: .38rem; font-size: .78rem; color: var(--muted); cursor: pointer;
}
.guide-toggle input { accent-color: var(--accent); cursor: pointer; }

.chips { margin: .5rem 0 .85rem; gap: .4rem; }
.chips button {
  display: inline-flex; align-items: center; gap: .42rem; border-radius: 999px;
  padding: .28rem .72rem; font-size: .78rem; background: var(--surface-2); border: 1px solid var(--edge-strong);
}
.chips button[aria-pressed=false] { opacity: .45; }
.dot { display: inline-block; width: .55rem; height: .55rem; border-radius: 50%; flex: none; }

.charts-stack { display: flex; flex-direction: column; gap: .75rem; }
.chart-card {
  margin: 0; background: var(--surface-2); border: 1px solid var(--edge); border-radius: .7rem;
  padding: .7rem .85rem .55rem;
}
.chart-card figcaption {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: .35rem .75rem; font-size: .8rem; font-weight: 600; margin-bottom: .45rem;
}
.fig-title { display: inline-flex; align-items: baseline; gap: .55rem; }
.fig-hint { font-size: .74rem; font-weight: 400; color: var(--muted); font-family: var(--font-mono); }
.fig-vals {
  display: flex; flex-wrap: wrap; align-items: center; gap: .35rem .55rem;
  font-family: var(--font-mono); font-size: .74rem; font-weight: 500; font-variant-numeric: tabular-nums;
}
.fig-val-pill {
  display: inline-flex; align-items: center; gap: .3rem;
  background: var(--surface); border: 1px solid var(--edge); border-radius: .35rem; padding: .1rem .42rem;
}
.fig-val-date { color: var(--muted); font-weight: 600; margin-right: .15rem; }
.canvas-box { position: relative; width: 100%; height: 240px; }
.canvas-excess_pp, .canvas-drawdown { height: 185px; }
canvas { display: block; width: 100%; height: 100%; cursor: crosshair; touch-action: pan-y; }
.chart-tooltip {
  position: absolute; top: 10px; pointer-events: none; z-index: 10; min-width: 190px; max-width: 280px;
  background: light-dark(rgba(255, 255, 255, 0.94), rgba(15, 23, 42, 0.92));
  border: 1px solid var(--edge-strong); border-radius: .5rem; padding: .42rem .6rem;
  box-shadow: 0 6px 20px rgba(0, 0, 0, .28); backdrop-filter: blur(6px);
  font-size: .74rem; line-height: 1.45;
}
.tip-date {
  font-family: var(--font-mono); font-weight: 700; color: var(--ink);
  padding-bottom: .22rem; margin-bottom: .24rem; border-bottom: 1px solid var(--edge);
}
.tip-row {
  display: flex; align-items: center; justify-content: space-between; gap: .6rem;
  font-family: var(--font-mono); font-variant-numeric: tabular-nums;
}
.tip-name {
  display: inline-flex; align-items: center; gap: .34rem; font-family: var(--font-sans);
  color: var(--ink); overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.tip-val { font-weight: 650; white-space: nowrap; }

/* Readout Strip */
.readout {
  margin-top: .75rem; padding: .65rem .8rem; background: var(--surface-2);
  border: 1px solid var(--edge); border-radius: .65rem; font-size: .78rem;
  display: grid; grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr)); gap: .45rem .65rem;
}
.readout-head {
  grid-column: 1 / -1; display: flex; align-items: center; justify-content: space-between;
  font-family: var(--font-mono); font-weight: 650; font-size: .8rem; color: var(--ink);
  padding-bottom: .35rem; border-bottom: 1px solid var(--edge);
}
.readout-item {
  display: flex; align-items: center; justify-content: space-between; gap: .5rem;
  background: var(--surface); border: 1px solid var(--edge); border-radius: .45rem;
  padding: .35rem .55rem; font-family: var(--font-mono); font-variant-numeric: tabular-nums;
}
.readout-name { display: inline-flex; align-items: center; gap: .38rem; font-family: var(--font-sans); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.readout-vals { white-space: nowrap; font-size: .75rem; }
.note { font-size: .78rem; color: var(--muted); margin: .65rem 0 0; }

/* Metrics Table */
.table-wrap { overflow-x: auto; margin-top: 1rem; border: 1px solid var(--edge); border-radius: .65rem; }
table { width: 100%; border-collapse: collapse; font-size: .82rem; font-variant-numeric: tabular-nums; }
caption {
  text-align: left; font-weight: 650; font-size: .85rem; padding: .65rem .85rem;
  background: var(--surface-2); border-bottom: 1px solid var(--edge);
}
thead th {
  background: var(--surface-2); color: var(--muted); font-weight: 600; font-size: .75rem;
  text-transform: uppercase; letter-spacing: .03em; padding: .55rem .7rem;
  border-bottom: 1px solid var(--edge); white-space: nowrap; text-align: left;
}
thead th.num, td.num { text-align: right; font-family: var(--font-mono); }
tbody th[scope=row], tbody td { padding: .55rem .7rem; border-bottom: 1px solid var(--edge); }
tbody tr:last-child th, tbody tr:last-child td { border-bottom: 0; }
tbody tr:hover { background: var(--surface-hover); }
tbody tr.bench-row { background: var(--surface-2); }
tbody th[scope=row] { font-weight: 600; text-align: left; white-space: nowrap; }
thead th button {
  width: 100%; text-align: inherit; border: 0; background: transparent; padding: 0;
  color: inherit; font-weight: inherit; text-transform: inherit; letter-spacing: inherit;
}
thead th[aria-sort=ascending] button::after { content: " ↑"; color: var(--accent); }
thead th[aria-sort=descending] button::after { content: " ↓"; color: var(--accent); }
.pos { color: var(--pos); font-weight: 600; }
.neg { color: var(--neg); font-weight: 600; }
.warn { color: var(--warn); font-weight: 600; }
.muted { color: var(--muted); }
.badge {
  display: inline-block; padding: .12rem .48rem; border-radius: 999px; font-size: .72rem;
  font-weight: 600; background: var(--surface-2); border: 1px solid var(--edge-strong); color: var(--muted);
}
.badge.ok { background: var(--pos-bg); border-color: transparent; color: var(--pos); }
.badge.bad { background: var(--neg-bg); border-color: transparent; color: var(--neg); }

/* Subtle Tucked Audit Drawer */
.audit-zone { margin-top: 1.5rem; opacity: .72; transition: opacity .15s; }
.audit-zone:hover, .audit-zone:focus-within { opacity: 1; }
.audit-zone > details {
  background: transparent; border: 1px dashed var(--edge-strong); border-radius: .6rem; padding: .45rem .8rem;
}
.audit-zone > details > summary {
  cursor: pointer; font-size: .78rem; color: var(--muted); font-weight: 500; list-style: none;
}
.audit-zone > details > summary::-webkit-details-marker { display: none; }
.audit-zone > details > summary::before { content: "▸ "; }
.audit-zone > details[open] > summary::before { content: "▾ "; }
.audit-inner { margin-top: .7rem; display: flex; flex-direction: column; gap: .5rem; }
.audit-inner details {
  background: var(--surface); border: 1px solid var(--edge); border-radius: .5rem; padding: .55rem .75rem;
}
.audit-inner summary { cursor: pointer; font-size: .8rem; font-weight: 600; color: var(--ink); }
pre {
  margin: .5rem 0 0; padding: .65rem; background: var(--surface-2); border: 1px solid var(--edge);
  border-radius: .45rem; font-family: var(--font-mono); font-size: .74rem; overflow-x: auto;
}
"""

_SCRIPT = """
(() => {
  const report = JSON.parse(document.getElementById("performance-data").textContent);
  const root = document.documentElement;
  const controls = document.getElementById("report-controls");
  const view = document.getElementById("view-select");
  const viewTabs = document.getElementById("view-tabs");
  const basis = document.getElementById("basis-select");
  const theme = document.getElementById("theme-toggle");
  const preferences = matchMedia("(prefers-color-scheme: dark)");
  const panels = new Map();

  const PALETTE_DARK = ["#3b82f6", "#10b981", "#f59e0b", "#a855f7", "#ec4899", "#06b6d4", "#f97316", "#84cc16"];
  const PALETTE_LIGHT = ["#2563eb", "#059669", "#d97706", "#7c3aed", "#db2777", "#0891b2", "#ea580c", "#65a30d"];
  const isDark = () => root.dataset.theme === "dark" || (!root.dataset.theme && preferences.matches);
  const cssVar = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const palette = () => isDark() ? PALETTE_DARK : PALETTE_LIGHT;

  function color(series, index) {
    if (series.role === "benchmark") return isDark() ? "#94a3b8" : "#64748b";
    const list = palette();
    return list[index % list.length];
  }
  function format(value, metric) {
    if (!Number.isFinite(value)) return "—";
    if (metric === "excess_pp") return `${value >= 0 ? "+" : ""}${value.toFixed(2)} pp`;
    if (metric === "drawdown") return `${(100 * value).toFixed(2)}%`;
    return value.toFixed(3);
  }
  function pointAt(series, day, metric) {
    if (day !== null) return series.byDate.get(day)?.[metric] ?? null;
    if (metric === "normalized" || series.anchor === null) return series.anchor;
    return metric === "drawdown" || series.benchmark_id ? 0 : null;
  }

  function draw(canvas, series, dates, cursor, guides, divider, hoveredId) {
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(300, Math.round(rect.width || canvas.width));
    const height = Math.max(140, Math.round(rect.height || canvas.height));
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const metric = canvas.dataset.metric;
    const reference = metric === "normalized" ? 1 : 0;
    const ordered = [...series].sort((a, b) => Number(a.role !== "benchmark") - Number(b.role !== "benchmark"));
    const values = ordered.map(item => dates.map(day => pointAt(item, day, metric)));
    const refs = guides && metric === "drawdown" ? [reference, -.10, -.12] : [reference];
    let low = Math.min(...refs), high = Math.max(...refs);
    for (const line of values) {
      for (const value of line) {
        if (value !== null) {
          low = Math.min(low, value);
          high = Math.max(high, value);
        }
      }
    }
    const rawSpread = Math.max(high - low, metric === "excess_pp" ? .5 : .01);
    const padLow = metric === "drawdown" ? low - rawSpread * .08 : low - rawSpread * .08;
    const padHigh = metric === "drawdown" ? 0.002 : high + rawSpread * .08;
    const span = Math.max(padHigh - padLow, 1e-6);

    const left = 64, right = width - 16, top = 12, bottom = height - 24;
    const plotW = Math.max(1, right - left);
    const plotH = Math.max(1, bottom - top);
    const x = slot => left + slot * plotW / Math.max(dates.length - 1, 1);
    const y = value => bottom - (value - padLow) * plotH / span;

    const mutedCol = isDark() ? "#94a3b8" : "#64748b";
    const gridCol = isDark() ? "rgba(148, 163, 184, 0.12)" : "rgba(15, 23, 42, 0.08)";
    const refCol = isDark() ? "rgba(148, 163, 184, 0.38)" : "rgba(15, 23, 42, 0.25)";
    const monoFont = "11px ui-monospace, SFMono-Regular, Menlo, monospace";

    // Horizontal gridlines (5 ticks)
    ctx.font = monoFont;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    const tickCount = 4;
    for (let i = 0; i <= tickCount; i++) {
      const val = padLow + (span * i) / tickCount;
      const py = y(val);
      ctx.strokeStyle = gridCol;
      ctx.lineWidth = 1;
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.moveTo(left, py);
      ctx.lineTo(right, py);
      ctx.stroke();
      ctx.fillStyle = mutedCol;
      ctx.fillText(format(val, metric), left - 8, py);
    }

    // Reference line (1.000 or 0)
    if (reference >= padLow && reference <= padHigh) {
      const ry = y(reference);
      ctx.strokeStyle = refCol;
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(left, ry);
      ctx.lineTo(right, ry);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    // Optional -10% / -12% drawdown visual guide lines
    if (guides && metric === "drawdown") {
      for (const [lvl, col, tag] of [[-0.10, isDark() ? "#fbbf24" : "#d97706", "-10%"], [-0.12, isDark() ? "#fb7185" : "#e11d48", "-12%"]]) {
        if (lvl < padLow || lvl > padHigh) continue;
        const gy = y(lvl);
        ctx.strokeStyle = col;
        ctx.lineWidth = 1.2;
        ctx.setLineDash([5, 4]);
        ctx.beginPath();
        ctx.moveTo(left, gy);
        ctx.lineTo(right, gy);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = col;
        ctx.textAlign = "right";
        ctx.fillText(tag, right - 4, gy - 8);
      }
    }

    // X-axis date ticks (6 evenly spaced)
    ctx.fillStyle = mutedCol;
    ctx.textBaseline = "top";
    const xTicks = Math.min(6, Math.max(2, Math.floor(plotW / 115)));
    for (let i = 0; i < xTicks; i++) {
      const slot = Math.round((dates.length - 1) * i / Math.max(1, xTicks - 1));
      const rawDay = dates[slot];
      const lbl = rawDay === null ? "Open" : (dates.length > 260 ? rawDay.slice(0, 7) : rawDay.slice(2));
      ctx.textAlign = i === 0 ? "left" : (i === xTicks - 1 ? "right" : "center");
      ctx.fillText(lbl, x(slot), bottom + 6);
    }

    // Split divider (70% | 30%)
    const split = dates.indexOf(divider?.date);
    if (split > 0) {
      const splitX = (x(split - 1) + x(split)) / 2;
      const splitCol = isDark() ? "#fbbf24" : "#d97706";
      ctx.fillStyle = isDark() ? "rgba(251, 191, 36, 0.05)" : "rgba(217, 119, 6, 0.05)";
      ctx.fillRect(splitX, top, right - splitX, plotH);
      ctx.strokeStyle = splitCol;
      ctx.lineWidth = 1.4;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(splitX, top);
      ctx.lineTo(splitX, bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.font = "600 10.5px -apple-system, system-ui, sans-serif";
      ctx.fillStyle = splitCol;
      ctx.textAlign = "left";
      ctx.textBaseline = "top";
      const lblX = Math.min(splitX + 6, right - ctx.measureText(divider.label).width - 4);
      ctx.fillText(divider.label, lblX, top + 3);
    }

    // Curves
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ordered.forEach((item, index) => {
      const isBench = item.role === "benchmark";
      const isDim = hoveredId && hoveredId !== item.id;
      const isHot = hoveredId === item.id;
      ctx.globalAlpha = isDim ? 0.22 : (isBench ? 0.85 : 1);
      ctx.strokeStyle = item.color;
      ctx.fillStyle = item.color;
      ctx.lineWidth = isHot ? 3 : (isBench ? 1.8 : 2.1);
      ctx.setLineDash(isBench ? [6, 4] : []);

      // Subtle area wash under drawdown for focused or top series
      if (metric === "drawdown" && !isBench && (isHot || (!hoveredId && index === ordered.length - 1))) {
        ctx.save();
        ctx.globalAlpha = isDark() ? 0.08 : 0.06;
        ctx.fillStyle = item.color;
        ctx.beginPath();
        let started = false;
        let firstX = left, lastX = left;
        values[index].forEach((value, slot) => {
          if (value === null) return;
          const px = x(slot), py = y(value);
          if (!started) { ctx.moveTo(px, y(0)); ctx.lineTo(px, py); firstX = px; started = true; }
          else ctx.lineTo(px, py);
          lastX = px;
        });
        if (started) {
          ctx.lineTo(lastX, y(0));
          ctx.lineTo(firstX, y(0));
          ctx.closePath();
          ctx.fill();
        }
        ctx.restore();
      }

      ctx.beginPath();
      let joined = false;
      values[index].forEach((value, slot) => {
        if (value === null) { joined = false; return; }
        if (joined) ctx.lineTo(x(slot), y(value));
        else ctx.moveTo(x(slot), y(value));
        joined = true;
      });
      ctx.stroke();
      ctx.setLineDash([]);

      // Highlight dot at cursor or isolated point
      values[index].forEach((value, slot, points) => {
        if (value === null || (slot !== cursor && (points[slot - 1] != null || points[slot + 1] != null))) return;
        ctx.beginPath();
        ctx.arc(x(slot), y(value), slot === cursor ? 4 : 2.5, 0, 2 * Math.PI);
        ctx.fill();
      });
      ctx.globalAlpha = 1;
    });

    // Crosshair vertical line
    if (cursor !== null) {
      const cx = x(cursor);
      ctx.lineWidth = 1;
      ctx.strokeStyle = isDark() ? "rgba(241, 245, 249, 0.45)" : "rgba(15, 23, 42, 0.35)";
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(cx, top);
      ctx.lineTo(cx, bottom);
      ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  function connectCharts(panel, group, section) {
    const chartPanel = panel.querySelector(".chart-panel");
    if (!chartPanel) return () => {};
    const candidates = group.series.filter(item => item.plottable);
    let candIdx = 0;
    const available = candidates.map(item => ({
      ...item,
      colorIndex: item.role === "benchmark" ? -1 : candIdx++,
      byDate: new Map(item.points.map(point => [point.date, point])),
    }));
    const fullDates = [...new Set(available.flatMap(item => item.points.map(point => point.date)))].sort();
    const canvases = [...chartPanel.querySelectorAll("canvas")];
    const figVals = new Map([...chartPanel.querySelectorAll("[data-vals]")].map(el => [el.dataset.vals, el]));
    const tips = new Map([...chartPanel.querySelectorAll("[data-tip]")].map(el => [el.dataset.tip, el]));
    const chips = chartPanel.querySelector(".chips");
    const readout = chartPanel.querySelector(".readout");
    const guides = chartPanel.querySelector("[data-guides]");
    const range = chartPanel.querySelector("[data-window]");
    const rangeBtns = [...chartPanel.querySelectorAll("[data-range]")];
    const rangeHint = chartPanel.querySelector("[data-range-hint]");
    const presets = [...chartPanel.querySelectorAll("[data-preset]")];
    const divider = group.divider ?? section.divider;
    const includesAnchor = available.some(item => item.anchor !== null);
    let dates = [], cursor = null, hoveredId = null, active = new Set(group.default_selection);
    let preset = "default";

    const labelOf = item => item.display_label || item.label;

    function valToneClass(metric, value) {
      if (!Number.isFinite(value)) return "";
      if (metric === "excess_pp") return value > 0 ? "pos" : (value < 0 ? "neg" : "");
      if (metric === "drawdown") return value < -0.12 ? "neg" : (value < -0.10 ? "warn" : "");
      return "";
    }

    function updateChartLabels(selected, inspectSlot, day) {
      const dateStr = day ?? "Pre-open";
      for (const canvas of canvases) {
        const metric = canvas.dataset.metric;
        const bar = figVals.get(metric);
        const tip = tips.get(metric);
        if (bar) {
          bar.replaceChildren();
          if (selected.length && inspectSlot !== null) {
            const dTag = document.createElement("span");
            dTag.className = "fig-val-date";
            dTag.textContent = dateStr;
            bar.append(dTag);
            for (const item of selected) {
              if (metric === "excess_pp" && item.role === "benchmark") continue;
              const v = pointAt(item, day, metric);
              const pill = document.createElement("span");
              pill.className = "fig-val-pill";
              const dot = document.createElement("span");
              dot.className = "dot";
              dot.style.backgroundColor = item.color;
              const num = document.createElement("span");
              const tone = valToneClass(metric, v);
              if (tone) num.className = tone;
              num.textContent = format(v, metric);
              pill.append(dot, `${labelOf(item)} `, num);
              bar.append(pill);
            }
          }
        }
        if (tip) {
          if (cursor === null || !selected.length) {
            tip.hidden = true;
            continue;
          }
          tip.hidden = false;
          const head = document.createElement("div");
          head.className = "tip-date";
          head.textContent = dateStr;
          tip.replaceChildren(head);
          for (const item of selected) {
            if (metric === "excess_pp" && item.role === "benchmark") continue;
            const v = pointAt(item, day, metric);
            const row = document.createElement("div");
            row.className = "tip-row";
            const name = document.createElement("span");
            name.className = "tip-name";
            const dot = document.createElement("span");
            dot.className = "dot";
            dot.style.backgroundColor = item.color;
            name.append(dot, labelOf(item));
            const valEl = document.createElement("span");
            valEl.className = `tip-val ${valToneClass(metric, v)}`;
            valEl.textContent = format(v, metric);
            row.append(name, valEl);
            tip.append(row);
          }
          const rect = canvas.getBoundingClientRect();
          const plotLeft = 64, plotRight = Math.max(plotLeft + 1, rect.width - 16);
          const cx = plotLeft + (cursor / Math.max(dates.length - 1, 1)) * (plotRight - plotLeft);
          const tipW = tip.offsetWidth || 210;
          const goLeft = cx + 14 + tipW > rect.width - 8;
          tip.style.left = `${Math.max(plotLeft + 4, goLeft ? cx - tipW - 14 : cx + 14)}px`;
        }
      }
    }

    function render() {
      for (const button of presets) button.setAttribute("aria-pressed", String(button.dataset.preset === preset));
      for (const {button, dot, item} of toggles) {
        dot.style.backgroundColor = color(item, item.colorIndex);
        button.setAttribute("aria-pressed", String(active.has(item.id)));
      }
      const selected = available.filter(item => active.has(item.id)).map(item => ({
        ...item, color: color(item, item.colorIndex),
      }));
      for (const canvas of canvases) draw(canvas, selected, dates, cursor, guides.checked, divider, hoveredId);

      const inspectSlot = cursor !== null ? cursor : (dates.length ? dates.length - 1 : null);
      const day = inspectSlot !== null ? dates[inspectSlot] : null;
      updateChartLabels(selected, inspectSlot, day);

      if (!selected.length || inspectSlot === null) {
        readout.textContent = "Choose a series to plot.";
        return;
      }
      const heading = document.createElement("div");
      heading.className = "readout-head";
      const leftTxt = document.createElement("span");
      leftTxt.textContent = `${day ?? "Pre-open"}${cursor === null ? " (Latest)" : ""}`;
      const rightTxt = document.createElement("span");
      rightTxt.className = "muted";
      rightTxt.textContent = "NAV / Excess / Drawdown";
      heading.append(leftTxt, rightTxt);
      readout.replaceChildren(heading);

      for (const item of selected) {
        const card = document.createElement("div");
        card.className = "readout-item";
        const nameWrap = document.createElement("span");
        nameWrap.className = "readout-name";
        const dot = document.createElement("span");
        dot.className = "dot";
        dot.style.backgroundColor = item.color;
        nameWrap.append(dot, labelOf(item));

        const navVal = pointAt(item, day, "normalized");
        const excVal = pointAt(item, day, "excess_pp");
        const ddVal = pointAt(item, day, "drawdown");
        const vals = document.createElement("span");
        vals.className = "readout-vals";
        vals.textContent = `${format(navVal, "normalized")} · ${format(excVal, "excess_pp")} · ${format(ddVal, "drawdown")}`;
        card.append(nameWrap, vals);
        readout.append(card);
      }
    }

    function setWindow() {
      dates = range.value === "all" || Number(range.value) >= fullDates.length
        ? [...(includesAnchor ? [null] : []), ...fullDates] : fullDates.slice(-Number(range.value));
      for (const btn of rangeBtns) {
        btn.setAttribute("aria-pressed", String(btn.dataset.range === range.value));
      }
      if (rangeHint && dates.length) {
        const firstDay = dates[0] === null ? (dates[1] ?? "Open") : dates[0];
        const lastDay = dates.at(-1);
        const cnt = dates.filter(d => d !== null).length;
        rangeHint.textContent = `${firstDay} → ${lastDay} · ${cnt}d`;
      }
      cursor = null;
      render();
    }

    for (const btn of rangeBtns) {
      btn.addEventListener("click", () => {
        range.value = btn.dataset.range;
        setWindow();
      });
    }

    const toggles = available.map(item => {
      const button = document.createElement("button");
      const dot = document.createElement("span");
      dot.className = "dot";
      button.type = "button";
      button.title = item.id || item.label;
      button.append(dot, labelOf(item));
      chips.append(button);
      button.addEventListener("click", () => {
        if (active.has(item.id)) active.delete(item.id);
        else active.add(item.id);
        preset = "";
        render();
      });
      button.addEventListener("pointerenter", () => { hoveredId = item.id; render(); });
      button.addEventListener("pointerleave", () => { hoveredId = null; render(); });
      return {button, dot, item};
    });

    for (const button of presets) button.addEventListener("click", () => {
      preset = button.dataset.preset;
      active = new Set(preset === "default" ? group.default_selection : available.filter(item =>
        preset === "all" || item.validated || item.role === "benchmark").map(item => item.id));
      render();
    });
    range.addEventListener("change", setWindow);
    guides.addEventListener("change", render);

    for (const canvas of canvases) {
      canvas.addEventListener("pointermove", event => {
        const rect = canvas.getBoundingClientRect();
        const plotLeft = 64, plotRight = rect.width - 16;
        const rel = (event.clientX - rect.left - plotLeft) / Math.max(1, plotRight - plotLeft);
        const next = Math.max(0, Math.min(dates.length - 1, Math.round(rel * (dates.length - 1))));
        if (next !== cursor) { cursor = next; render(); }
      });
      canvas.addEventListener("pointerleave", () => { cursor = null; render(); });
      canvas.addEventListener("keydown", event => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End", "Escape"].includes(event.key)) return;
        event.preventDefault();
        const last = dates.length - 1;
        if (event.key === "Escape") cursor = null;
        else if (event.key === "Home") cursor = 0;
        else if (event.key === "End") cursor = last;
        else if (cursor === null) cursor = event.key === "ArrowRight" ? 0 : last;
        else cursor = Math.max(0, Math.min(last, cursor + (event.key === "ArrowRight" ? 1 : -1)));
        render();
      });
    }
    chartPanel.hidden = false;
    setWindow();
    return render;
  }

  function option(select, label, index) {
    select.add(new Option(label, index));
  }
  function showGroup() {
    const section = report.sections[view.value];
    if (!section) return;
    section.groups.forEach((group, index) => {
      const panel = document.getElementById(`basis-${view.value}-${index}`);
      panel.hidden = index !== Number(basis.value);
      if (panel.hidden) return;
      if (!panels.has(panel)) panels.set(panel, connectCharts(panel, group, section));
      else panels.get(panel)();
    });
  }
  function syncViewTabs() {
    for (const btn of viewTabs.querySelectorAll("button")) {
      btn.setAttribute("aria-selected", String(btn.dataset.view === String(view.value)));
    }
  }
  function showSection() {
    report.sections.forEach((section, index) => {
      document.getElementById(`view-${index}`).hidden = index !== Number(view.value);
    });
    syncViewTabs();
    const section = report.sections[view.value];
    basis.replaceChildren();
    section.groups.forEach((group, index) => option(basis, group.label, index));
    basis.value = section.groups[0] ? "0" : "";
    document.getElementById("basis-control").hidden = section.groups.length < 2;
    showGroup();
  }

  function updateTheme() {
    const dark = isDark();
    theme.setAttribute("aria-pressed", String(dark));
    theme.textContent = dark ? "Light theme" : "Dark theme";
    showGroup();
  }
  theme.addEventListener("click", () => {
    root.dataset.theme = isDark() ? "light" : "dark";
    updateTheme();
  });
  preferences.addEventListener("change", updateTheme);
  window.addEventListener("resize", showGroup);

  report.sections.forEach((section, index) => {
    option(view, section.label, index);
    const tab = document.createElement("button");
    tab.type = "button";
    tab.role = "tab";
    tab.dataset.view = String(index);
    tab.textContent = section.label;
    tab.addEventListener("click", () => {
      view.value = String(index);
      showSection();
    });
    viewTabs.append(tab);
  });
  if (report.sections.length > 1) {
    viewTabs.hidden = false;
  }
  view.addEventListener("change", showSection);
  basis.addEventListener("change", showGroup);
  if (report.sections.length) showSection();
  updateTheme();
  controls.hidden = false;

  for (const table of document.querySelectorAll("[data-sortable]")) {
    const headers = [...table.tHead.rows[0].cells];
    headers.forEach((header, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = header.textContent;
      header.replaceChildren(button);
      button.addEventListener("click", () => {
        const ascending = header.getAttribute("aria-sort") !== "ascending";
        for (const cell of headers) cell.removeAttribute("aria-sort");
        header.setAttribute("aria-sort", ascending ? "ascending" : "descending");
        const body = table.tBodies[0];
        const numeric = body.rows[0]?.cells[index]?.hasAttribute("data-sort");
        function value(row) {
          const cell = row.cells[index];
          return cell.dataset.sort ?? cell.textContent;
        }
        body.append(...[...body.rows].sort((a, b) => {
          const left = value(a), right = value(b);
          if (left === "—" || right === "—") return Number(left === "—") - Number(right === "—");
          const order = numeric ? Number(left) - Number(right) : left.localeCompare(right);
          return ascending ? order : -order;
        }));
      });
    });
  }
})();
"""
