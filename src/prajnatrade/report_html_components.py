"""Deterministic, offline components for operator-facing reports."""

import html
import math

from prajnatrade.evaluation_report import _table

STYLE = """
<style>
:root{color-scheme:dark}body{background:#090d16;color:#cbd5e1;font:15px/1.5 system-ui,sans-serif;
max-width:1400px;margin:auto;padding:1.5rem}h1,h2,h3,h4{color:#e2e8f0}a{color:#38bdf8}
nav{display:flex;gap:1.2rem;flex-wrap:wrap}section{border-top:1px solid #253044;padding:1rem 0}
table{border-collapse:collapse;width:100%;margin:.5rem 0 1rem}th,td{text-align:left;
border-bottom:1px solid #253044;padding:.4rem .6rem}td:not(:first-child){text-align:right;
font-variant-numeric:tabular-nums;font-family:ui-monospace,monospace}th{color:#94a3b8}
svg{width:100%;height:auto;background:#0f1522}svg text{fill:#94a3b8;font:11px sans-serif}
.gridline{stroke:rgba(148,163,184,0.08)}.stats{display:flex;flex-wrap:wrap;gap:1.5rem;
padding:.8rem 0;border-block:1px solid #253044}.stats span{display:block;color:#94a3b8}
.stats strong{font-variant-numeric:tabular-nums;color:#e2e8f0}details{margin:.8rem 0}
summary{cursor:pointer;color:#94a3b8}.warning{background:#4c1725;color:#fecdd3;padding:.8rem}
dt{font-weight:bold}dd{margin-bottom:.5em}button{background:#0f1522;color:#cbd5e1;
border:1px solid #253044;padding:.4rem;cursor:pointer}
</style>
"""

COLORS = ("#38bdf8", "#a78bfa", "#34d399", "#fbbf24", "#f472b6")


def _number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def chart(
    label: str, series: list[tuple[str, list[dict]]], *,
    drawdown: bool = False, wrap_legends: bool = False,
) -> str:
    """Plot all dates on one axis, breaking each line at missing or invalid values."""
    dates = sorted({str(p["date"]) for _, points in series for p in points if p.get("date")})
    values = []
    maps = []
    for name, points in series:
        mapped = {str(p["date"]): p.get("nav") for p in points if p.get("date")}
        maps.append((name, mapped))
        values.extend(v for v in mapped.values() if _number(v))
    if not values or not dates:
        return f"<p>{html.escape(label)} unavailable: no valued sessions.</p>"
    low, high = min(values), max(values)
    if low == high:
        margin = abs(low) * .05 or 1
        low, high = low - margin, high + margin
    left, right, top, bottom = 75, 710, 24, 200
    def x(i):
        return left + (right - left) * i / max(1, len(dates) - 1)

    def y(v):
        return bottom - (bottom - top) * (v - low) / (high - low)
    longest_name = max((len(name) for name, _ in maps), default=0)
    legend_columns = 1 if longest_name > 45 else 2 if longest_name > 20 else 4
    legend_rows = max(1, (len(maps) + legend_columns - 1) // legend_columns)
    height = 260 + (legend_rows - 1) * 20 if wrap_legends else 260
    pieces = [f'<svg viewBox="0 0 800 {height}" role="img" aria-label="{html.escape(label, quote=True)}">']
    for index in range(5):
        value = low + (high - low) * index / 4
        ypos = y(value)
        tick = f"{value * 100:.2f}%" if drawdown else f"{value:,.2f}"
        pieces.append(f'<line class="gridline" x1="{left}" y1="{ypos:.1f}" x2="{right}" y2="{ypos:.1f}"/>'
                      f'<text x="69" y="{ypos:.1f}" text-anchor="end">{tick}</text>')
    for index in sorted({0, (len(dates) - 1) // 2, len(dates) - 1}):
        pieces.append(f'<text x="{x(index):.1f}" y="218" text-anchor="middle">{html.escape(dates[index])}</text>')
    for idx, (name, mapped) in enumerate(maps):
        colors = (
            (*COLORS, "#fb923c", "#22d3ee", "#a3e635", "#c084fc", "#f87171")
            if wrap_legends else COLORS
        )
        color = "#fb7185" if drawdown and idx == 0 and not wrap_legends else colors[idx % len(colors)]
        dash = ' stroke-dasharray="6 4"' if "baseline" in name.lower() or "benchmark" in name.lower() else ""
        segment = []
        valid_points = []
        def flush(segment, name, color, dash):
            if segment:
                coordinates = " ".join(segment)
                pieces.append(f'<polyline data-series="{html.escape(name, quote=True)}" points="{coordinates}" '
                              f'fill="none" stroke="{color}" stroke-width="2"{dash}/>')
                if len(segment) == 1:
                    px, py = segment[0].split(",")
                    pieces.append(f'<circle cx="{px}" cy="{py}" r="3" fill="{color}"/>')
                segment.clear()
        for i, date in enumerate(dates):
            value = mapped.get(date)
            if not _number(value):
                flush(segment, name, color, dash)
            else:
                segment.append(f"{x(i):.1f},{y(value):.1f}")
                valid_points.append((i, value))
        flush(segment, name, color, dash)
        legend_x = (
            left + (idx % legend_columns) * (660 // legend_columns)
            if wrap_legends else left + idx * 150
        )
        legend_y = 245 + (idx // legend_columns) * 20 if wrap_legends else 245
        legend = f"{name} (unavailable)" if wrap_legends and not valid_points else name
        pieces.append(f'<text class="legend" x="{legend_x}" y="{legend_y}" '
                      f'style="fill:{color}">{html.escape(legend)}</text>')
        if valid_points:
            i, value = valid_points[-1]
            text = f"{value * 100:.2f}%" if drawdown else f"{value:,.2f}"
            pieces.append(f'<text x="{x(i) + 5:.1f}" y="{y(value):.1f}">{text}</text>')
        elif not wrap_legends:
            pieces.append(f'<text x="{left + idx * 150}" y="258">unavailable</text>')
    pieces.append("</svg>")
    if len(values) == 1:
        pieces.append("<p>Single valued point; no connecting line.</p>")
    return "".join(pieces)


def drawdown_points(points: list[dict], *, initial_peak: float | None = None) -> list[dict]:
    peak = initial_peak if _number(initial_peak) and initial_peak > 0 else None
    gap = False
    rows = []
    for point in points:
        nav = point.get("nav")
        if not _number(nav) or nav <= 0:
            gap = True
        value = None
        if not gap:
            peak = max(peak or nav, nav)
            value = nav / peak - 1
        rows.append({"date": point.get("date"), "nav": value})
    return rows


def details(label: str, content: str) -> str:
    return f"<details><summary>{html.escape(label)}</summary>{content}</details>"


def table(headers: list[str], rows: list[list]) -> str:
    """Render a compact, escaped comparison table."""
    return _table(headers, rows)


def daily_details(label: str, series: list[tuple[str, list[dict]]]) -> str:
    return details(label, "".join(
        f"<h4>{html.escape(name)}</h4>"
        + _table(["Trading session", "Value"], [[p.get("date"), p.get("nav")] for p in points])
        for name, points in series
    ))


def derived(metrics: dict | None, points: list[dict] | None) -> tuple[float | None, float | None]:
    metrics = metrics or {}
    sessions, total, dd = metrics.get("sessions"), metrics.get("total_return"), metrics.get("max_drawdown")
    if (not _number(sessions) or sessions <= 0 or not _number(total) or total < -1
            or not points or len(points) != sessions
            or any(not p.get("date") for p in points)
            or len({p["date"] for p in points}) != len(points)
            or any(not _number(p.get("nav")) or p["nav"] <= 0 for p in points)
            or metrics.get("valued_sessions", sessions) != sessions
            or metrics.get("valuation_gaps") not in (None, 0)
            or not _number(dd) or dd == 0):
        return None, None
    try:
        annual = (1 + total) ** (252 / sessions) - 1
        calmar = annual / abs(dd)
    except (OverflowError, ZeroDivisionError):
        return None, None
    return (annual, calmar) if _number(annual) and _number(calmar) else (None, None)


def percent(value) -> str:
    return f"{value * 100:+.2f}%" if _number(value) else "n/a"


def metric_comparison(candidate: dict | None, candidate_points: list[dict],
                      baseline: dict | None, baseline_points: list[dict], *,
                      allow_difference: bool = True, preserve_sharpe_precision: bool = False) -> str:
    candidate = candidate if isinstance(candidate, dict) else {}
    baseline = baseline if isinstance(baseline, dict) else {}
    rows = []
    for key in ("total_return", "max_drawdown", "sharpe", "turnover", "fees_paid",
                "slippage_paid", "ending_equity", "fills", "orders_filled", "orders_unfilled",
                "sessions", "valued_sessions", "valuation_gaps", "signal_gaps"):
        def display(value, key):
            if not _number(value):
                return "n/a"
            if key in ("total_return", "max_drawdown", "turnover"):
                return percent(value)
            if key in ("fees_paid", "slippage_paid", "ending_equity"):
                return f"¥{value:,.2f}"
            if key == "sharpe" and preserve_sharpe_precision:
                return str(value)
            return f"{value:.2f}" if isinstance(value, float) else str(value)
        first, second = candidate.get(key), baseline.get(key)
        delta = (f"{(first - second) * 100:+.2f} pp"
                 if allow_difference and key in ("total_return", "max_drawdown")
                 and _number(first) and _number(second)
                 else "n/a")
        rows.append([key, display(first, key), display(second, key), delta])
    first_annual, first_calmar = derived(candidate, candidate_points)
    second_annual, second_calmar = derived(baseline, baseline_points)
    rows.extend([
        ["Annualized Return (derived)", percent(first_annual), percent(second_annual), "n/a"],
        ["Calmar Ratio (derived)", f"{first_calmar:.2f}" if first_calmar is not None else "n/a",
         f"{second_calmar:.2f}" if second_calmar is not None else "n/a", "n/a"],
    ])
    return _table(["Metric", "Candidate", "Same-cost baseline", "Difference"], rows)


def stats(items: list[tuple[str, str]]) -> str:
    return '<div class="stats">' + "".join(
        f"<div><span>{html.escape(label)}</span><strong>{html.escape(str(value))}</strong></div>"
        for label, value in items
    ) + "</div>"
