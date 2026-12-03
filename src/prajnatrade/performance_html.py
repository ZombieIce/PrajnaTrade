"""Performance projection and self-contained HTML for committed report evidence."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping, Sequence
from html import escape
from typing import Any


def _number(value: Any) -> float | int | None:
    return value if type(value) in (int, float) and math.isfinite(value) else None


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
    by_day = {point["date"]: point for point in points}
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
        rows.append({"date": day, "normalized": value, "nav": nav, "drawdown": drawdown})
    return {
        "label": label,
        "id": series_id or label,
        "role": role,
        "status": status,
        "validated": validated,
        "anchor": anchor,
        "method": "wealth_index" if use_wealth else "opening_cash",
        "metrics": dict(metrics or {}),
        "points": rows,
    }


def _text(value: object) -> str:
    return "—" if value is None else escape(str(value))


def _display(value: Any, *, percent: bool = False) -> str:
    number = _number(value)
    if number is None:
        return "—"
    return f"{number:.2%}" if percent else f"{number:,.2f}"


def _metrics_table(series: Sequence[Mapping]) -> str:
    rows = []
    for item in series:
        metrics = item["metrics"]
        valued = sum(point["normalized"] is not None for point in item["points"])
        coverage = f'{valued} / {len(item["points"])}' if item["points"] else "—"
        rows.append(
            "<tr>"
            f'<th scope="row">{_text(item["label"])}</th>'
            f'<td>{_text(item.get("status"))}</td>'
            f'<td>{_display(metrics.get("total_return"), percent=True)}</td>'
            f'<td>{_display(metrics.get("max_drawdown"), percent=True)}</td>'
            f'<td>{_display(metrics.get("sharpe"))}</td>'
            f'<td>{_display(metrics.get("fees_paid"))}</td>'
            f'<td>{_display(metrics.get("slippage_paid"))}</td>'
            f"<td>{coverage}</td></tr>"
        )
    return (
        '<div class="table-wrap"><table><caption>Recorded performance metrics</caption>'
        '<thead><tr><th scope="col">Series</th><th scope="col">Status</th>'
        '<th scope="col">Total return</th><th scope="col">Max drawdown</th>'
        '<th scope="col">Sharpe</th><th scope="col">Fees paid</th>'
        '<th scope="col">Slippage paid</th><th scope="col">Coverage</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )


def _nav_audit(series: Sequence[Mapping]) -> str:
    rows = []
    for item in series:
        for point in item["points"]:
            rows.append(
                f'<tr><td>{_text(item["label"])}</td><td>{_text(point["date"])}</td>'
                f'<td>{_display(point["nav"])}</td><td>{_display(point["normalized"])}</td></tr>'
            )
    if not rows:
        return ""
    return (
        '<details><summary>Daily valuation audit</summary><div class="table-wrap"><table>'
        '<caption>Daily monetary NAV and investment performance</caption><thead>'
        '<tr><th scope="col">Series</th><th scope="col">Session</th>'
        '<th scope="col">Monetary NAV</th><th scope="col">Normalized value</th></tr>'
        f'</thead><tbody>{"".join(rows)}</tbody></table></div></details>'
    )


def _section_html(section: Mapping, section_index: int) -> str:
    start, end = section.get("interval", (None, None))
    groups = []
    for group_index, group in enumerate(section["groups"]):
        series = group["series"]
        identifier = f"chart-{section_index}-{group_index}"
        curve = ""
        if any(item["points"] for item in series):
            curve = (
                f'<canvas id="{identifier}" width="960" height="280" '
                'aria-label="Normalized performance chart" role="img" hidden></canvas>'
                '<noscript><p>Daily values are available in the valuation audit.</p></noscript>'
            )
        groups.append(
            f'<article><h3>{_text(group["label"])}</h3>{curve}'
            f'{_metrics_table(series)}{_nav_audit(series)}</article>'
        )
    return (
        f'<section><h2>{_text(section["label"])}</h2><dl class="summary">'
        f'<div><dt>Stage</dt><dd>{_text(section["stage"])}</dd></div>'
        f'<div><dt>Evidence scope</dt><dd>{_text(section.get("scope"))}</dd></div>'
        f'<div><dt>Data range</dt><dd>{_text(start)} to {_text(end)}</dd></div>'
        f'<div><dt>Status</dt><dd>{_text(section.get("status"))}</dd></div></dl>'
        f'{"".join(groups)}</section>'
    )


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
        f"<main><h1>{escape(title)}</h1>{alerts}{sections_html}{audit_html}</main>"
        f'<script type="application/json" id="performance-data">{payload}</script>'
        f"<script>{_SCRIPT}</script></body></html>\n"
    )


_CSS = """
:root {
  color-scheme: light dark;
  font: 16px/1.5 system-ui, sans-serif;
  --surface: light-dark(#fff, #182027);
  --edge: light-dark(#cdd7de, #3e4b56);
  --alert: light-dark(#fff1e7, #462b20);
}
body { margin: 0; background: light-dark(#f1f5f7, #10171c); }
main { max-width: 1080px; margin: auto; padding: 1.5rem; }
h1, h2, h3 { line-height: 1.2; }
.summary { display: grid; grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr)); gap: .75rem; }
.summary div, article, details { background: var(--surface); border: 1px solid var(--edge); padding: 1rem; }
dt { font-weight: 650; }
dd { margin: 0; }
article { margin-block: 1rem; }
aside { background: var(--alert); border-inline-start: 4px solid #a64c23; padding: .2rem .85rem; }
canvas { width: 100%; height: auto; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
caption { text-align: left; font-weight: 650; margin-block: .5rem; }
th, td { padding: .5rem; border-bottom: 1px solid var(--edge); text-align: left; }
td:first-child, th[scope=row] { overflow-wrap: anywhere; }
details { margin-block: .75rem; }
summary { cursor: pointer; font-weight: 650; }
"""

_SCRIPT = """
(() => {
  const report = JSON.parse(document.getElementById("performance-data").textContent);
  const colors = ["#307cb0", "#c56c2a", "#448862", "#895bad", "#ad4f75"];
  report.sections.forEach((section, sectionIndex) => {
    section.groups.forEach((group, groupIndex) => {
      const canvas = document.getElementById(`chart-${sectionIndex}-${groupIndex}`);
      if (!canvas) return;
      const context = canvas.getContext("2d");
      if (!context) return;
      const values = group.series.flatMap(series => [
        series.anchor, ...series.points.map(point => point.normalized)
      ]).filter(value => value !== null);
      if (!values.length) return;
      const dates = [...new Set(group.series.flatMap(series => series.points.map(point => point.date)))].sort();
      let lower = 1, upper = 1;
      for (const value of values) {
        lower = Math.min(lower, value);
        upper = Math.max(upper, value);
      }
      const spread = Math.max(upper - lower, 0.001);
      const x = slot => 65 + slot * (canvas.width - 90) / dates.length;
      const y = value => canvas.height - 30 - (value - lower + spread * 0.1) *
        (canvas.height - 55) / (spread * 1.2);
      canvas.hidden = false;
      context.font = "13px system-ui";
      context.fillStyle = getComputedStyle(canvas).color;
      context.fillText("1.000", 15, y(1) + 4);
      context.fillText("Pre-open", 43, canvas.height - 9);
      context.fillText(dates.at(-1), canvas.width - 96, canvas.height - 9);
      context.globalAlpha = 0.4;
      context.strokeStyle = context.fillStyle;
      context.beginPath();
      context.moveTo(x(0), y(1));
      context.lineTo(x(dates.length), y(1));
      context.stroke();
      context.globalAlpha = 1;
      group.series.forEach((series, index) => {
        const byDate = new Map(series.points.map(point => [point.date, point.normalized]));
        context.strokeStyle = colors[index % colors.length];
        context.fillStyle = context.strokeStyle;
        context.lineWidth = 2;
        context.beginPath();
        let connected = false;
        [series.anchor, ...dates.map(day => byDate.get(day) ?? null)].forEach((value, slot) => {
          if (value === null) {
            connected = false;
            return;
          }
          if (connected) context.lineTo(x(slot), y(value));
          else context.moveTo(x(slot), y(value));
          connected = true;
        });
        context.stroke();
        dates.forEach((day, index) => {
          const value = byDate.get(day);
          if (value === undefined || value === null) return;
          context.beginPath();
          context.arc(x(index + 1), y(value), 2, 0, 2 * Math.PI);
          context.fill();
        });
      });
    });
  });
})();
"""
