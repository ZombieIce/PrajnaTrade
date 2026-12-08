"""Self-contained interactive Shadow Live HTML dashboard renderer."""

from __future__ import annotations

import html
import json
import math
from collections import Counter

from prajnatrade.operator_comparison import flow_adjusted_wealth_curve

_PALETTE = ("#2563eb", "#0d9488", "#d97706", "#7c3aed", "#dc2626", "#059669")
_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'"
)


def _escape(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _raw_str(value: object) -> str:
    return "-" if value is None else _escape(value)


def _fmt_cny(value: object) -> str:
    if value is None or isinstance(value, bool):
        return "-"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return _escape(value)
    if not math.isfinite(num):
        return "-"
    return f"¥{num:,.2f}"


def _fmt_pct(value: object, *, ratio: bool = False) -> str:
    if value is None or isinstance(value, bool):
        return "-"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return _escape(value)
    if not math.isfinite(num):
        return "-"
    pct = num * 100.0 if ratio else num
    return f"{pct:.2f}%"


def _normalize_report(report: dict) -> dict:
    release_info = (
        report.get("release") if isinstance(report.get("release"), dict) else {}
    )
    release_id = str(
        report.get("release_id")
        or release_info.get("release_id")
        or "release"
    )
    discovery = (
        report.get("discovery") if isinstance(report.get("discovery"), dict) else {}
    )
    execution = (
        report.get("execution") if isinstance(report.get("execution"), dict) else {}
    )
    disc_strategy = (
        discovery.get("strategy")
        if isinstance(discovery.get("strategy"), dict)
        else {}
    )
    exec_strategy = (
        execution.get("strategy")
        if isinstance(execution.get("strategy"), dict)
        else {}
    )
    family = disc_strategy.get("family") or exec_strategy.get("family")
    explicit_label = report.get("strategy_label")
    label = str(
        explicit_label
        or report.get("display_label")
        or (f"{family} · {release_id}" if family else release_id)
    )
    admission = (
        release_info.get("admission")
        if isinstance(release_info.get("admission"), dict)
        else {}
    )
    workflow = str(
        report.get("admission_workflow") or admission.get("workflow") or ""
    )
    scope = str(report.get("scope") or "unknown")

    shadow_top = report.get("shadow") if isinstance(report.get("shadow"), dict) else {}
    shadow_ov = (
        report.get("overview_shadow")
        if isinstance(report.get("overview_shadow"), dict)
        else {}
    )
    shadow = {**shadow_top, **shadow_ov}
    days = [d for d in (shadow.get("days") or []) if isinstance(d, dict)]
    if not days and shadow.get("equity_curve"):
        days = [
            {"date": str(pt["date"]), "result": {"nav": pt.get("nav")}}
            for pt in shadow["equity_curve"]
            if isinstance(pt, dict) and pt.get("date") is not None
        ]

    metrics_wc = (
        (report.get("metrics") or {}).get("wealth_curve")
        if isinstance(report.get("metrics"), dict)
        else None
    )
    if metrics_wc:
        nav_by_date = {
            str(day["date"]): (day.get("result") or {}).get("nav")
            for day in days
            if day.get("date") is not None
        }
        curve = [
            {**pt, "nav": pt.get("nav", nav_by_date.get(str(pt.get("date"))))}
            for pt in metrics_wc
            if isinstance(pt, dict) and pt.get("date") is not None
        ]
    elif days:
        adjusted = flow_adjusted_wealth_curve(days)
        nav_by_date = {
            str(day["date"]): (day.get("result") or {}).get("nav")
            for day in days
            if day.get("date") is not None
        }
        curve = [
            {**pt, "nav": nav_by_date.get(str(pt.get("date")))}
            for pt in adjusted
        ]
    else:
        curve = [
            pt for pt in (report.get("curve") or []) if isinstance(pt, dict)
        ]

    portfolio = report.get("latest_portfolio") or report.get("portfolio")
    if portfolio is None and days:
        latest_day = days[-1]
        res = latest_day.get("result") or {}
        nav = res.get("nav")
        pos_map = res.get("positions") if isinstance(res.get("positions"), dict) else {}
        positions = []
        for sym, pos in pos_map.items():
            if not isinstance(pos, dict):
                continue
            mkt = pos.get("market_value")
            positions.append(
                {
                    "symbol": sym,
                    "shares": pos.get("quantity", pos.get("shares")),
                    "close": pos.get("close", pos.get("valuation_price")),
                    "market_value": mkt,
                    "weight": (
                        mkt / nav
                        if isinstance(mkt, (int, float))
                        and isinstance(nav, (int, float))
                        and nav
                        else None
                    ),
                }
            )
        cash = res.get("cash")
        portfolio = {
            "date": latest_day.get("date"),
            "nav": nav,
            "cash": cash,
            "cash_weight": (
                cash / nav
                if isinstance(cash, (int, float))
                and isinstance(nav, (int, float))
                and nav
                else None
            ),
            "positions": positions,
        }

    rebalance_history = [
        b for b in (report.get("rebalance_history") or []) if isinstance(b, dict)
    ]
    pending = report.get("pending_orders")
    if not isinstance(pending, dict):
        pending = {"status": "none", "targets": []}

    cost_policy = (
        report.get("cost_policy") if isinstance(report.get("cost_policy"), dict) else {}
    )
    pool_symbols = list(report.get("symbols") or [])

    return {
        "raw": report,
        "release_id": release_id,
        "family": str(family) if family else None,
        "has_explicit_label": explicit_label is not None,
        "label": label,
        "workflow": workflow,
        "scope": scope,
        "days": days,
        "curve": curve,
        "portfolio": portfolio,
        "rebalance_history": rebalance_history,
        "pending_orders": pending,
        "cost_policy": cost_policy,
        "execution": execution,
        "symbols": pool_symbols,
        "scheduler_alerts": report.get("scheduler_alerts"),
        "daily_annotations": report.get("daily_annotations") or {},
        "daily_dividends": report.get("daily_dividends") or {},
        "alerts": report.get("alerts") or [],
    }


def _encoded(
    normalized: list[dict], benchmark: str | None, interval: dict | None
) -> dict:
    curves = {item["release_id"]: item["curve"] for item in normalized}
    dates = sorted(
        {
            str(point["date"])
            for series in curves.values()
            for point in series
            if point.get("date") is not None
            and not (interval and interval.get("start") and str(point["date"]) < interval["start"])
            and not (interval and interval.get("end") and str(point["date"]) > interval["end"])
        }
    )
    release_ids = [item["release_id"] for item in normalized]
    resolved_benchmark = (
        benchmark if benchmark in release_ids else (release_ids[0] if release_ids else "")
    )
    series = []
    for index, item in enumerate(normalized):
        by_date = {
            str(point["date"]): point
            for point in curves[item["release_id"]]
            if point.get("date") is not None
        }
        rebalance_history = item["rebalance_history"]
        fill_count = sum(len(batch.get("fills") or []) for batch in rebalance_history)
        total_fees = sum(
            float(batch.get("total_fees", 0.0) or 0.0)
            for batch in rebalance_history
        )
        rebalance_dates = sorted(
            {
                str(batch["execution_date"])
                for batch in rebalance_history
                if batch.get("execution_date")
            }
        )
        series.append(
            {
                "id": item["release_id"],
                "release_id": item["release_id"],
                "label": item["label"],
                "workflow": item["workflow"],
                "scope": item["scope"],
                "color": _PALETTE[index % len(_PALETTE)],
                "fillCount": fill_count,
                "totalFees": round(total_fees, 2),
                "rebalanceDates": rebalance_dates,
                "pending_orders": item["pending_orders"],
                "curve": [by_date[day] for day in dates if day in by_date],
            }
        )
    return {
        "dates": dates,
        "benchmark_release_id": resolved_benchmark,
        "common_interval": interval,
        "releases": series,
    }


def _table(
    columns: list[str], rows: list[list[str]], *, raw_cells: set[int] | None = None
) -> str:
    raw_idx = raw_cells or set()
    head = "".join(f"<th>{_escape(col)}</th>" for col in columns)
    body = "".join(
        "<tr>"
        + "".join(
            f"<td>{cell if idx in raw_idx else _escape(cell)}</td>"
            for idx, cell in enumerate(row)
        )
        + "</tr>"
        for row in rows
    )
    return (
        '<div class="table-wrap"><table><thead><tr>'
        + head
        + "</tr></thead><tbody>"
        + body
        + "</tbody></table></div>"
    )


def _render_holdings(item: dict, color: str) -> str:
    portfolio = item["portfolio"]
    if not isinstance(portfolio, dict):
        return (
            '<div class="op-panel-box">'
            '<div class="op-subhead"><h3>Current portfolio</h3></div>'
            '<p class="empty-note">No committed valuation snapshot yet.</p>'
            "</div>"
        )
    nav_text = _fmt_cny(portfolio.get("nav"))
    cash_text = _fmt_cny(portfolio.get("cash"))
    cash_weight = _fmt_pct(portfolio.get("cash_weight"), ratio=True)
    header = (
        '<div class="op-subhead">'
        "<h3>Current portfolio</h3>"
        '<div class="op-kv-inline">'
        f"<span>NAV <strong>{nav_text}</strong></span>"
        f"<span>Cash <strong>{cash_text}</strong> ({cash_weight})</span>"
        "</div>"
        "</div>"
    )
    positions = portfolio.get("positions") or []
    if not positions:
        return (
            f'<div class="op-panel-box">{header}'
            '<p class="empty-note">No open positions held at latest close.</p></div>'
        )
    latest_positions = (
        ((item["days"][-1].get("result") or {}).get("positions") or {})
        if item["days"]
        else {}
    )
    rows: list[list[str]] = []
    for pos in positions:
        if not isinstance(pos, dict):
            continue
        sym = str(pos.get("symbol", ""))
        close_val = pos.get("close")
        if close_val is None and isinstance(latest_positions.get(sym), dict):
            close_val = latest_positions[sym].get(
                "close", latest_positions[sym].get("valuation_price")
            )
        weight = pos.get("weight")
        try:
            bar_pct = max(0.0, min(100.0, float(weight) * 100.0)) if weight is not None else 0.0
        except (TypeError, ValueError):
            bar_pct = 0.0
        weight_html = (
            '<div class="w-bar-wrap">'
            f'<span class="w-bar-num">{_escape(_fmt_pct(weight, ratio=True))}</span>'
            '<span class="w-bar-track">'
            f'<span class="w-bar-fill" style="width:{bar_pct:.1f}%;background:{color}"></span>'
            "</span>"
            "</div>"
        )
        shares_val = pos.get("shares") if "shares" in pos else pos.get("quantity")
        rows.append(
            [
                sym,
                "" if shares_val is None else str(shares_val),
                _raw_str(close_val),
                _fmt_cny(pos.get("market_value")),
                weight_html,
            ]
        )
    table_html = _table(
        ["Symbol", "Shares", "Close", "Market value", "Weight"],
        rows,
        raw_cells={4},
    )
    return f'<div class="op-panel-box">{header}{table_html}</div>'


def _render_pending_box(pending: dict) -> str:
    status = str(pending.get("status", "none"))
    if status == "scheduled":
        targets = pending.get("targets") or pending.get("orders") or []
        order_rows = []
        for entry in targets:
            if not isinstance(entry, dict):
                continue
            basis = str(entry.get("estimate_basis", "prior_close"))
            weight_txt = (
                _fmt_pct(entry.get("target_weight"), ratio=True)
                if "target_weight" in entry
                else _raw_str(entry.get("side"))
            )
            lots_or_close = (
                ("" if entry.get("estimated_lots") is None else str(entry.get("estimated_lots")))
                if "estimated_lots" in entry
                else _raw_str(entry.get("prior_close"))
            )
            est_shares = entry.get("estimated_shares")
            order_rows.append(
                [
                    str(entry.get("symbol", "")),
                    weight_txt,
                    "" if est_shares is None else str(est_shares),
                    lots_or_close,
                    f'<span class="mono-tag">{_escape(basis)}</span>',
                ]
            )
        second_col = (
            "Target weight"
            if any(isinstance(e, dict) and "target_weight" in e for e in targets)
            else "Side"
        )
        fourth_col = (
            "Est. lots"
            if any(isinstance(e, dict) and "estimated_lots" in e for e in targets)
            else "Prior close"
        )
        orders_table = (
            _table(
                ["Symbol", second_col, "Est. shares", fourth_col, "Basis"],
                order_rows,
                raw_cells={4},
            )
            if order_rows
            else '<p class="empty-note">No symbol deltas queued.</p>'
        )
        exec_date = pending.get("execution_date")
        sched_meta = f" · Exec {_escape(exec_date)}" if exec_date else ""
        body = (
            '<div class="status-banner scheduled">'
            '<span class="status-pill scheduled">prior_close</span>'
            f"<span>Estimated target holdings{sched_meta}</span>"
            "</div>"
            '<p class="pending-hint">Indicative estimates only — not executable prices or promised fills.</p>'
            f"{orders_table}"
        )
    elif status == "none":
        body = (
            '<div class="status-banner clean">'
            '<span class="status-pill clean">Hold</span>'
            "<span>Clean hold / no rebalance</span>"
            "</div>"
        )
    else:
        reason = _escape(pending.get("reason") or "INSUFFICIENT_EVIDENCE")
        body = (
            '<div class="status-banner warn">'
            f'<span class="status-pill warn">{reason}</span>'
            "<span>Rebalance estimation withheld until evidence recovers.</span>"
            "</div>"
        )
    return (
        f'<div class="side-section" data-pending-status="{_escape(status)}">'
        "<h3>Pending next-open orders</h3>"
        f"{body}"
        "</div>"
    )


def _render_execution_cost_box(item: dict) -> str:
    cost_policy = item["cost_policy"]
    execution = item["execution"]
    tx_bps = cost_policy.get(
        "transaction_cost_bps", execution.get("transaction_cost_bps")
    )
    slip_bps = cost_policy.get("slippage_bps", execution.get("slippage_bps"))
    init_cash = execution.get("initial_cash")
    pool = item["symbols"]
    kv_pairs = [
        ("Transaction cost", f"{_raw_str(tx_bps)} bps"),
        ("Slippage", f"{_raw_str(slip_bps)} bps"),
    ]
    if init_cash is not None:
        kv_pairs.append(("Initial cash", _fmt_cny(init_cash)))
    rules_ver = (
        (execution.get("execution_rules") or {}).get("version")
        if isinstance(execution.get("execution_rules"), dict)
        else None
    )
    if rules_ver:
        kv_pairs.append(("Execution rules", _escape(rules_ver)))
    kv_html = "".join(
        '<div class="kv-item">'
        f'<span class="kv-k">{_escape(label)}</span>'
        f'<span class="kv-v">{val}</span>'
        "</div>"
        for label, val in kv_pairs
    )
    pool_text = ", ".join(str(sym) for sym in pool[:8])
    if len(pool) > 8:
        pool_text += f" (+{len(pool) - 8})"
    pool_html = (
        f'<div class="pool-line"><span>Frozen pool ({len(pool)}):</span> '
        f"<code>{_escape(pool_text)}</code></div>"
        if pool
        else ""
    )
    return (
        '<div class="side-section">'
        "<h3>Single frozen execution cost</h3>"
        f'<div class="kv-grid">{kv_html}</div>'
        f"{pool_html}"
        "</div>"
    )


def _render_fill_ledger(rebalance_history: list[dict]) -> str:
    header = (
        '<div class="op-subhead">'
        "<h3>Whole-lot fill ledger</h3>"
        f'<span class="muted-tag">{len(rebalance_history)} rebalance session(s)</span>'
        "</div>"
    )
    if not rebalance_history:
        return (
            f'<div class="ledger-box">{header}'
            '<p class="empty-note">No rebalances executed inside this ledger window.</p></div>'
        )
    entries = []
    for batch in reversed(rebalance_history):
        fills = [f for f in (batch.get("fills") or []) if isinstance(f, dict)]
        unfilled = [u for u in (batch.get("unfilled") or []) if isinstance(u, dict)]
        fill_rows = []
        for fill in fills:
            side_raw = str(fill.get("side", ""))
            badge_cls = "buy" if side_raw.upper() == "BUY" else "sell"
            qty_val = fill.get("quantity") if "quantity" in fill else fill.get("shares")
            fill_rows.append(
                [
                    str(fill.get("symbol", "")),
                    f'<span class="badge {badge_cls}">{_escape(side_raw)}</span>'
                    if side_raw
                    else "-",
                    "" if qty_val is None else str(qty_val),
                    "" if fill.get("price") is None else str(fill.get("price")),
                    "" if fill.get("fee") is None else str(fill.get("fee")),
                ]
            )
        batch_table = (
            _table(["Symbol", "Side", "Shares", "Price", "Fee"], fill_rows, raw_cells={1})
            if fill_rows
            else '<p class="empty-note">No fills executed on this rebalance date.</p>'
        )
        unfilled_html = ""
        if unfilled:
            items = "; ".join(
                f"{u.get('symbol', '')} ({u.get('status', '')}"
                + (f": {u.get('reason')}" if u.get("reason") else "")
                + ")"
                for u in unfilled
            )
            unfilled_html = f'<p class="pending-hint">Unfilled: {_escape(items)}</p>'
        entries.append(
            '<div class="rebal-entry">'
            '<div class="rebal-entry-head">'
            f'<strong>{_escape(batch.get("execution_date", ""))}</strong>'
            f'<span class="muted-tag">{len(fills)} fill(s) · Fees {_fmt_cny(batch.get("total_fees"))}</span>'
            "</div>"
            f"{batch_table}"
            f"{unfilled_html}"
            "</div>"
        )
    return (
        f'<div class="ledger-box">{header}'
        f'<div class="ledger-scroll">{"".join(entries)}</div></div>'
    )


def _operations(normalized: list[dict]) -> str:
    tabs = [
        '<button class="op-tab active" type="button" data-op-tab="all">All strategies</button>'
    ]
    cards: list[str] = []
    for idx, item in enumerate(normalized):
        rid = _escape(item["release_id"])
        color = _PALETTE[idx % len(_PALETTE)]
        scope = item["scope"].upper()
        scope_cls = "real" if scope == "REAL" else "synth"
        workflow = _escape(item["workflow"])
        tabs.append(
            f'<button class="op-tab" type="button" data-op-tab="{rid}">'
            f'<span class="dot" style="background:{color}"></span>'
            f'{_escape(item["label"])}</button>'
        )
        cards.append(
            f'<article class="op-card panel" data-report-id="{rid}" style="--card-accent:{color}">'
            '<div class="op-card-head">'
            '<div class="op-title-group">'
            f'<span class="dot lg" style="background:{color}"></span>'
            f'<strong>{_escape(item["label"])}</strong>'
            f'<span class="mono-tag">{_escape(item["release_id"][:12])}</span>'
            "</div>"
            '<div class="op-badges">'
            f'<span class="scope-pill {scope_cls}">{_escape(scope)}</span>'
            + (f'<span class="wf-pill">{workflow}</span>' if workflow else "")
            + "</div>"
            "</div>"
            '<div class="split-grid">'
            + _render_holdings(item, color)
            + '<div class="side-box">'
            + _render_pending_box(item["pending_orders"])
            + _render_execution_cost_box(item)
            + "</div>"
            "</div>"
            + _render_fill_ledger(item["rebalance_history"])
            + "</article>"
        )
    return (
        '<section id="operations" class="ops-section">'
        '<div class="section-head">'
        "<div><h2>Operational Snapshot &amp; Execution Ledger</h2>"
        '<p class="section-sub">Latest marked holdings, next-open orders, frozen execution friction, and whole-lot fills.</p></div>'
        f'<div class="op-tabs" role="tablist">{"".join(tabs)}</div>'
        "</div>"
        f'{"".join(cards)}'
        "</section>"
    )


def _top_alerts(normalized: list[dict]) -> str:
    items: list[str] = []
    for item in normalized:
        label = _escape(item["label"])
        for notice in item["scheduler_alerts"] or []:
            if not isinstance(notice, dict):
                continue
            code = _escape(notice.get("code") or "scheduler_alert")
            date = _escape(notice.get("date") or "")
            msg = _escape(notice.get("message") or notice.get("observed_at") or "")
            detail = f"{date}: {code}" + (f" — {msg}" if msg else "")
            items.append(f"<li><strong>{label}</strong> · {detail}</li>")
        for batch in item["rebalance_history"]:
            exec_date = _escape(batch.get("execution_date") or "")
            for order in batch.get("unfilled") or []:
                if not isinstance(order, dict):
                    continue
                st_raw = str(order.get("status") or "")
                rsn_raw = str(order.get("reason") or "")
                if st_raw == "partially_filled" and rsn_raw == "lot_rounding_residual":
                    continue
                sym = _escape(order.get("symbol") or "")
                st = _escape(st_raw)
                rsn = _escape(rsn_raw)
                detail = f"{exec_date}: {sym} {st}" + (f" ({rsn})" if rsn else "")
                items.append(f"<li><strong>{label}</strong> · {detail}</li>")
        for alert in item["alerts"]:
            if not isinstance(alert, dict):
                continue
            detail = f"{_escape(alert.get('date') or '')}: {_escape(alert.get('type') or 'alert')} {_escape(alert.get('detail') or '')}".strip()
            items.append(f"<li><strong>{label}</strong> · {detail}</li>")
    if not items:
        return ""
    return (
        '<div class="alert-banner" role="alert">'
        '<strong>Scheduler &amp; runtime alerts</strong>'
        f"<ul>{''.join(items)}</ul>"
        "</div>"
    )


def _alerts(normalized: list[dict]) -> str:
    sched_rows: list[list[str]] = []
    div_rows: list[list[str]] = []
    ann_rows: list[list[str]] = []
    for item in normalized:
        label = item["label"]
        for notice in item["scheduler_alerts"] or []:
            if not isinstance(notice, dict):
                continue
            sched_rows.append(
                [
                    str(label),
                    str(notice.get("date") or ""),
                    str(notice.get("scope") or ""),
                    str(notice.get("code") or ""),
                    str(notice.get("observed_at") or ""),
                    str(notice.get("message") or ""),
                ]
            )
        for alert in item["alerts"]:
            if not isinstance(alert, dict):
                continue
            sched_rows.append(
                [
                    str(label),
                    str(alert.get("date") or ""),
                    str(alert.get("symbol") or ""),
                    str(alert.get("type") or ""),
                    "",
                    str(alert.get("detail") or ""),
                ]
            )
        if isinstance(item["daily_dividends"], dict):
            for day, div in sorted(item["daily_dividends"].items()):
                if not isinstance(div, dict):
                    continue
                for cat in (
                    "record_entitlements",
                    "entitlements",
                    "payments",
                    "receivables",
                    "booked",
                ):
                    for ev in div.get(cat) or []:
                        if not isinstance(ev, dict):
                            continue
                        div_rows.append(
                            [
                                str(label),
                                str(day),
                                cat,
                                str(ev.get("event_id") or ""),
                                str(ev.get("symbol") or ""),
                                str(ev.get("quantity") or ""),
                                str(ev.get("cash_per_share") or ""),
                                str(ev.get("amount") or ""),
                                str(ev.get("status") or ""),
                            ]
                        )
        if isinstance(item["daily_annotations"], dict):
            for day, detail in sorted(item["daily_annotations"].items()):
                if detail:
                    ann_rows.append([str(label), str(day), str(detail)])

    parts = ["<h3>Scheduler alerts</h3>"]
    if sched_rows:
        parts.append(
            _table(
                ["Strategy", "Date", "Scope", "Code", "Observed", "Detail"],
                sched_rows,
            )
        )
    else:
        parts.append("<p>No scheduler alerts recorded.</p>")

    parts.append("<h3>Dividend events</h3>")
    if div_rows:
        parts.append(
            _table(
                [
                    "Strategy",
                    "Date",
                    "Category",
                    "Event ID",
                    "Symbol",
                    "Quantity",
                    "Cash/share",
                    "Amount",
                    "Status",
                ],
                div_rows,
            )
        )
    else:
        parts.append("<p>No dividend events recorded.</p>")

    if ann_rows:
        parts.append("<h3>Daily halt &amp; anomaly annotations</h3>")
        parts.append(_table(["Strategy", "Date", "Annotation"], ann_rows))

    return "".join(parts)


def render_dashboard(
    reports: list[dict],
    audit_html: str,
    *,
    benchmark: str | None = None,
    interval: dict | None = None,
    summary: str = "",
) -> str:
    """Render the self-contained Shadow Live multi-strategy tracking dashboard."""
    normalized = [_normalize_report(r) for r in reports]
    family_counts = Counter(item["family"] for item in normalized if item["family"])
    for item in normalized:
        if item["has_explicit_label"]:
            continue
        fam = item["family"]
        rid = item["release_id"]
        if fam and family_counts[fam] == 1:
            item["label"] = fam
        elif fam:
            short_rid = rid if len(rid) <= 16 else rid[:8]
            item["label"] = f"{fam} · {short_rid}"
        else:
            item["label"] = rid if len(rid) <= 16 else rid[:12]
    payload = _encoded(normalized, benchmark, interval)
    data_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).replace(
        "</", "<\\/"
    )
    options = "".join(
        f'<option value="{_escape(s["release_id"])}"'
        + (" selected" if s["release_id"] == payload["benchmark_release_id"] else "")
        + f'>{_escape(s["label"])}</option>'
        for s in payload["releases"]
    )
    series_toggles = "".join(
        f'<label class="chip-btn" style="--chip-color:{s["color"]}">'
        f'<input type="checkbox" checked data-series="{_escape(s["release_id"])}">'
        f'<span class="swatch" style="background:{s["color"]}"></span>'
        f'<span>{_escape(s["label"])}</span>'
        "</label>"
        for s in payload["releases"]
    )

    scopes = sorted({item["scope"].upper() for item in normalized if item["scope"] != "unknown"})
    workflows = sorted({item["workflow"] for item in normalized if item["workflow"]})
    badge_parts = scopes + workflows
    badge_text = " · ".join(badge_parts) if badge_parts else "SHADOW"
    has_real = any(s == "REAL" for s in scopes)

    dates = payload["dates"]
    session_count = len(dates)
    if interval and interval.get("start") and interval.get("end"):
        iv_text = f"{interval['start']} .. {interval['end']}"
    elif dates:
        iv_text = f"{dates[0]} .. {dates[-1]}"
    else:
        iv_text = "No sessions"
    pending_sched = sum(
        1
        for s in payload["releases"]
        if (s.get("pending_orders") or {}).get("status") == "scheduled"
    )
    meta_pills = (
        '<div class="meta-pills">'
        f'<span class="meta-pill"><strong>Interval</strong> {_escape(iv_text)}</span>'
        f'<span class="meta-pill"><strong>Sessions</strong> {session_count}</span>'
        f'<span class="meta-pill"><strong>Versions</strong> {len(normalized)}</span>'
        f'<span class="meta-pill"><strong>Pending</strong> {pending_sched} scheduled</span>'
        "</div>"
    )
    summary_section = f'<section class="summary-block panel">{summary}</section>' if summary else ""
    badge_dot_cls = "live-dot real" if has_real else "live-dot"

    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{_CSP}">'
        "<title>Shadow Live Dashboard</title>"
        "</head><body>"
        '<main class="shell">'
        '<header class="top-bar">'
        '<div class="top-title-group">'
        "<h1>Shadow Live</h1>"
        f'<span class="live-badge"><span class="{badge_dot_cls}"></span>{_escape(badge_text)}</span>'
        "</div>"
        '<div class="top-actions">'
        f"{meta_pills}"
        '<button id="theme" type="button">Porcelain · light</button>'
        "</div>"
        "</header>"
        f"{_top_alerts(normalized)}"
        '<section id="kpi-cards" class="cards-grid"></section>'
        '<section class="panel">'
        '<div class="chart-controls">'
        '<div class="ctrl-left">'
        f'<label>Benchmark <select id="benchmark">{options}</select></label>'
        '<label>Curve <select id="curve-mode">'
        '<option value="return" selected>Return %</option>'
        '<option value="nav">Wealth NAV (CNY)</option>'
        "</select></label>"
        '<div class="range-pills" role="group" aria-label="Horizon">'
        '<button type="button" data-horizon="1M" aria-pressed="false">1M</button>'
        '<button type="button" data-horizon="3M" aria-pressed="false">3M</button>'
        '<button type="button" data-horizon="1Y" aria-pressed="false">1Y</button>'
        '<button type="button" data-horizon="All" aria-pressed="true">All</button>'
        "</div>"
        '<label class="rel-toggle"><input id="relative" type="checkbox"> Relative underwater</label>'
        "</div>"
        '<div class="ctrl-right">'
        '<p id="locked-interval" class="meta-text"></p>'
        '<output id="visible-range" class="meta-text"></output>'
        "</div>"
        "</div>"
        f'<div class="chips">{series_toggles}</div>'
        '<div class="charts-stack">'
        '<div class="chart-card">'
        '<div class="fig-head">'
        '<span class="fig-title">1. Cumulative Performance &amp; Wealth</span>'
        '<output id="nav-live" class="fig-vals"></output>'
        "</div>"
        '<div class="canvas-box">'
        '<canvas id="nav-chart" tabindex="0" role="img" aria-label="Cumulative wealth and return chart"></canvas>'
        '<div id="crosshair-tooltip" class="chart-tooltip" hidden></div>'
        "</div>"
        "</div>"
        '<div class="chart-card">'
        '<div class="fig-head">'
        '<span class="fig-title">2. Excess Return vs Benchmark</span>'
        '<output id="excess-live" class="fig-vals"></output>'
        "</div>"
        '<div class="canvas-box">'
        '<canvas id="excess-chart" tabindex="0" role="img" aria-label="Excess return chart"></canvas>'
        "</div>"
        "</div>"
        '<div class="chart-card">'
        '<div class="fig-head">'
        '<span class="fig-title">3. Drawdown &amp; Underwater</span>'
        '<output id="underwater-live" class="fig-vals"></output>'
        "</div>"
        '<div class="canvas-box">'
        '<canvas id="underwater-chart" tabindex="0" role="img" aria-label="Underwater drawdown chart"></canvas>'
        "</div>"
        "</div>"
        "</div>"
        "</section>"
        '<section class="panel">'
        '<div class="panel-head"><h2>Comparison Summary</h2></div>'
        '<div class="table-wrap"><table><thead><tr>'
        "<th>Strategy</th><th>Return</th><th>Excess vs BM</th><th>Max Drawdown</th>"
        "<th>Longest UW (sessions)</th><th>Rel Max UW</th>"
        '</tr></thead><tbody id="metric-body"></tbody></table></div>'
        "</section>"
        f"{_operations(normalized)}"
        f"{summary_section}"
        '<p class="scope-footnote">Shadow valuations reflect persisted close bars and frozen session execution assumptions.</p>'
        '<footer class="audit-zone"><details>'
        "<summary>Audit · release hashes, snapshot lineage, halts, dividends and scheduler alerts</summary>"
        f"{_alerts(normalized)}{audit_html}"
        "</details></footer>"
        "</main>"
        "<style>"
        ":root{"
        "--bg:#f4f5f7;--surface:#ffffff;--surface-2:#f8fafc;--border:#e2e8f0;--border-strong:#cbd5e1;"
        "--ink:#0f172a;--muted:#64748b;--accent:#2563eb;--accent-soft:rgba(37,99,235,.10);"
        "--pos:#059669;--pos-soft:rgba(5,150,105,.12);--neg:#dc2626;--neg-soft:rgba(220,38,38,.12);"
        "--warn:#b45309;--warn-soft:rgba(217,119,6,.12);"
        "--grid:rgba(15,23,42,.08);--zero:rgba(15,23,42,.22);--hover-bg:rgba(255,255,255,.94);"
        "--shadow:0 1px 2px rgba(15,23,42,.05),0 1px 3px rgba(15,23,42,.04);"
        "--mono:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;"
        "--sans:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'PingFang SC','Microsoft YaHei',sans-serif;"
        "color-scheme:light;}"
        ":root[data-theme='dark']{"
        "--bg:#0c0f15;--surface:#131822;--surface-2:#19202d;--border:#242e42;--border-strong:#34415c;"
        "--ink:#edf2f7;--muted:#8fa0b8;--accent:#60a5fa;--accent-soft:rgba(96,165,250,.14);"
        "--pos:#34d399;--pos-soft:rgba(52,211,153,.14);--neg:#fb7185;--neg-soft:rgba(251,113,133,.14);"
        "--warn:#fbbf24;--warn-soft:rgba(251,191,36,.14);"
        "--grid:rgba(148,163,184,.12);--zero:rgba(148,163,184,.28);--hover-bg:rgba(19,24,34,.94);"
        "--shadow:0 2px 6px rgba(0,0,0,.35);"
        "color-scheme:dark;}"
        "*{box-sizing:border-box}"
        "html{background:var(--bg)}"
        "body{max-width:none;margin:0;padding:20px 24px 36px;background:var(--bg);color:var(--ink);"
        "font:13px/1.5 var(--sans);-webkit-font-smoothing:antialiased}"
        ".shell{max-width:1320px;margin:0 auto}"
        "main.shell section{border-top:none;padding:0}"
        "h1,h2,h3,h4{margin:0;letter-spacing:-.015em;color:var(--ink)}"
        ".top-bar{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;"
        "flex-wrap:wrap;padding-bottom:14px;border-bottom:1px solid var(--border);margin-bottom:16px}"
        ".top-title-group{display:flex;align-items:center;gap:10px;flex-wrap:wrap}"
        ".top-title-group h1{font-size:20px;font-weight:700}"
        ".live-badge{display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:999px;"
        "font-size:11px;font-weight:700;letter-spacing:.04em;background:var(--surface);border:1px solid var(--border);"
        "color:var(--ink)}"
        ".live-dot{width:7px;height:7px;border-radius:50%;background:var(--warn)}"
        ".live-dot.real{background:var(--pos);box-shadow:0 0 0 3px var(--pos-soft)}"
        ".top-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}"
        ".meta-pills{display:flex;gap:6px;flex-wrap:wrap}"
        ".meta-pill{display:inline-flex;align-items:center;gap:5px;padding:4px 9px;border-radius:999px;"
        "background:var(--surface);border:1px solid var(--border);font-size:11px;color:var(--muted)}"
        ".meta-pill strong{color:var(--ink);font-weight:600}"
        "button,select{font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--border);"
        "border-radius:8px;padding:5px 10px;cursor:pointer;transition:border-color .15s,background .15s}"
        "button:hover,select:hover{border-color:var(--border-strong)}"
        ".cards-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(215px,1fr));"
        "gap:12px;margin-bottom:16px}"
        ".s-card{position:relative;display:flex;flex-direction:column;gap:8px;text-align:left;width:100%;"
        "padding:12px 14px;border-radius:12px;background:var(--surface);border:1px solid var(--border);"
        "box-shadow:var(--shadow);overflow:hidden}"
        ".s-card::before{content:'';position:absolute;top:0;left:0;right:0;height:3px;background:var(--card-accent,var(--accent))}"
        ".s-card.active{border-color:var(--card-accent,var(--accent));box-shadow:0 0 0 2px var(--accent-soft)}"
        ".sc-top{display:flex;justify-content:space-between;align-items:center;gap:6px}"
        ".sc-name{font-size:13px;font-weight:700;color:var(--ink);display:flex;align-items:center;gap:6px;min-width:0;overflow-wrap:anywhere}"
        ".sc-tag{font:600 10px/1.2 var(--mono);color:var(--muted);background:var(--surface-2);"
        "border:1px solid var(--border);padding:2px 6px;border-radius:999px;white-space:nowrap;flex-shrink:0}"
        ".bm-chip{font:700 10px/1 var(--mono);padding:2px 5px;border-radius:4px;background:var(--accent-soft);color:var(--accent);flex-shrink:0;white-space:nowrap}"
        ".sc-eq{font:700 20px/1.15 var(--mono);font-variant-numeric:tabular-nums;color:var(--ink)}"
        ".sc-metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}"
        ".sc-m-box{background:var(--surface-2);border:1px solid var(--border);border-radius:8px;padding:6px 7px}"
        ".sc-m-lbl{display:block;font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.03em}"
        ".sc-m-val{display:block;margin-top:2px;font:700 12px/1.2 var(--mono);font-variant-numeric:tabular-nums}"
        ".sc-sub-row{display:flex;justify-content:space-between;align-items:center;gap:6px;"
        "padding-top:6px;border-top:1px dashed var(--border);font:500 11px/1.2 var(--mono);color:var(--muted)}"
        ".pos{color:var(--pos)}.neg{color:var(--neg)}.muted{color:var(--muted)}"
        "main.shell section.panel,.panel{background:var(--surface);border:1px solid var(--border);border-radius:12px;"
        "padding:14px 16px;box-shadow:var(--shadow);margin-bottom:16px}"
        ".chart-controls{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;"
        "padding-bottom:10px;border-bottom:1px solid var(--border)}"
        ".ctrl-left,.ctrl-right{display:flex;align-items:center;gap:10px;flex-wrap:wrap}"
        ".ctrl-left label{display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--muted)}"
        ".ctrl-left select{padding:4px 8px;font-size:12px;font-weight:600}"
        ".range-pills{display:inline-flex;gap:3px;padding:2px;border-radius:8px;background:var(--surface-2);border:1px solid var(--border)}"
        ".range-pills button{border:none;background:transparent;padding:3px 9px;font-size:11px;font-weight:600;border-radius:6px;color:var(--muted)}"
        ".range-pills button[aria-pressed='true']{background:var(--surface);color:var(--ink);box-shadow:0 1px 2px rgba(0,0,0,.08)}"
        ".rel-toggle{display:inline-flex;align-items:center;gap:5px;font-size:12px;color:var(--ink);cursor:pointer}"
        ".meta-text{margin:0;font:500 11px/1.3 var(--mono);color:var(--muted)}"
        ".chips{display:flex;gap:8px;flex-wrap:wrap;padding:10px 0 12px}"
        ".chip-btn{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;"
        "background:var(--surface-2);border:1px solid var(--border);font-size:12px;font-weight:600;color:var(--ink);cursor:pointer;user-select:none}"
        ".chip-btn input{margin:0;accent-color:var(--chip-color,var(--accent))}"
        ".swatch{width:8px;height:8px;border-radius:50%;display:inline-block}"
        ".charts-stack{display:flex;flex-direction:column;gap:10px}"
        ".chart-card{background:var(--surface-2);border:1px solid var(--border);border-radius:10px;padding:10px 12px}"
        ".fig-head{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px}"
        ".fig-title{font-size:12px;font-weight:700;color:var(--ink)}"
        ".fig-vals{display:flex;gap:6px;flex-wrap:wrap;align-items:center;font:500 11px/1.2 var(--mono);color:var(--ink)}"
        ".fig-val-pill{display:inline-flex;align-items:center;gap:5px;padding:2px 7px;border-radius:999px;"
        "background:var(--surface);border:1px solid var(--border);color:var(--ink);font-variant-numeric:tabular-nums}"
        ".fig-val-pill .dot{width:6px;height:6px;border-radius:50%}"
        ".canvas-box{position:relative;width:100%}"
        "#nav-chart{width:100%;height:245px;display:block}"
        "#excess-chart,#underwater-chart{width:100%;height:185px;display:block}"
        "canvas:focus{outline:1.5px solid var(--accent);border-radius:6px}"
        ".chart-tooltip{position:absolute;top:8px;right:8px;z-index:5;pointer-events:none;"
        "background:var(--hover-bg);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);"
        "border:1px solid var(--border-strong);border-radius:8px;padding:7px 10px;box-shadow:var(--shadow);"
        "font:500 11px/1.45 var(--mono);color:var(--ink);white-space:pre-wrap;max-width:min(460px,calc(100% - 80px))}"
        ".panel-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}"
        ".panel-head h2,.section-head h2{font-size:15px;font-weight:700;color:var(--ink)}"
        ".section-sub{margin:2px 0 0;font-size:12px;color:var(--muted)}"
        ".table-wrap{width:100%;overflow-x:auto}"
        "table{margin:0;width:100%;border-collapse:collapse;font-size:12px;font-variant-numeric:tabular-nums}"
        "th,td{padding:7px 8px;border-bottom:1px solid var(--border);text-align:left;vertical-align:middle;color:var(--ink)}"
        "td:not(:first-child){text-align:left;font-family:inherit;font-variant-numeric:tabular-nums}"
        "th{font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.03em}"
        "tbody tr:last-child td{border-bottom:none}"
        ".ops-section{margin-top:6px}"
        ".section-head{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;flex-wrap:wrap;margin-bottom:12px}"
        ".op-tabs{display:flex;gap:6px;flex-wrap:wrap}"
        ".op-tab{display:inline-flex;align-items:center;gap:6px;padding:5px 11px;border-radius:999px;font-size:12px;font-weight:600;color:var(--muted);background:var(--surface);border:1px solid var(--border)}"
        ".op-tab.active{background:var(--ink);color:var(--surface);border-color:var(--ink)}"
        ".dot{width:7px;height:7px;border-radius:50%;display:inline-block;flex-shrink:0}"
        ".dot.lg{width:9px;height:9px}"
        "main.shell .op-card{position:relative;overflow:hidden;padding:14px 16px}"
        ".op-card::before{content:'';position:absolute;top:0;left:0;right:0;height:3px;background:var(--card-accent,var(--accent))}"
        ".op-card[hidden]{display:none}"
        ".op-card-head{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;"
        "padding-bottom:10px;border-bottom:1px solid var(--border);margin-bottom:12px}"
        ".op-title-group{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:14px;color:var(--ink)}"
        ".mono-tag{font:500 11px/1.2 var(--mono);color:var(--muted);background:var(--surface-2);"
        "padding:2px 7px;border-radius:6px;border:1px solid var(--border)}"
        ".op-badges{display:flex;gap:6px;flex-wrap:wrap}"
        ".scope-pill,.wf-pill{font:700 10px/1.2 var(--mono);padding:3px 8px;border-radius:999px;border:1px solid var(--border)}"
        ".scope-pill.real{background:var(--pos-soft);color:var(--pos);border-color:transparent}"
        ".scope-pill.synth{background:var(--warn-soft);color:var(--warn);border-color:transparent}"
        ".wf-pill{background:var(--surface-2);color:var(--muted)}"
        ".split-grid{display:grid;grid-template-columns:minmax(0,2.15fr) minmax(290px,1fr);gap:14px;align-items:start}"
        "@media (max-width:960px){.split-grid{grid-template-columns:1fr}}"
        ".op-panel-box,.side-box,.ledger-box{background:var(--surface-2);border:1px solid var(--border);border-radius:10px;padding:12px}"
        ".side-box{display:flex;flex-direction:column;gap:12px}"
        ".side-section h3,.op-subhead h3{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.03em;color:var(--muted)}"
        ".op-subhead{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px}"
        ".op-kv-inline{display:flex;gap:12px;flex-wrap:wrap;font:500 12px/1.2 var(--mono);color:var(--ink)}"
        ".w-bar-wrap{display:flex;align-items:center;gap:8px}"
        ".w-bar-num{min-width:48px;font-family:var(--mono)}"
        ".w-bar-track{flex:1;min-width:54px;height:6px;border-radius:999px;background:var(--border);overflow:hidden}"
        ".w-bar-fill{display:block;height:100%;border-radius:999px}"
        ".status-banner{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:8px 0 6px;font-size:12px;font-weight:600;color:var(--ink)}"
        ".status-pill{font:700 10px/1.2 var(--mono);padding:3px 8px;border-radius:999px}"
        ".status-pill.scheduled{background:var(--accent-soft);color:var(--accent)}"
        ".status-pill.clean{background:var(--pos-soft);color:var(--pos)}"
        ".status-pill.warn{background:var(--warn-soft);color:var(--warn)}"
        ".pending-hint{margin:0 0 8px;font-size:11px;color:var(--muted)}"
        ".badge{display:inline-block;padding:2px 7px;border-radius:999px;font:700 10px/1.2 var(--mono);text-transform:uppercase}"
        ".badge.buy{background:var(--pos-soft);color:var(--pos)}"
        ".badge.sell{background:var(--neg-soft);color:var(--neg)}"
        ".kv-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;margin-top:8px}"
        ".kv-item{background:var(--surface);border:1px solid var(--border);border-radius:7px;padding:6px 8px}"
        ".kv-k{display:block;font-size:10px;color:var(--muted)}"
        ".kv-v{display:block;margin-top:1px;font:600 12px/1.2 var(--mono);color:var(--ink)}"
        ".pool-line{margin-top:8px;font-size:11px;color:var(--muted);word-break:break-word}"
        ".pool-line code{font-family:var(--mono);color:var(--ink)}"
        ".ledger-box{margin-top:12px}"
        ".ledger-scroll{max-height:300px;overflow-y:auto;display:flex;flex-direction:column;gap:8px}"
        ".rebal-entry{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:8px 10px}"
        ".rebal-entry-head{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px;font-size:12px;color:var(--ink)}"
        ".muted-tag{font:500 11px/1.2 var(--mono);color:var(--muted)}"
        ".empty-note{margin:6px 0 0;font-size:12px;color:var(--muted)}"
        ".summary-block .banner{margin:0 0 10px;padding:8px 10px;border-radius:8px;background:var(--warn-soft);color:var(--warn);font-weight:600}"
        ".summary-block .stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;margin-bottom:10px;border-block:1px solid var(--border)}"
        ".summary-block .stats>div{background:var(--surface-2);border:1px solid var(--border);border-radius:8px;padding:8px 10px}"
        ".alert-banner{margin:0 0 14px;padding:10px 14px;border-radius:10px;border:1px solid var(--warn);"
        "background:var(--warn-soft);color:var(--ink);font-size:12px;max-height:140px;overflow-y:auto}"
        ".alert-banner strong{color:var(--warn)}"
        ".alert-banner ul{margin:6px 0 0;padding-left:18px;color:var(--ink)}"
        ".scope-footnote{margin:8px 0 12px;font-size:11px;color:var(--muted)}"
        ".audit-zone{margin-top:8px;background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:10px 14px;color:var(--ink)}"
        ".audit-zone summary{cursor:pointer;font-weight:600;font-size:12px;color:var(--muted)}"
        ".audit-zone details[open] summary{margin-bottom:10px;color:var(--ink)}"
        ".audit-zone svg{background:var(--surface-2)}"
        ".audit-zone .stats{border-block:1px solid var(--border)}"
        ".audit-zone .stats strong{color:var(--ink)}"
        ".audit-zone a{color:var(--accent)}"
        "</style>"
        f'<script id="tracking-data" type="application/json">{data_json}</script>'
        "<script>"
        "const DATA=JSON.parse(document.getElementById('tracking-data').textContent);"
        "const HORIZONS={'1M':1,'3M':3,'1Y':12};"
        "let horizon='All',benchmark=DATA.benchmark_release_id,selected=-1,focusedId='',hoverVisible=false;"
        "const cssVar=(k)=>getComputedStyle(document.documentElement).getPropertyValue(k).trim();"
        "const visibleDates=()=>{"
        "if(!DATA.dates.length||horizon==='All'||!(horizon in HORIZONS))return DATA.dates.slice();"
        "const last=new Date(DATA.dates[DATA.dates.length-1]+'T00:00:00Z');"
        "last.setUTCMonth(last.getUTCMonth()-HORIZONS[horizon]);"
        "const cut=last.toISOString().slice(0,10);"
        "const sliced=DATA.dates.filter((d)=>d>=cut);"
        "return sliced.length?sliced:DATA.dates.slice();};"
        "const rebased=(dates)=>{"
        "const bmRelease=DATA.releases.find((s)=>s.release_id===benchmark);"
        "const bmMap=new Map((bmRelease?.curve||[]).map((p)=>[p.date,p]));"
        "const bmSlice=dates.map((d)=>bmMap.get(d)||null);"
        "const bmBase=bmSlice.find((p)=>p)?.wealth_index||1;"
        "return DATA.releases.map((s)=>{"
        "const sMap=new Map((s.curve||[]).map((p)=>[p.date,p]));"
        "const slice=dates.map((d)=>sMap.get(d)||null);"
        "const base=slice.find((p)=>p)?.wealth_index||1;"
        "let peak=-1,streak=0,longest=0;"
        "const pts=slice.map((p,i)=>{"
        "if(!p)return null;"
        "const idx=p.wealth_index/base;"
        "peak=Math.max(peak,idx);"
        "const uw=(idx/peak-1)*100;"
        "streak=uw<0?streak+1:0;longest=Math.max(longest,streak);"
        "const bmP=bmSlice[i];"
        "const bmIdx=bmP?bmP.wealth_index/bmBase:idx;"
        "return{date:p.date,idx,ret:(idx-1)*100,nav:p.nav,origIdx:p.wealth_index,"
        "excess:bmP?(idx-bmIdx)*100:null,uw,ratio:bmP&&bmIdx?idx/bmIdx:null};});"
        "return{...s,pts,longest};});};"
        "const fmt=(v,u)=>{if(v==null||Number.isNaN(v))return'n/a';const n=Number(v.toFixed(2));return n===0?`0${u}`:`${n>0?'+':''}${n.toFixed(2)}${u}`;};"
        "const fmtCny=(v)=>v==null||Number.isNaN(v)?'n/a':`¥${Number(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})}`;"
        "const fmtNavSigned=(v)=>v==null||Number.isNaN(v)?'n/a':`${v>=0?'+':'-'}¥${Math.abs(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})}`;"
        "const lastPt=(pts)=>{for(let i=pts.length-1;i>=0;i--)if(pts[i])return pts[i];return null;};"
        "const checkedIds=()=>new Set([...document.querySelectorAll('[data-series]:checked')].map((x)=>x.dataset.series));"
        "const padL=65,padR=16,padT=14,padB=24;"
        "function drawChart(id,dates,rows,fn,unit,rebalDates,fillFirst){"
        "const c=document.getElementById(id);"
        "const rect=c.getBoundingClientRect(),dpr=Math.max(1,window.devicePixelRatio||1);"
        "const cssW=Math.max(320,Math.round(rect.width||c.clientWidth||820));"
        "const cssH=Math.max(160,Math.round(rect.height||c.clientHeight||185));"
        "c.width=Math.round(cssW*dpr);c.height=Math.round(cssH*dpr);"
        "const ctx=c.getContext('2d');ctx.setTransform(dpr,0,0,dpr,0,0);"
        "ctx.clearRect(0,0,cssW,cssH);"
        "const w=cssW-padL-padR,h=cssH-padT-padB;"
        "const vals=rows.flatMap((r)=>r.pts.map(fn).filter((v)=>v!=null));"
        "const lo0=vals.length?Math.min(...vals):0,hi0=vals.length?Math.max(...vals):1;"
        "const pad=Math.max((hi0-lo0)*0.12,unit==='CNY'?500:0.4);"
        "const lo=lo0-pad,hi=hi0+pad;"
        "const xFor=(i)=>padL+(dates.length>1?i/(dates.length-1)*w:w/2);"
        "const yFor=(v)=>padT+h-(v-lo)/(hi-lo||1)*h;"
        "const gridCol=cssVar('--grid')||'rgba(15,23,42,.08)';"
        "const zeroCol=cssVar('--zero')||'rgba(15,23,42,.22)';"
        "const inkMuted=cssVar('--muted')||'#64748b';"
        "ctx.font='500 10px ui-monospace,SFMono-Regular,Menlo,monospace';"
        "for(let t=0;t<=4;t++){"
        "const v=lo+(hi-lo)*(t/4),y=yFor(v);"
        "ctx.strokeStyle=gridCol;ctx.lineWidth=1;"
        "ctx.beginPath();ctx.moveTo(padL,y);ctx.lineTo(cssW-padR,y);ctx.stroke();"
        "ctx.fillStyle=inkMuted;ctx.textAlign='right';ctx.textBaseline='middle';"
        "const lbl=unit==='CNY'?`¥${(v/1000).toFixed(1)}k`:`${v.toFixed(1)}${unit.trim()}`;"
        "ctx.fillText(lbl,padL-8,y);}"
        "const zeroVal=unit==='CNY'?null:0;"
        "if(zeroVal!=null&&zeroVal>=lo&&zeroVal<=hi){"
        "const zy=yFor(zeroVal);ctx.save();ctx.setLineDash([4,4]);ctx.strokeStyle=zeroCol;"
        "ctx.beginPath();ctx.moveTo(padL,zy);ctx.lineTo(cssW-padR,zy);ctx.stroke();ctx.restore();}"
        "if(rebalDates&&rebalDates.length&&dates.length>1){"
        "ctx.save();ctx.setLineDash([2,4]);ctx.strokeStyle=gridCol;ctx.lineWidth=1;"
        "rebalDates.forEach((d)=>{const ri=dates.indexOf(d);if(ri>=0){const rx=xFor(ri);ctx.beginPath();ctx.moveTo(rx,padT);ctx.lineTo(rx,padT+h);ctx.stroke();}});"
        "ctx.restore();}"
        "if(dates.length>0){"
        "ctx.fillStyle=inkMuted;ctx.textBaseline='top';"
        "const ticks=dates.length<=6?dates.map((_,i)=>i):[0,Math.floor((dates.length-1)*0.25),Math.floor((dates.length-1)*0.5),Math.floor((dates.length-1)*0.75),dates.length-1];"
        "ticks.forEach((ti,k)=>{const tx=xFor(ti);ctx.textAlign=k===0?'left':k===ticks.length-1?'right':'center';ctx.fillText(dates[ti].slice(5),tx,padT+h+6);});}"
        "const hasFocus=Boolean(focusedId);"
        "rows.forEach((r,idx)=>{"
        "const isFocus=!hasFocus||r.release_id===focusedId;"
        "const coords=[];"
        "r.pts.forEach((p,i)=>{const v=fn(p);if(v!=null)coords.push([xFor(i),yFor(v),i]);});"
        "if(coords.length===0)return;"
        "if(fillFirst&&((hasFocus&&r.release_id===focusedId)||(!hasFocus&&idx===0))){"
        "ctx.save();const g=ctx.createLinearGradient(0,padT,0,padT+h);"
        "g.addColorStop(0,r.color+'2e');g.addColorStop(1,r.color+'03');"
        "ctx.beginPath();coords.forEach(([x,y],k)=>k?ctx.lineTo(x,y):ctx.moveTo(x,y));"
        "ctx.lineTo(coords[coords.length-1][0],padT+h);ctx.lineTo(coords[0][0],padT+h);ctx.closePath();"
        "ctx.fillStyle=g;ctx.fill();ctx.restore();}"
        "ctx.save();ctx.strokeStyle=r.color;ctx.lineWidth=isFocus?(hasFocus?2.8:2.1):1.2;"
        "ctx.globalAlpha=isFocus?1:0.35;ctx.lineJoin='round';ctx.lineCap='round';"
        "ctx.beginPath();let started=false;"
        "r.pts.forEach((p,i)=>{const v=fn(p);if(v==null){started=false;return;}const x=xFor(i),y=yFor(v);if(!started){ctx.moveTo(x,y);started=true;}else ctx.lineTo(x,y);});"
        "ctx.stroke();"
        "if(coords.length===1){ctx.fillStyle=r.color;ctx.beginPath();ctx.arc(coords[0][0],coords[0][1],3.5,0,Math.PI*2);ctx.fill();}"
        "ctx.restore();});"
        "if(selected>=0&&selected<dates.length){"
        "const sx=xFor(selected);"
        "ctx.save();ctx.strokeStyle=zeroCol;ctx.lineWidth=1;ctx.setLineDash([3,3]);"
        "ctx.beginPath();ctx.moveTo(sx,padT);ctx.lineTo(sx,padT+h);ctx.stroke();ctx.restore();"
        "rows.forEach((r)=>{const v=fn(r.pts[selected]);if(v!=null){const sy=yFor(v);"
        "ctx.save();ctx.fillStyle=cssVar('--surface')||'#fff';ctx.strokeStyle=r.color;ctx.lineWidth=2;"
        "ctx.beginPath();ctx.arc(sx,sy,4,0,Math.PI*2);ctx.fill();ctx.stroke();ctx.restore();}});"
        "c.dataset.crosshairDate=dates[selected];}"
        "else{delete c.dataset.crosshairDate;}"
        "c.dataset.sessions=String(dates.length);}"
        "function renderKpis(rows){"
        "const box=document.getElementById('kpi-cards');"
        "box.innerHTML=rows.map((r)=>{"
        "const l=lastPt(r.pts),vs=r.pts.map((p)=>p?.uw).filter((v)=>v!=null);"
        "const worst=vs.length?Math.min(0,...vs):null;"
        "const initNav=l&&l.nav!=null&&l.origIdx>0?l.nav/l.origIdx:null;"
        "const pnl=l&&l.nav!=null&&initNav!=null?l.nav-initNav:null;"
        "const retCls=l==null?'muted':(l.ret>=0?'pos':'neg');"
        "const exCls=l?.excess==null?'muted':(l.excess>=0?'pos':'neg');"
        "const uwCls=worst==null?'muted':(worst<0?'neg':'pos');"
        "const eqText=l?.nav!=null?fmtCny(l.nav):(l?`${l.origIdx.toFixed(4)}x`:'n/a');"
        "const act=focusedId===r.release_id?' active':'';"
        "const bmBadge=r.release_id===benchmark?'<span class=\"bm-chip\">BM</span>':'';"
        "return `<button type=\"button\" class=\"s-card${act}\" data-card-id=\"${r.release_id}\" style=\"--card-accent:${r.color}\">`+"
        "`<div class=\"sc-top\"><span class=\"sc-name\"><span class=\"dot\" style=\"background:${r.color}\"></span>${r.label}${bmBadge}</span>`+"
        "`<span class=\"sc-tag\">${r.workflow||r.release_id.slice(0,8)}</span></div>`+"
        "`<div class=\"sc-eq\">${eqText}</div>`+"
        "`<div class=\"sc-metrics\">`+"
        "`<div class=\"sc-m-box\"><span class=\"sc-m-lbl\">Return</span><span class=\"sc-m-val ${retCls}\">${fmt(l?.ret,'%')}</span></div>`+"
        "`<div class=\"sc-m-box\"><span class=\"sc-m-lbl\">Excess</span><span class=\"sc-m-val ${exCls}\">${fmt(l?.excess,' pp')}</span></div>`+"
        "`<div class=\"sc-m-box\"><span class=\"sc-m-lbl\">Max UW</span><span class=\"sc-m-val ${uwCls}\">${fmt(worst,'%')}</span></div>`+"
        "`</div>`+"
        "`<div class=\"sc-sub-row\"><span>PnL ${fmtNavSigned(pnl)}</span><span>${r.fillCount} fills · ¥${r.totalFees.toFixed(0)}</span></div>`+"
        "`</button>`;"
        "}).join('');"
        "box.querySelectorAll('[data-card-id]').forEach((btn)=>btn.addEventListener('click',()=>{"
        "focusedId=focusedId===btn.dataset.cardId?'':btn.dataset.cardId;render();}));}"
        "function livePills(rows,idx,fn,unit,suffix=''){"
        "if(rows.length===0)return '<span class=\"muted\">No visible series</span>';"
        "return rows.map((r)=>{"
        "const p=idx>=0?r.pts[idx]:lastPt(r.pts);const v=fn(p);"
        "const txt=unit==='CNY'?fmtCny(v):fmt(v,unit);"
        "return `<span class=\"fig-val-pill\"><span class=\"dot\" style=\"background:${r.color}\"></span>${r.label} ${txt}</span>`;"
        "}).join('')+(suffix?`<span class=\"muted-tag\">${suffix}</span>`:'');}"
        "function updateTooltip(dates,rows,idx,mode,relative,show){"
        "const tip=document.getElementById('crosshair-tooltip');"
        "const d=idx>=0&&idx<dates.length?dates[idx]:dates[dates.length-1];"
        "if(!d){tip.hidden=true;tip.textContent='';return;}"
        "const i=idx>=0&&idx<dates.length?idx:dates.length-1;"
        "const lines=[d];"
        "rows.forEach((r)=>{const p=r.pts[i];"
        "if(!p)return;"
        "const navV=mode==='nav'?fmtCny(p.nav):fmt(p.ret,'%');"
        "const exV=fmt(p.excess,' pp');"
        "const uwV=fmt(relative?p.relUw:p.uw,'%');"
        "lines.push(`${r.label}: ${navV} | ${exV} | ${uwV}`);});"
        "tip.textContent=lines.join('\\n');"
        "tip.hidden=!show;}"
        "function render(){"
        "const dates=visibleDates(),rows=rebased(dates),show=checkedIds();"
        "const shown=rows.filter((r)=>show.has(r.release_id));"
        "const mode=document.getElementById('curve-mode').value;"
        "const relative=document.getElementById('relative').checked;"
        "document.getElementById('locked-interval').textContent="
        "DATA.common_interval&&DATA.common_interval.start?`Locked interval: ${DATA.common_interval.start} .. ${DATA.common_interval.end}`:'Interval: All';"
        "document.getElementById('visible-range').textContent=dates.length?`Visible (${dates.length}): ${dates[0]} .. ${dates[dates.length-1]}`:'Visible (0)';"
        "renderKpis(rows);"
        "rows.forEach((r)=>{"
        "let peak=-1;"
        "r.pts.forEach((p)=>{if(!p)return;if(p.ratio==null){p.relUw=null;return;}peak=Math.max(peak,p.ratio);p.relUw=(p.ratio/peak-1)*100;});});"
        "const rebalSet=new Set();shown.forEach((r)=>(r.rebalanceDates||[]).forEach((d)=>rebalSet.add(d)));"
        "const rebalList=[...rebalSet];"
        "const idx=selected>=0&&selected<dates.length?selected:dates.length-1;"
        "drawChart('nav-chart',dates,shown,(p)=>mode==='nav'?p?.nav:p?.ret,mode==='nav'?'CNY':'%',rebalList,true);"
        "drawChart('excess-chart',dates,shown,(p)=>p?.excess,' pp',rebalList,false);"
        "drawChart('underwater-chart',dates,shown,(p)=>relative?p?.relUw:p?.uw,'%',rebalList,false);"
        "document.getElementById('nav-live').innerHTML=livePills(shown,idx,(p)=>mode==='nav'?p?.nav:p?.ret,mode==='nav'?'CNY':'%',mode==='nav'?'CNY':'');"
        "document.getElementById('excess-live').innerHTML=livePills(shown,idx,(p)=>p?.excess,' pp');"
        "document.getElementById('underwater-live').innerHTML=livePills(shown,idx,(p)=>relative?p?.relUw:p?.uw,'%',relative?'relative':'');"
        "updateTooltip(dates,shown,idx,mode,relative,hoverVisible);"
        "document.getElementById('metric-body').innerHTML=rows.map((r)=>{"
        "const l=lastPt(r.pts),vs=r.pts.map((p)=>p?.uw).filter((v)=>v!=null);"
        "const worst=vs.length?Math.min(0,...vs):null;"
        "const relVals=r.pts.map((p)=>p?.relUw).filter((v)=>v!=null);"
        "const relMax=relative&&relVals.length?fmt(Math.min(0,...relVals),'%'):'n/a';"
        "return `<tr><td><span class=\"dot\" style=\"background:${r.color};margin-right:6px\"></span><strong>${r.label}</strong></td>`+"
        "`<td>${fmt(l?.ret,'%')}</td><td>${fmt(l?.excess,' pp')}</td>`+"
        "`<td>${fmt(worst,'%')}</td><td>${r.longest}</td><td>${relMax}</td></tr>`;"
        "}).join('');}"
        "function syncSelection(clientX,canvas){"
        "const dates=visibleDates();if(!dates.length)return;"
        "const rect=canvas.getBoundingClientRect();"
        "const w=Math.max(1,(rect.width||canvas.clientWidth||820)-padL-padR);"
        "const rel=Math.max(0,Math.min(1,(clientX-rect.left-padL)/w));"
        "selected=dates.length>1?Math.round(rel*(dates.length-1)):0;"
        "hoverVisible=true;render();}"
        "['nav-chart','excess-chart','underwater-chart'].forEach((id)=>{"
        "const c=document.getElementById(id);"
        "c.addEventListener('pointermove',(e)=>syncSelection(e.clientX,c));"
        "c.addEventListener('pointerleave',()=>{hoverVisible=false;document.getElementById('crosshair-tooltip').hidden=true;});"
        "c.addEventListener('keydown',(e)=>{"
        "const dates=visibleDates();if(!dates.length)return;"
        "if(e.key==='Home')selected=0;"
        "else if(e.key==='End')selected=dates.length-1;"
        "else if(e.key==='ArrowLeft')selected=Math.max(0,(selected<0?dates.length-1:selected)-1);"
        "else if(e.key==='ArrowRight')selected=Math.min(dates.length-1,(selected<0?0:selected)+1);"
        "else return;e.preventDefault();hoverVisible=true;render();});});"
        "document.querySelectorAll('[data-horizon]').forEach((b)=>b.addEventListener('click',()=>{"
        "horizon=b.dataset.horizon;selected=-1;"
        "document.querySelectorAll('[data-horizon]').forEach((x)=>x.setAttribute('aria-pressed',String(x===b)));"
        "render();}));"
        "document.getElementById('benchmark').addEventListener('change',(e)=>{benchmark=e.target.value;render();});"
        "['curve-mode','relative'].forEach((id)=>document.getElementById(id).addEventListener('change',render));"
        "document.querySelectorAll('[data-series]').forEach((el)=>el.addEventListener('change',render));"
        "document.querySelectorAll('[data-op-tab]').forEach((tab)=>tab.addEventListener('click',()=>{"
        "const target=tab.dataset.opTab;"
        "document.querySelectorAll('[data-op-tab]').forEach((t)=>t.classList.toggle('active',t===tab));"
        "document.querySelectorAll('.op-card').forEach((card)=>{"
        "card.hidden=target!=='all'&&card.dataset.reportId!==target;});}));"
        "document.getElementById('theme').addEventListener('click',()=>{"
        "const root=document.documentElement;"
        "const next=root.dataset.theme==='dark'?'light':'dark';"
        "root.dataset.theme=next;"
        "document.getElementById('theme').textContent=next==='dark'?'Slate Obsidian · dark':'Porcelain · light';"
        "render();});"
        "window.addEventListener('resize',render);"
        "render();"
        "</script></body></html>"
    )


__all__ = ["render_dashboard"]
