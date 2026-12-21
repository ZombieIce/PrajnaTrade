"""Offline presentation of one verified ETF Discovery receipt or comparison.

The operator owns authorization and publication. This module takes only the
existing result projection and performs no I/O or additional research.
"""

from html import escape
from math import isfinite

_ACCOUNTS = (("candidate", "Candidate"), ("benchmark", "Primary benchmark"), ("buy_hold", "Buy and hold"))
_COLORS = ("#0369a1", "#b45309", "#7e22ce")
_MISSING = "Not recorded"
_METRICS = (
    ("max_drawdown", "Maximum drawdown", True),
    ("annualized_volatility", "Annualized volatility", True),
    ("turnover", "Turnover", True),
    ("fees", "Commission (CNY)", False),
    ("slippage", "Slippage (CNY)", False),
)

_STYLE = """
:root{color-scheme:light;font:16px system-ui,sans-serif;color:#172033;background:#f5f7fb}
body{margin:auto;max-width:75rem;padding:2rem}
h1,h2,h3{line-height:1.25}section,figure,header{background:white;margin:1rem 0;padding:1.25rem;border-radius:.7rem}
dl{display:grid;grid-template-columns:13rem 1fr;gap:.35rem}dd{margin:0;overflow-wrap:anywhere}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:.55rem;border-bottom:1px solid #dce2eb}
svg{display:block;width:100%;height:auto;margin:.75rem 0}
p{line-height:1.5}.muted{color:#475569}
@media(max-width:45rem){body{padding:.5rem}dl{grid-template-columns:1fr}section{overflow:auto}}
"""


def _text(value):
    return _MISSING if value is None else escape(str(value))


def _numeric(value):
    return type(value) in (int, float) and isfinite(value)


def _number(value, pct=False):
    if not _numeric(value):
        return _MISSING
    return f"{value:.2%}" if pct else f"{value:,.2f}"


def _bps(value):
    return f"{value:g} bps" if _numeric(value) else _MISSING


def _members(items):
    return ", ".join(map(_text, items)) if items else _MISSING


def _tag_bodies(tag, items):
    return "".join(f"<{tag}>{item}</{tag}>" for item in items)


def _meta(items):
    return "<dl>" + "".join(f"<dt>{heading}</dt><dd>{value}</dd>" for heading, value in items) + "</dl>"


def _table(headers, rows):
    body = "".join(
        f'<tr><th scope="row">{row[0]}</th>{_tag_bodies("td", row[1:])}</tr>' for row in rows
    )
    return f'<table><thead><tr>{_tag_bodies("th", headers)}</tr></thead><tbody>{body}</tbody></table>'


def _returns(report):
    basis = report.get("execution_policy", {}).get("return_basis")
    if basis == "gross_cash_distribution_total_return":
        return ("Gross total return (recorded cash distributions)",
                (("total_return", "Gross total return", True),
                 ("raw_price_return", "Price contribution on same fills", True)))
    if basis in (None, "unadjusted_price_only"):
        return ("Price return only (cash distributions excluded)",
                (("raw_price_return", "Price return", True),))
    return "Return basis not supported by this view", ()


def _account_table(report, return_metrics):
    rows = []
    columns = (*return_metrics, *_METRICS)
    for key, name in _ACCOUNTS:
        account = report.get(key)
        if account is None:
            continue
        metrics = account["metrics"]
        trade_count = account.get("trades", len(account.get("fills", ())))
        rows.append((name, "Settled" if account["settled"] else "Incomplete",
                     *(_number(metrics.get(field), pct) for field, _, pct in columns), _text(trade_count)))
    if not rows:
        return "<p>No account results recorded.</p>"
    return _table(("Account", "Account status", *(label for _, label, _ in columns), "Simulated fills"), rows)


def _draw_path(values, low, span):
    pieces, start = [], True
    width = max(1, len(values) - 1)
    for i, value in enumerate(values):
        if not _numeric(value):
            start = True
            continue
        x, y = 32 + i * 736 / width, 206 - (value - low) * 184 / span
        if start:
            # Include a short round-ended stroke for a one-session segment.
            pieces.append(f"M{x:.2f},{y:.2f}h0")
        else:
            pieces.append(f"L{x:.2f},{y:.2f}")
        start = False
    return " ".join(pieces)


def _nav_chart(report):
    dates = report["dev_calendar"]
    series = []
    for key, label in _ACCOUNTS:
        account = report.get(key, {})
        by_date = {point["date"]: point.get("nav") for point in account.get("equity_curve", ())}
        series.append((label, [by_date.get(date) for date in dates]))
    numbers = [value for _, values in series for value in values if _numeric(value)]
    if not numbers:
        return "<figure><figcaption>Recorded Development NAV</figcaption><p>Not recorded.</p></figure>"
    low, high = min(numbers), max(numbers)
    if low == high:
        low, high = low - max(1, abs(low) / 100), low + max(1, abs(low) / 100)
    paths, legend = [], []
    for (label, values), color in zip(series, _COLORS, strict=True):
        path = _draw_path(values, low, high - low)
        if path:
            paths.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round"/>')
            legend.append(f'<li><strong style="color:{color}">{label}</strong>: '
                          f'last session {_number(values[-1])} CNY</li>')
    svg = ('<svg viewBox="0 0 800 225" role="img" aria-labelledby="chart-title">'
           '<title id="chart-title">Recorded Development NAV, by trading session</title>'
           '<path d="M32 22V206H768" stroke="#94a3b8" fill="none"/>' + "".join(paths) + "</svg>")
    return ("<figure><figcaption>Recorded Development NAV (CNY)</figcaption>" + svg
            + f'<p>{_text(dates[0])} to {_text(dates[-1])}; vertical scale '
              f'{_number(low)} to {_number(high)} CNY. Lines break on missing valuations.</p>'
            + "<ul>" + "".join(legend) + "</ul></figure>")


def _trial_view(trial, columns):
    status = f'<p>Result: {_text(trial["status"])}</p>'
    detail = (f'<p>Recorded issue: {_text(trial["reason"])}</p>' if trial.get("reason") else "")
    excess = [(label, f"{trial[key] * 100:.2f} pp") for key, label in (
        ("excess_vs_benchmark", "Recorded excess vs primary benchmark"),
        ("excess_vs_buy_hold", "Recorded excess vs buy and hold"),
    ) if _numeric(trial.get(key))]
    return ("<section>" + f'<h2>{_text(trial["label"])} — {_text(trial["run_name"])}</h2>'
            + f'<p>Strategy: {_text(trial["strategy_id"])}</p>' + status + detail + _account_table(trial, columns)
            + (_meta(excess) if excess else "") + "</section>")


def _robustness_periods(trial):
    annual_rows, rolling_rows = [], []
    for key, account in _ACCOUNTS:
        if key not in trial.get("accounts", {}):
            continue
        periods = trial["accounts"][key]
        annual_rows.extend(
            (account, _text(row["year"]), _text(row["start"]), _text(row["through"]),
             _text("Edge year" if row["coverage"] == "edge_year" else "Interior span"),
             _number(row["return"], True), _text(row["reason"]) if row["reason"] else "—")
            for row in periods["annual"]
        )
        for window in periods["rolling"]:
            count = _text(window["window_sessions"])
            if not window["observations"]:
                rolling_rows.append((account, count, "—", "—", _MISSING, "Insufficient scored sessions"))
            else:
                rolling_rows.extend(
                    (account, count, _text(row["start"]), _text(row["through"]),
                     _number(row["return"], True), _text(row["reason"]) if row["reason"] else "—")
                    for row in window["observations"]
                )
    label = f'<h3>{_text(trial["run_name"])}</h3>'
    if not annual_rows and not rolling_rows:
        return label + f'<p>Result: {_text(trial["status"])}; {_text(trial.get("reason"))}.</p>'
    return (
        label + "<h4>Annual returns (not annualized)</h4>"
        + _table(("Account", "Year", "From", "Through", "Coverage", "Return", "Unavailable reason"), annual_rows)
        + "<h4>20/60/120-session rolling returns at scored month ends</h4>"
        + _table(("Account", "Sessions", "From", "Through", "Return", "Unavailable reason"), rolling_rows)
    )


def _robustness_grid(robustness):
    measures = (
        ("return", "Return", True), ("max_drawdown", "Maximum drawdown", True),
        ("turnover", "Turnover", True), ("fees", "Commission (CNY)", False), ("slippage", "Slippage (CNY)", False),
    )
    rows = []
    for number, family in enumerate(robustness["families"], start=1):
        definition = family["definition"]
        name = f'{number}. {_text(definition["strategy_id"])} ({_text(definition["template"])})'
        rows.extend(
            (name, _text(cell["window"]), _text(cell["frequency"]),
             "Not observed" if cell["status"] == "not_observed" else _text(cell["status"]),
             _members(cell["runs"]),
             *(_number((cell["outcomes"] or {}).get(key), pct) for key, _, pct in measures))
            for cell in family["cells"]
        )
    grid = _table(("Recorded family", "Window", "Frequency", "Result", "Named runs",
                   *(label for _, label, _ in measures)), rows) if rows else "<p>No classified configurations.</p>"
    ungrouped = robustness["ungrouped"]
    if ungrouped:
        grid += "<p>Outside the parameter grid: " + ", ".join(
            f'{_text(row["run_name"])} ({_text(row["reason"])})' for row in ungrouped
        ) + ".</p>"
    return ("<h3>Parameter coverage</h3>" + grid
            + "<p>Not observed means not included in this comparison. Parameter-only effects are unavailable: "
              "the exact strategy worker runtime cannot be verified from saved receipts.</p>")


def _robustness_view(robustness):
    scoring = robustness["scoring"]
    return (
        '<section><h2>Recorded parameter robustness</h2>'
        + _meta((
            ("Scored calendar", f'{_text(scoring["start"])} to {_text(scoring["through"])} '
                                f'({_text(scoring["sessions"])} sessions)'),
            ("Compute-only warmup sessions", _text(scoring["compute_only_warmup_sessions"])),
            ("Verified return basis", _text(robustness["return_basis"])),
        ))
        + "<p>Descriptive Discovery results, not rankings or a strategy recommendation.</p>"
        + _robustness_grid(robustness)
        + "".join(_robustness_periods(trial) for trial in robustness["observed_trials"])
        + "</section>"
    )


def render(report, *, comparison):
    """Render an allowlisted operator view; do not embed the source JSON."""
    if (report["scope"] != "development" or report["data_kind"] not in ("real", "synthetic")
            or report["status"] not in ("completed", "partial", "failed")):
        raise ValueError("Not an ETF Discovery report")
    basis, columns = _returns(report)
    options = report["options"]
    start, end = report["score_start"], report["dev_calendar"][-1]
    costs = _meta((
        ("Initial cash (CNY)", _number(options.get("initial_cash"))),
        ("Configured commission", _bps(options.get("transaction_cost_bps"))),
        ("Configured slippage", _bps(options.get("slippage_bps"))),
    ))
    metadata = _meta((
        ("Data kind", _text(report["data_kind"])), ("Scope", "development"),
        ("Scored interval", f"{_text(start)} to {_text(end)}"),
        ("ETF basket", _members(report["symbols"])),
        ("Primary benchmark rule", _text(report.get("benchmark_name"))),
        ("Primary benchmark members", _members(report.get("benchmark_members"))),
        ("Benchmark includes CASH", {True: "Yes", False: "No"}.get(report.get("benchmark_includes_cash"), _MISSING)),
        ("Data version", _text(report["version_id"])), ("Frozen cycle", _text(report["cycle_id"])),
        ("Return basis", basis), ("Execution", _text(report["execution"])),
        ("Recorded limits", _members(report.get("limitations"))),
    ))
    warnings = "<p>Simulated execution only; opening-price proxies do not establish actual fills.</p>"
    income = report.get("dividend_evidence", {})
    if income.get("tier") == "personal_research_only":
        warnings += "<p>Personal research income, not strict reviewed evidence or Formal Validation. The two Sina sources are not independent.</p>"
        for symbol, row in income["coverage"].items():
            if row["status"] == "incomplete":
                warnings += "<p>" + ": ".join((_text(symbol), _text(row["from"]), _text(row["through"]), _members(row["reasons"]))) + "</p>"
    if income.get("complete") is False:
        warnings += "<p>Dividend evidence is incomplete; no total-return claim is made.</p>"
    if report.get("execution_policy", {}).get("return_basis") == "gross_cash_distribution_total_return":
        warnings += "<p>Price contribution uses the same fills less recorded entitlement, not a separate backtest.</p>"
    if comparison:
        detail = "".join(_trial_view(trial, columns) for trial in report["trials"])
        detail += ("<p>Comparison receipts contain summary metrics, not daily NAV. "
                   "Open a named trial to see its recorded chart.</p>")
        if "parameter_robustness" in report:
            detail += _robustness_view(report["parameter_robustness"])
    else:
        detail = _trial_view(report, columns) + _nav_chart(report)
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" '
        'content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
        f'<title>ETF Discovery research report</title><style>{_STYLE}</style></head><body><main>'
        '<header><h1>ETF Discovery research report</h1><p>Private local report; not for publication.</p>'
        f"<p>Result: {_text(report['status'])}</p>{metadata}{warnings}"
        f"</header><section><h2>Recorded cost settings</h2>{costs}</section>{detail}"
        '<section><h2>Unavailable in this view</h2><p class="muted">'
        "Sharpe, Sortino, Calmar, information ratio, tracking error, return heatmaps, drawdown duration, "
        "and risk or return contributions are not reported here. Missing receipt values read "
        "“Not recorded,” never zero. Use the default JSON output for available receipt detail."
        "</p></section></main></body></html>"
    )
