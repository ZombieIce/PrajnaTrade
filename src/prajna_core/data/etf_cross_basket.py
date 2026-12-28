"""Compare verified Development receipts over a common scored interval; never replay or fill."""

from collections.abc import Sequence
from html import escape
from math import isfinite

from prajna_core.contracts.schema import session
from prajna_core.data.etf_research_reports import IncompatibleTrials
from prajna_core.data.etf_scoring_window import receipt_sessions

_ACCOUNTS = ("candidate", "benchmark", "buy_hold")
_RETURN_FIELDS = {"unadjusted_price_only": "raw_price_return", "gross_cash_distribution_total_return": "total_return"}
_WINDOW_REASONS = {
    "selected_member_listing": "selected member listed later",
    "first_joint_eligible_session_within_original_open_scope": "first jointly eligible session in the original open range",
    "bounded_by_original_open_scope": "bounded by the original open range",
    "end_limited_by_frozen_or_available_sessions": "end limited by the freeze or available sessions",
    "compute_only_warmup": "pre-scoring sessions used only for warmup",
}


def _require(condition, reason):
    if not condition:
        raise IncompatibleTrials(f"Cross-basket comparison unavailable: {reason}")


def _finite(n):
    return type(n) in (int, float) and isfinite(n)


def _assumptions(report):
    _require(report.get("scope") == "development", "only Development receipts may be compared")
    _require(report.get("data_kind") in ("real", "synthetic"), "unknown data kind")
    _require(report.get("status") == "completed", "completed receipts required; partial trials cannot be ranked")
    options = report.get("options") or {}
    _require(all(_finite(options.get(k)) for k in ("initial_cash", "transaction_cost_bps", "slippage_bps"))
             and options["initial_cash"] > 0 and all(0 <= options[k] < 10000 for k in
                 ("transaction_cost_bps", "slippage_bps")), "missing or invalid costs or initial cash")
    policy = dict(report.get("execution_policy") or {})
    basis = policy.get("return_basis")
    _require(basis in _RETURN_FIELDS, "unverified return basis")
    _require(policy.get("fill") and report.get("execution") and report.get("execution_basis"),
             "missing price or execution assumptions")
    # Different baskets have different event inventories. Their recorded accounting conventions must agree.
    evidence_id = policy.pop("dividend_evidence_id", None)
    proof = report.get("dividend_evidence") or {}
    if evidence_id or proof or basis == "gross_cash_distribution_total_return":
        _require(evidence_id and evidence_id == proof.get("evidence_id") and
                 (basis != "gross_cash_distribution_total_return" or proof.get("complete") is True),
                 "unverified dividend evidence or return basis")
    return {
        "in sample": report.get("in_sample"), "data kind": report["data_kind"], "costs or initial cash": options, "return basis": basis,
        "execution policy": policy, "price execution basis": report["execution_basis"],
        "execution": report["execution"], "valuation policy": report.get("valuation_policy"),
        "limits": report.get("limitations"), "dividend treatment": (proof.get("pay_basis"), proof.get("amount_basis")),
    }


def _calendar(report):
    days = report.get("dev_calendar")
    _require(isinstance(days, list) and days and report.get("score_start") in days, "missing scored calendar")
    try:
        valid = all(session(day, "session") == day for day in days)
    except ValueError:
        valid = False
    _require(valid and days == sorted(set(days)), "invalid or duplicate sessions in scored calendar")
    return days[days.index(report["score_start"]):]


def _warmup_window(report, scored):
    """Only show the recorded prefix when it reconciles with the receipt's frozen dates."""
    warmup, frozen_warmup, frozen_development = (
        report.get(k) for k in ("warmup", "frozen_warmup", "frozen_development")
    )
    if not all(isinstance(axis, list) for axis in (warmup, frozen_warmup, frozen_development)):
        return None
    try:
        # Legacy baskets may have a longer compute-only prefix of the same
        # full calendar. Preserve that established receipt interpretation.
        if "scoring_window" not in report:
            if warmup + scored != frozen_warmup + frozen_development:
                return None
        elif (warmup, scored) != receipt_sessions(frozen_warmup, frozen_development, report):
            return None
        for day in warmup:
            session(day, "recorded warmup session")
    except ValueError:
        return None
    if warmup and (warmup != sorted(set(warmup)) or warmup[-1] >= scored[0]):
        return None
    return {"start": warmup[0] if warmup else None, "end": warmup[-1] if warmup else None, "sessions": len(warmup)}


def _recorded_window(report, scored, common):
    window = report.get("window")
    reasons = window.get("reasons") if isinstance(window, dict) else None
    reasons = [r for r in _WINDOW_REASONS if r in reasons] if isinstance(reasons, list) else []
    limiting = window.get("listing_limiting_members") if "selected_member_listing" in reasons else None
    warmup = _warmup_window(report, scored)
    warmup_status = "not_recorded"
    if "warmup" in report:
        warmup_status = "verified" if warmup is not None else "unverified"
    return {
        "score_start": scored[0], "score_end": scored[-1], "score_sessions": len(scored),
        "before_common_sessions": scored.index(common[0]),
        "after_common_sessions": len(scored) - scored.index(common[-1]) - 1,
        "warmup": warmup, "warmup_status": warmup_status, "reasons": reasons,
        "listing_limiting_members": [s for s in report["symbols"] if s in limiting] if isinstance(limiting, list) else [],
    }


def _interval_account(account, days, common, initial, field):
    _require(account.get("settled") is True and _finite(account.get("metrics", {}).get(field)),
             "account not settled or recorded return basis unavailable")
    curve = account.get("equity_curve")
    _require(isinstance(curve, list) and curve, "NAV curve missing")
    marks = {point["date"]: point for point in curve}
    _require(len(marks) == len(curve) and marks.keys() <= set(days), "unexpected or duplicate NAV session")
    offset = days.index(common[0])
    baseline = days[offset - 1] if offset else None
    needed = ([baseline] if baseline else []) + common
    _require(all(d in marks and _finite(marks[d].get("nav")) and marks[d]["nav"] >= 0
                 and not marks[d].get("valuation_gaps") for d in needed),
             "missing or unreliable NAV in common interval or prior close")
    base = marks[baseline]["nav"] if baseline else initial
    _require(base > 0, "nonpositive initial NAV")
    result = marks[common[-1]]["nav"] / base - 1
    _require(_finite(result), "invalid aligned NAV return")
    return {"variant": account["variant"], "return": result, "baseline": baseline or "initial_cash"}


def compare_baskets(reports: Sequence[dict]) -> dict:
    """Caller reopens all receipts under live grants and verifies shared source/frozen boundary."""
    _require(len(reports) >= 2, "at least two distinct saved receipts are required")
    names = {(r["cycle_id"], r["run_name"]) for r in reports}
    _require(len(names) == len(reports), "name distinct saved receipts")
    basis = _assumptions(reports[0])
    for report in reports[1:]:
        other = _assumptions(report)
        for field in basis:
            _require(other[field] == basis[field], f"different {field}")
    calendars = [_calendar(r) for r in reports]
    first, last = max(d[0] for d in calendars), min(d[-1] for d in calendars)
    _require(first <= last, "no overlapping scored sessions")
    common, *others = [[d for d in days if first <= d <= last] for days in calendars]
    _require(common and all(c == common for c in others), "different calendars inside the common scoring interval")
    trials = []
    for r, days in zip(reports, calendars, strict=True):
        symbols, members, cash = r["symbols"], r["benchmark_members"], r["benchmark_includes_cash"]
        _require(isinstance(symbols, list) and symbols and len(set(symbols)) == len(symbols)
                 and type(cash) is bool and members == [*symbols, *(["CASH"] if cash else [])],
                 "benchmark membership not verified")
        row = {k: r[k] for k in ("run_name", "cycle_id", "version_id", "frozen_id", "research_identity", "symbols",
                                 "score_start", "benchmark_members", "benchmark_includes_cash")}
        row["recorded_window"] = _recorded_window(r, days, common)
        for role in _ACCOUNTS:
            row[role] = _interval_account(r[role], days, common, basis["costs or initial cash"]["initial_cash"],
                                          _RETURN_FIELDS[basis["return basis"]])
        trials.append(row)
    return {
        "status": "completed", "scope": "development", "data_kind": basis["data kind"],
        **({"in_sample": True} if basis["in sample"] else {}),
        "comparison_type": "cross_basket_saved_nav", "scored_calendar": common, "trials": trials,
        "common_window": {"start": common[0], "end": common[-1], "sessions": len(common)},
        "options": basis["costs or initial cash"], "return_basis": basis["return basis"],
        "execution_basis": basis["price execution basis"], "execution_policy": basis["execution policy"],
        "limitations": basis["limits"], "formal_validation_eligible": False, "shadow_eligible": False,
    }


def _dataset_name(trial):
    return (trial["dataset_name"],) if "dataset_name" in trial else ()


def _dataset_rows(trials):
    for trial in trials:
        window = trial["recorded_window"]
        warmup = window["warmup"]
        warmup_text = "not recorded" if window["warmup_status"] == "not_recorded" else "not verifiable"
        if warmup is not None:
            warmup_text = (f"{warmup['start']} to {warmup['end']} ({warmup['sessions']} sessions)"
                           if warmup["sessions"] else "0 sessions")
        reasons = "; ".join(_WINDOW_REASONS[r] for r in window["reasons"]) or "not recorded"
        if limiting := window["listing_limiting_members"]:
            reasons += "; limiting member: " + ", ".join(limiting)
        yield (
            *_dataset_name(trial), trial["cycle_id"], trial["run_name"], trial["version_id"], ", ".join(trial["symbols"]), warmup_text,
            f"{window['score_start']} to {window['score_end']} ({window['score_sessions']} sessions)",
            f"{window['before_common_sessions']} before, {window['after_common_sessions']} after",
            reasons,
        )


def _table(headers, rows):
    return (
        "<table><thead><tr>" + "".join(f"<th>{escape(h)}</th>" for h in headers)
        + "</tr></thead><tbody>"
        + "".join("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in cells) + "</tr>" for cells in rows)
        + "</tbody></table>"
    )


def render_cross_baskets(report: dict) -> str:
    """Offline allowlisted HTML: no scripts, paths, entire receipts or external resources."""
    days, options = report["scored_calendar"], report["options"]
    def label(value):
        return escape(str(value))
    rows = []
    for trial in report["trials"]:
        for role in _ACCOUNTS:
            obs = trial[role]
            members = trial["symbols"] if role == "candidate" else trial["benchmark_members"]
            cells = [*_dataset_name(trial), trial["cycle_id"], trial["run_name"], ", ".join(members), role, obs["variant"],
                     f"{obs['return']:.2%}", obs["baseline"]]
            rows.append(cells)
    named = ("Dataset",) if all("dataset_name" in r for r in report["trials"]) else ()
    frequency_note = (f'Candidate rebalance frequency: {label(report["rebalance_frequency"])}. '
                      if "rebalance_frequency" in report else "")
    headers = (*named, "Study cycle", "Trial", "Members", "Account", "Variant", "Common-window return", "Baseline")
    dataset_headers = (*named, "Study cycle", "Trial", "Data version", "Members", "Warmup", "Recorded scoring",
                       "Sessions outside common interval", "Recorded window reasons")
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; base-uri &#39;none&#39;">'
        '<title>Cross-basket Discovery comparison</title></head><body><main>'
        '<h1>Cross-basket Discovery comparison</h1><p>Private local report; not for publication.</p>'
        f"{'<p>In-sample exploration only.</p>' if report.get('in_sample') else ''}"
        f'<p>{label(report["data_kind"])} Development: {label(days[0])} to {label(days[-1])}, {len(days)} sessions. '
        'Recorded NAV only; earlier holdings are not reset. This is not a new backtest or a ranking.</p>'
        f'<p>{frequency_note}Return basis: {label(report["return_basis"])}; execution: {label(report["execution_basis"])}. '
        f'Initial cash: {label(options["initial_cash"])} CNY; commission: {label(options["transaction_cost_bps"])} bps; '
        f'slippage: {label(options["slippage_bps"])} bps. Each control belongs to its own basket.</p>'
        '<h2>Recorded data inputs</h2><p>Alignment does not change any saved trial or freeze.</p>'
        + _table(dataset_headers, _dataset_rows(report["trials"]))
        + '<h2>Common-window results</h2>' + _table(headers, rows) + '</main></body></html>'
    )
