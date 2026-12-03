"""Performance projection and self-contained HTML for committed report evidence."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping, Sequence
from html import escape
from typing import Any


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
        candidate = {
            **item,
            "benchmark_id": benchmark_id,
            "excess_pp": (
                _excess(item["metrics"].get("total_return"), benchmark.get("metrics", {}).get("total_return"))
                if item.get("comparable", True) and not item.get("excluded") else None
            ),
            "points": [
                {**point, "excess_pp": _excess(point["normalized"], by_date.get(point["date"]))}
                for point in item["points"]
            ] if not item.get("excluded") else [],
        }
        candidate["plottable"] = any(point["normalized"] is not None for point in candidate["points"])
        plotted.append(candidate)
    ranked = sorted(
        (item for item in plotted if item["role"] == "candidate"
         and item["plottable"] and item["excess_pp"] is not None),
        key=lambda item: (-item["excess_pp"], item["id"]),
    )[:5]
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


def _metrics_table(
    series: Sequence[Mapping], caption: str = "Recorded performance metrics", *, show_basis: bool = False,
) -> str:
    rows = []
    for item in series:
        metrics = item["metrics"]
        valued = sum(point["normalized"] is not None for point in item["points"])
        coverage = f'{valued} / {len(item["points"])}' if item["points"] else "—"
        metric_cells = "".join(
            f'<td data-sort="{_text(_number(metrics.get(key)))}">'
            f'{_display(metrics.get(key), percent=percent)}</td>'
            for _, key, percent in _METRICS
        )
        excess = item["excess_pp"]
        basis = f'<td>{_text(item["comparison_basis"])}</td>' if show_basis else ""
        rows.append(
            "<tr>"
            f'<th scope="row">{_text(item["label"])}</th>'
            f'{basis}<td>{_text(item.get("status"))}</td>{metric_cells}'
            f'<td data-sort="{_text(excess)}">{_display(excess)}{" pp" if excess is not None else ""}</td>'
            f'<td data-sort="{valued if item["points"] else "—"}">{coverage}</td></tr>'
        )
    headers = ["Series", "Status", *(label for label, _, _ in _METRICS), "Excess return", "Coverage"]
    if show_basis:
        headers.insert(1, "Frozen basis")
    heading = "".join(f'<th scope="col">{label}</th>' for label in headers)
    return (
        f'<div class="table-wrap"><table data-sortable><caption>{_text(caption)}</caption>'
        f'<thead><tr>{heading}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )


def _nav_audit(series: Sequence[Mapping], label: str = "Daily valuation audit") -> str:
    rows = []
    for item in series:
        for point in item["points"]:
            rows.append(
                f'<tr><td>{_text(item["label"])}</td><td>{_text(point["date"])}</td>'
                f'<td>{_display(point["nav"])}</td><td>{_display(point["normalized"])}</td>'
                f'<td>{_display(point["drawdown"], percent=True)}</td>'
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
    ("normalized", "Normalized NAV / Wealth Index"),
    ("excess_pp", "Cumulative excess return vs same-cost benchmark (pp)"),
    ("drawdown", "Underwater drawdown"),
)


def _chart_panel(series: Sequence[Mapping]) -> str:
    validated = ""
    if any(item.get("validated") for item in series if item["plottable"]):
        validated = '<button type="button" data-preset="validated">Validated Only</button>'
    figures = "".join(
        f'<figure><figcaption>{label}</figcaption>'
        f'<canvas data-metric="{key}" width="1000" height="235" tabindex="0" '
        f'aria-label="{label}. Use the arrow keys to inspect sessions." role="img"></canvas></figure>'
        for key, label in _CHARTS
    )
    return (
        '<div class="chart-panel" hidden><div class="chart-controls">'
        '<div class="presets" aria-label="Series presets">'
        '<button type="button" data-preset="default">Top 5</button>'
        f'<button type="button" data-preset="all">All Curves</button>{validated}</div>'
        '<label>Time range <select data-window><option value="all">All sessions</option>'
        '<option value="252">Last 252 sessions</option><option value="63">Last 63 sessions</option>'
        '<option value="21">Last 21 sessions</option></select></label>'
        '<label><input type="checkbox" data-guides> Guide lines (visual reference only) · -10% / -12%</label>'
        '</div><div class="chips" aria-label="Plotted series"></div>'
        f'{figures}<div class="readout" aria-label="Crosshair readout"></div></div>'
        '<noscript><p>Daily values are available in the valuation audit.</p></noscript>'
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
    excess = lead.get("excess_pp")
    label = lead.get("label")
    cards = (
        ("Total return", _display(metrics.get("total_return"), percent=True)),
        ("Excess return", f"{excess:+.2f} pp" if excess is not None else "—"),
        ("Max drawdown", _display(metrics.get("max_drawdown"), percent=True)),
        ("Sharpe", _display(metrics.get("sharpe"))),
    )
    return (
        (f'<p class="lead">Highest comparable excess · {_text(label)}</p>' if label else "")
        + '<dl class="summary">'
        + "".join(f"<div><dt>{key}</dt><dd>{value}</dd></div>" for key, value in cards)
        + "</dl>"
    )


def _scope(section: Mapping, group: Mapping) -> str:
    start, end = group.get("interval") or section.get("interval") or (None, None)
    return (
        '<dl class="scope">'
        f'<div><dt>Stage</dt><dd>{_text(section["stage"])}</dd></div>'
        f'<div><dt>Evidence scope</dt><dd>{_text(group.get("scope", section.get("scope")))}</dd></div>'
        f'<div><dt>Data range</dt><dd>{_text(start)} to {_text(end)}</dd></div>'
        f'<div><dt>Status</dt><dd>{_text(group.get("status", section.get("status")))}</dd></div></dl>'
    )


def _section_html(section: Mapping, section_index: int) -> str:
    groups = []
    comparison = section.get("comparison_caption")
    comparison_series = []
    comparison_audits = []
    for group_index, group in enumerate(section["groups"]):
        series = group["series"]
        curve = _chart_panel(series) if any(item["plottable"] for item in series) else ""
        divider = group.get("divider", section.get("divider")) or {}
        disclosure = divider.get("disclosure")
        if comparison:
            comparison_series.extend({**item, "comparison_basis": group["label"]} for item in series)
            comparison_audits.append(_nav_audit(series, f'Daily valuation audit · {group["label"]}'))
            details = ""
        else:
            details = _metrics_table(series, group.get("metrics_caption", "Recorded performance metrics"))
            details += _nav_audit(series)
        groups.append(
            f'<article id="basis-{section_index}-{group_index}" data-cost-group="{_text(group.get("basis_id"))}">'
            f'<h3>{_text(group["label"])}</h3>{_scope(section, group)}{_kpis(group)}'
            f'{curve}{f"<p>{_text(disclosure)}</p>" if disclosure else ""}'
            f'{details}</article>'
        )
    description = section.get("disclosure")
    comparison_table = _metrics_table(comparison_series, comparison, show_basis=True) if comparison_series else ""
    return (
        f'<section id="view-{section_index}"><h2>{_text(section["label"])}</h2>'
        f'{f"<p>{_text(description)}</p>" if description else ""}'
        f'{"".join(groups) if groups else _scope(section, {}) + _kpis({"series": [], "default_selection": []})}'
        f'{comparison_table}{"".join(comparison_audits)}</section>'
    )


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
    sections_html = "".join(_section_html(section, index) for index, section in enumerate(sections))
    audit_html = "".join(
        f"<details><summary>{_text(label)}</summary>{body}</details>"
        for label, body in audit_sections
    )
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{_CSS}</style></head><body>"
        f"<main><header><h1>{escape(title)}</h1>"
        '<div id="report-controls" hidden><label id="view-control" hidden>View '
        '<select id="view-select"></select></label><label id="basis-control" hidden>Cost basis '
        '<select id="basis-select"></select></label>'
        '<button type="button" id="theme-toggle" aria-pressed="false">Dark theme</button></div>'
        f"</header>{alerts}{sections_html}{audit_html}</main>"
        f'<script type="application/json" id="performance-data">{payload}</script>'
        f"<script>{_SCRIPT}</script></body></html>\n"
    )


_CSS = """
:root {
  color-scheme: light dark;
  font: 15px/1.45 system-ui, sans-serif;
  --bg: light-dark(#eef3f3, #101919);
  --ink: light-dark(#162829, #e1efec);
  --muted: light-dark(#435b5a, #aec3bf);
  --surface: light-dark(#fff, #182424);
  --edge: light-dark(#cbd9d7, #405450);
  --accent: light-dark(#08655f, #7ae0cf);
  --selected: light-dark(#e2f1ed, #213c36);
  --alert: light-dark(#fff1e7, #462b20);
  --alert-edge: light-dark(#a64c23, #ffa775);
}
:root[data-theme=light] { color-scheme: light; }
:root[data-theme=dark] { color-scheme: dark; }
body { margin: 0; background: var(--bg); color: var(--ink); }
main { max-width: 1220px; margin: auto; padding: clamp(.8rem, 3vw, 2rem); }
[hidden] { display: none !important; }
header, #report-controls, .chart-controls, .presets, .chips {
  display: flex; flex-wrap: wrap; align-items: center; gap: .55rem;
}
header { justify-content: space-between; gap: 1rem; margin-bottom: 1rem; }
h1, h2, h3 { line-height: 1.15; margin: 0; }
h1 { font-size: clamp(1.5rem, 4vw, 2.25rem); }
h2 { margin: 1.15rem 0 .7rem; font-size: 1.25rem; }
h3 { font-size: 1.05rem; }
button, select {
  font: inherit; color: inherit; background: var(--surface); padding: .35rem .65rem;
  border: 1px solid var(--edge); border-radius: .35rem; cursor: pointer;
}
button:hover, select:hover { border-color: var(--accent); }
button[aria-pressed=true] { background: var(--selected); border-color: var(--accent); }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.scope, .summary { display: grid; grid-template-columns: repeat(auto-fit, minmax(9rem, 1fr)); gap: .65rem; }
.scope { margin-bottom: .7rem; }
.scope dt, .summary dt, .lead { color: var(--muted); font-size: .87rem; }
.scope dd { font-weight: 650; }
.summary div, article, details {
  background: var(--surface); border: 1px solid var(--edge); border-radius: .5rem; padding: .85rem;
}
.summary div { background: var(--bg); }
.summary { margin-top: .5rem; }
.summary dd { font-size: 1.35rem; font-weight: 650; font-variant-numeric: tabular-nums; }
dd { margin: 0; }
.lead { margin-bottom: 0; }
article { margin-block: .8rem; }
aside { background: var(--alert); border-inline-start: 4px solid var(--alert-edge); padding: .2rem .85rem; }
.chart-controls { gap: .6rem 1rem; }
.chips { margin: .55rem 0; }
.chips button { text-align: left; overflow-wrap: anywhere; font-size: .86rem; }
.dot { display: inline-block; margin-inline-end: .35rem; width: .65rem; height: .65rem; border-radius: 50%; }
figure { margin: .65rem 0; border: 1px solid var(--edge); border-radius: .35rem; }
figcaption { padding: .4rem .65rem 0; font-weight: 650; }
canvas { display: block; width: 100%; height: auto; color: var(--ink); touch-action: pan-y; }
.readout {
  display: flex; gap: .25rem .75rem; flex-wrap: wrap; margin: .4rem 0; padding: .45rem;
  min-height: 1.45em; background: var(--bg); font-size: .85rem; font-variant-numeric: tabular-nums;
}
.readout strong { width: 100%; }
.table-wrap, details { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
caption { text-align: left; font-weight: 650; margin-block: .6rem; }
th, td { padding: .45rem; border-bottom: 1px solid var(--edge); text-align: left; }
th button { width: 100%; text-align: left; border: 0; padding: 0; }
th[aria-sort=ascending] button::after { content: " ↑"; }
th[aria-sort=descending] button::after { content: " ↓"; }
td:first-child, th[scope=row] { overflow-wrap: anywhere; }
details { margin-block: .75rem; }
summary { cursor: pointer; font-weight: 650; }
"""

_SCRIPT = """
(() => {
  const report = JSON.parse(document.getElementById("performance-data").textContent);
  const root = document.documentElement;
  const controls = document.getElementById("report-controls");
  const view = document.getElementById("view-select");
  const basis = document.getElementById("basis-select");
  const theme = document.getElementById("theme-toggle");
  const preferences = matchMedia("(prefers-color-scheme: dark)");
  const panels = new Map();

  const ink = () => getComputedStyle(document.body).color;
  const isDark = () => root.dataset.theme === "dark" || (!root.dataset.theme && preferences.matches);
  function color(series, index) {
    if (series.role === "benchmark") return ink();
    return `hsl(${(index * 137.508 + 198) % 360} 67% ${isDark() ? 68 : 36}%)`;
  }
  function format(value, metric) {
    if (!Number.isFinite(value)) return "—";
    if (metric === "excess_pp") return `${value.toFixed(2)} pp`;
    if (metric === "drawdown") return `${(100 * value).toFixed(2)}%`;
    return value.toFixed(3);
  }
  function pointAt(series, day, metric) {
    if (day !== null) return series.byDate.get(day)?.[metric] ?? null;
    if (metric === "normalized" || series.anchor === null) return series.anchor;
    return metric === "drawdown" || series.benchmark_id ? 0 : null;
  }

  function draw(canvas, series, dates, cursor, guides, divider) {
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const metric = canvas.dataset.metric;
    const reference = metric === "normalized" ? 1 : 0;
    const ordered = [...series].sort((a, b) => Number(a.role === "benchmark") - Number(b.role === "benchmark"));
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
    const spread = Math.max(high - low, metric === "excess_pp" ? .1 : .001);
    const left = 83, right = canvas.width - 25, top = 14, bottom = canvas.height - 29;
    const x = slot => left + slot * (right - left) / Math.max(dates.length - 1, 1);
    const y = value => bottom - (value - low + .1 * spread) * (bottom - top) / (1.2 * spread);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.font = "13px system-ui";
    const textColor = ink();
    ctx.strokeStyle = textColor;
    ctx.fillStyle = textColor;
    ctx.lineWidth = 1;

    for (const value of new Set([low, high, ...refs])) {
      ctx.fillText(format(value, metric), 6, y(value) + 4);
      ctx.globalAlpha = .22;
      ctx.setLineDash(value === reference ? [] : [4, 4]);
      ctx.beginPath();
      ctx.moveTo(left, y(value));
      ctx.lineTo(right, y(value));
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
    ctx.setLineDash([]);
    const first = dates[0] === null ? "Pre-open" : dates[0];
    if (first) ctx.fillText(first, left, canvas.height - 8);
    const last = dates.at(-1);
    if (last && last !== first) ctx.fillText(last, right - ctx.measureText(last).width, canvas.height - 8);

    const split = dates.indexOf(divider?.date);
    if (split > 0) {
      const splitX = (x(split - 1) + x(split)) / 2;
      ctx.globalAlpha = .75;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(splitX, top);
      ctx.lineTo(splitX, bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillText(divider.label, Math.min(splitX + 6, right - ctx.measureText(divider.label).width), top + 13);
      ctx.globalAlpha = 1;
    }

    ordered.forEach((item, index) => {
      ctx.strokeStyle = item.color;
      ctx.fillStyle = item.color;
      ctx.lineWidth = 2.3;
      ctx.setLineDash(item.role === "benchmark" ? [7, 4] : []);
      ctx.beginPath();
      let joined = false;
      values[index].forEach((value, slot) => {
        if (value === null) {
          joined = false;
          return;
        }
        if (joined) ctx.lineTo(x(slot), y(value));
        else ctx.moveTo(x(slot), y(value));
        joined = true;
      });
      ctx.stroke();
      ctx.setLineDash([]);
      values[index].forEach((value, slot, points) => {
        if (value === null || (slot !== cursor && (points[slot - 1] != null || points[slot + 1] != null))) return;
        ctx.beginPath();
        ctx.arc(x(slot), y(value), 2.5, 0, 2 * Math.PI);
        ctx.fill();
      });
    });

    if (cursor !== null) {
      ctx.lineWidth = 1;
      ctx.strokeStyle = textColor;
      ctx.globalAlpha = .72;
      ctx.beginPath();
      ctx.moveTo(x(cursor), top);
      ctx.lineTo(x(cursor), bottom);
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
  }

  function connectCharts(panel, group, section) {
    const chartPanel = panel.querySelector(".chart-panel");
    if (!chartPanel) return () => {};
    const candidates = group.series.filter(item => item.plottable);
    const available = candidates.map((item, index) => ({
      ...item, index, byDate: new Map(item.points.map(point => [point.date, point])),
    }));
    const fullDates = [...new Set(available.flatMap(item => item.points.map(point => point.date)))].sort();
    const canvases = [...chartPanel.querySelectorAll("canvas")];
    const chips = chartPanel.querySelector(".chips");
    const readout = chartPanel.querySelector(".readout");
    const guides = chartPanel.querySelector("[data-guides]");
    const range = chartPanel.querySelector("[data-window]");
    const presets = [...chartPanel.querySelectorAll("[data-preset]")];
    const divider = group.divider ?? section.divider;
    const includesAnchor = available.some(item => item.anchor !== null);
    let dates = [], cursor = null, active = new Set(group.default_selection);
    let preset = "default";

    function render() {
      for (const button of presets) button.setAttribute("aria-pressed", String(button.dataset.preset === preset));
      for (const {button, dot, item} of toggles) {
        dot.style.backgroundColor = color(item, item.index);
        button.setAttribute("aria-pressed", String(active.has(item.id)));
      }
      const selected = available.filter(item => active.has(item.id)).map(item => ({
        ...item, color: color(item, item.index),
      }));
      for (const canvas of canvases) draw(canvas, selected, dates, cursor, guides.checked, divider);
      if (cursor === null) {
        readout.textContent = selected.length
          ? "Point at a chart or use its arrow keys to inspect a session."
          : "Choose a series to plot.";
        return;
      }
      const day = dates[cursor];
      const heading = document.createElement("strong");
      heading.textContent = `${day ?? "Pre-open"} · Normalized value / Excess / Drawdown`;
      readout.replaceChildren(heading);
      for (const item of selected) {
        const line = document.createElement("span");
        const dot = document.createElement("span");
        dot.className = "dot";
        dot.style.backgroundColor = item.color;
        const values = ["normalized", "excess_pp", "drawdown"].map(metric =>
          format(pointAt(item, day, metric), metric));
        line.append(dot, `${item.label} · ${values.join(" / ")}`);
        readout.append(line);
      }
    }
    function setWindow() {
      dates = range.value === "all" || Number(range.value) >= fullDates.length
        ? [...(includesAnchor ? [null] : []), ...fullDates] : fullDates.slice(-Number(range.value));
      cursor = null;
      render();
    }
    const toggles = available.map(item => {
      const button = document.createElement("button");
      const dot = document.createElement("span");
      dot.className = "dot";
      button.type = "button";
      button.append(dot, item.label);
      chips.append(button);
      button.addEventListener("click", () => {
        if (active.has(item.id)) active.delete(item.id);
        else active.add(item.id);
        preset = "";
        render();
      });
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
        const position = (event.clientX - rect.left) * canvas.width / rect.width;
        const slot = Math.round((position - 83) * (dates.length - 1) / (canvas.width - 108));
        const next = Math.max(0, Math.min(dates.length - 1, slot));
        if (next !== cursor) {
          cursor = next;
          render();
        }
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
  function showSection() {
    report.sections.forEach((section, index) => {
      document.getElementById(`view-${index}`).hidden = index !== Number(view.value);
    });
    const section = report.sections[view.value];
    basis.replaceChildren();
    section.groups.forEach((group, index) => option(basis, group.label, index));
    basis.value = section.groups[0] ? "0" : "";
    document.getElementById("basis-control").hidden = section.groups.length < 2;
    showGroup();
  }

  function updateTheme() {
    theme.setAttribute("aria-pressed", String(isDark()));
    showGroup();
  }
  theme.addEventListener("click", () => {
    root.dataset.theme = isDark() ? "light" : "dark";
    updateTheme();
  });
  preferences.addEventListener("change", updateTheme);
  report.sections.forEach((section, index) => option(view, section.label, index));
  document.getElementById("view-control").hidden = report.sections.length < 2;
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
