"""Allowlisted, offline Chinese dashboard for already restored ETF receipts. No I/O."""

from html import escape
from math import isfinite

from prajna_core.data.etf_robustness import annual_returns, recorded_nav

ROLES = (("candidate", "研究策略"), ("benchmark", "主基准"), ("buy_hold", "买入持有基准"))
MISSING = "未记录"
STYLE = """
.dashboard{--ink:#172b36;color:var(--ink)}.dashboard h2{margin-top:0}
.dashboard .badge{font-size:.85em;color:#49666d}.dashboard input{accent-color:#087f75}
.dashboard label{margin-right:.9em}.dashboard details{margin:.8rem 0}
.dashboard summary{cursor:pointer;font-weight:600}.dashboard .scroll{overflow:auto;max-height:24rem}
.dashboard .plots figure{margin:.7em 0;background:#f4f8f9}.dashboard svg{max-height:18rem}
.dashboard .draw-chart{display:none}#mode-draw:checked~.plots .nav-chart{display:none}
#mode-draw:checked~.plots .draw-chart{display:block}.dashboard th{white-space:nowrap}
"""


def _num(v):
    try:
        return v if type(v) in (float, int) and isfinite(v) else None
    except OverflowError:
        return None


def _display(v, *, pct=False):
    if v is None:
        return MISSING
    if type(v) in (float, int):
        if _num(v) is None:
            return MISSING
        return f"{v:.2%}" if pct else f"{v:,.2f}"
    return escape(str(v)) if isinstance(v, str) else MISSING


def _table(headers, rows):
    return ("<div class=\"scroll\"><table><thead><tr>" + "".join(f"<th>{h}</th>" for h in headers)
            + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{s}</td>" for s in r) + "</tr>" for r in rows)
            + "</tbody></table></div>")


def project(receipt):
    """Extract only displayable, scored receipt facts; never forward raw ledgers to HTML."""
    calendar = receipt["dev_calendar"]
    if list(calendar) != sorted(set(calendar)):
        raise ValueError("Ambiguous scored session sequence")
    dates = tuple(calendar[calendar.index(receipt["score_start"]):])
    allowed, symbols = set(dates), set(receipt["symbols"])
    initial = _num(receipt["options"].get("initial_cash"))
    basis = receipt.get("execution_policy", {}).get("return_basis")
    roles = []
    for key, label in ROLES:
        acc = receipt.get(key)
        if not acc:
            continue
        nav, nav_issue = recorded_nav(acc, dates)
        points = {} if nav_issue else {p["date"]: p for p in acc["equity_curve"]}
        # Duplicate/out-of-window sequences are not usable for the plotted
        # account, even if some points happen to be within the scoring window.
        if nav is None:
            nav = [None] * len(dates)
        peak, draw = initial, []
        for value in nav:
            if peak is None or peak <= 0 or value is None or value < 0:
                # The unobserved peak may be inside this gap; never guess subsequent drawdown.
                peak = None
                draw.append(None)
            else:
                peak = max(value, peak)
                draw.append(value / peak - 1)
        annual = [(row["year"], row["start"], row["through"], row["reason"], row["return"])
                  for row in annual_returns(acc, dates, basis, initial)]
        fills = [(f.get("date"), f.get("symbol"), {"buy": "买入", "sell": "卖出"}.get(f.get("side")),
                  *(_num(f.get(field)) for field in ("quantity", "price", "notional", "fee", "slippage")))
                 for f in acc.get("fills", []) if f.get("date") in allowed and f.get("symbol") in symbols]
        last_shares = points.get(dates[-1], {}).get("shares")
        shares = ([(s, _num(last_shares.get(s))) for s in sorted(symbols)] if isinstance(last_shares, dict) else [])
        signals = [sig for sig in acc.get("signals", []) if sig.get("decision_date") in allowed
                   and isinstance(sig.get("target_weights"), dict)]
        last_signal = max(signals, key=lambda sig: sig["decision_date"]) if signals else {}
        target = [(s, _num(w)) for s, w in sorted(last_signal.get("target_weights", {}).items())
                  if s in symbols or s == "CASH"]
        roles.append(dict(label=label, nav=nav, nav_issue=nav_issue, draw=draw, annual=annual, fills=fills, shares=shares,
                          target=target, decision=last_signal.get("decision_date"),
                          fill_count=len(acc["fills"]) if isinstance(acc.get("fills"), list) else None,
                          fees=_num(acc["metrics"].get("fees")), slippage=_num(acc["metrics"].get("slippage"))))
    return dict(run=receipt["run_name"], identity=receipt.get("research_identity"), dates=dates, roles=roles,
                status=receipt["status"], reason=receipt.get("reason"), benchmark=receipt.get("benchmark_name"),
                members=[s for s in receipt.get("benchmark_members", []) if s in symbols or s == "CASH"],
                includes_cash=receipt.get("benchmark_includes_cash"))


def _chart(series, field, dates):
    label = "净值（元）" if field == "nav" else "回撤（相对历史高点）"
    values = [v for _, role in series for v in role[field] if v is not None]
    if not values:
        return f"<figcaption>{label}：未记录</figcaption>"
    lo, hi = min(values), max(values)
    pad = max(abs(hi) * .01, .0001) if lo == hi else 0
    lo, hi = lo - pad, hi + pad
    lines = []
    for idx, (name, role) in enumerate(series):
        parts, new = [], True
        for j, v in enumerate(role[field]):
            if v is None:
                new = True
                continue
            x = 10 + 780 * j / max(1, len(dates) - 1)
            y = 182 - 175 * (v - lo) / (hi - lo)
            parts.append(f'{"M" if new else "L"}{x:.2f},{y:.2f}' + ("h0" if new else ""))
            new = False
        if parts:
            lines.append(f'<g class="curve-{idx}"><title>{_display(name)} · {role["label"]}</title>'
                         f'<path d="{" ".join(parts)}" stroke="hsl({idx * 137 % 360} 65% 36%)" stroke-width="2" '
                         'stroke-linecap="round" fill="none"/></g>')
    return (f'<figcaption>{label}：{_display(lo, pct=field=="draw")} 至 {_display(hi, pct=field=="draw")}</figcaption>'
            f'<svg viewBox="0 0 800 195" role="img" aria-label="{label}"><path d="M10 7V182H790" fill="none" '
            f'stroke="#adc1c4"/>{"".join(lines)}</svg>')


_UNAVAILABLE = {
    "nav_not_recorded": "未记录净值",
    "duplicate_nav_session": "净值日期重复",
    "nav_outside_scoring_interval": "净值序列超出计分区间",
    "account_not_settled": "账户未完整结算",
    "return_basis_not_verified": "收益口径未核实",
    "initial_nav_not_recorded": "初始净值未记录",
    "recorded_return_unavailable": "回执收益缺失",
    "missing_nav_in_period": "区间估值缺失",
    "invalid_nav_in_period": "区间估值无效",
    "invalid_period_return": "区间收益无效",
}


def _reason(reason):
    return _UNAVAILABLE.get(reason, MISSING) if reason else "—"


def dashboard(views, basis):
    if not views:
        return ""
    dates = views[0]["dates"]
    if not dates or any(v["dates"] != dates for v in views):
        raise ValueError("Incompatible scored calendar for ETF report")
    series = [(v["run"], r) for v in views for r in v["roles"]]
    selectors, rules, details = [], [], []
    states = {"completed": "完整", "partial": "部分", "failed": "失败"}
    state_rows = _table(("回执", "状态", "未完成原因"), (
        (_display(v["run"]), states[v["status"]], _display(v["reason"]) if v["status"] != "completed" else "—")
        for v in views))
    for i, (name, role) in enumerate(series):
        title = f'{_display(name)} · {role["label"]}'
        selectors.append(f'<input id="show-{i}" type="checkbox" checked><label for="show-{i}" '
                         f'style="color:hsl({i * 137 % 360} 65% 36%)">{title}</label>')
        rules.append(f'#show-{i}:not(:checked)~.plots .curve-{i}{{display:none}}')
        years = _table(("年份", "计分起点", "计分终点", "区间收益", "缺失原因"), (
            (_display(y), _display(a), _display(b), _display(r, pct=True), _reason(reason))
            for y, a, b, reason, r in role["annual"]))
        ledger = _table(("成交日", "ETF", "方向", "份数", "模拟成交价", "开盘名义金额", "佣金", "滑点"), (
            tuple(str(x) if type(x) in (int, float) else _display(x) for x in fill) for fill in role["fills"]))
        holdings = "，".join(f"{_display(s)}：{_display(q)} 份" for s, q in role["shares"]) or MISSING
        target = "，".join(f"{_display(s)}：{_display(w, pct=True)}" for s, w in role["target"]) or MISSING
        nav_note = f'<p>净值及回撤未显示：{_reason(role["nav_issue"])}。</p>' if role["nav_issue"] else ""
        details.append(f'<details><summary>{title} · 年度收益、成本与成交明细</summary>'
                       f'{nav_note}'
                       f'<p>账本佣金 {_display(role["fees"])} 元；滑点 {_display(role["slippage"])} 元。</p>'
                       f'{years}<p>最后可核对的信号日：{_display(role["decision"])}；目标权重：{target}。</p>'
                       f'<p>计分期末实际持仓：{holdings}。目标权重是策略意图，不代表实际持仓。</p>'
                       f'<p>回执成交笔数：{_display(role["fill_count"])}；可核对明细：{len(role["fills"])} 笔。'
                       '仅列计分区间已记录的模拟成交；信号不是成交。</p>'
                       + (ledger if role["fills"] else "<p>无可展示的成交明细。</p>") + "</details>")
    basis_label = {"unadjusted_price_only": "价格收益（不含现金分红）",
                   "gross_cash_distribution_total_return": "含现金分红总收益"}.get(basis)
    if basis is None:
        basis_label = "价格收益（旧版回执未记录明确口径，不能作为含息证据）"
    control = next((v for v in views if v["roles"]), views[0])
    members = "、".join(_display(s) for s in control["members"]) or MISSING
    cash = {True: "含现金", False: "不含现金"}.get(control["includes_cash"], MISSING)
    title = "多策略研究对比" if len(views) > 1 else "单策略研究复核"
    return (f'<section class="dashboard"><style>{STYLE}{"".join(rules)}</style><p class="badge">已封存回执 · 只读</p>'
            f'<h2>{title}</h2><p>共同计分区间：{_display(dates[0])} 至 {_display(dates[-1])}，'
            f'共 {len(dates)} 个交易日。收益口径：{basis_label or MISSING}。</p>'
            f'<p>主基准规则：{_display(control["benchmark"])}；对照成员：{members}（{cash}）。</p>'
            '<input id="mode-nav" type="radio" name="chart" checked><label for="mode-nav">净值</label>'
            '<input id="mode-draw" type="radio" name="chart"><label for="mode-draw">回撤</label><br>'
            + "".join(selectors) + '<div class="plots">'
            + '<figure class="nav-chart">' + _chart(series, "nav", dates) + "</figure>"
            + '<figure class="draw-chart">' + _chart(series, "draw", dates) + "</figure></div>"
            + "<p>净值缺失处断线；无法确认历史高点时不推算回撤。年度收益按计分区间分年，不年化；"
              "不完整账户、口径或估值缺失时不填零。仅用于个人探索，不代表真实成交。</p>"
            + state_rows + "".join(details) + "</section>")
