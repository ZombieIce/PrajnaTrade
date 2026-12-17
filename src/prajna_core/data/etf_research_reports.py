"""Private, grant-bound portfolio trials. Comparisons never replay or resplit."""

from prajna_core.contracts.schema import sha256_text
from prajna_core.data import etf_threshold_reports as store

_SCHEMA = "native_etf_portfolio_v1"

_COMMON = ("scope", "data_kind", "version_id", "cycle_id", "frozen_id", "symbols", "warmup",
           "dev_calendar", "score_start", "options", "benchmark_includes_cash", "execution", "limitations")
_ACCOUNTS = ("candidate", "benchmark", "buy_hold")


def _summary(report):
    row = {k: report[k] for k in ("run_name", "label", "strategy_id", "parameters", "research_identity", "status")}
    row.update(validation_overlap_status=report.get("validation_overlap_status", "unknown"),
               validation_overlap_count=report.get("validation_overlap_count"))
    if row["status"] == "failed":
        return {**row, "reason": report["reason"]}
    for key in _ACCOUNTS:
        account = report[key]
        row[key] = {
            "metrics": account["metrics"], "settled": account["settled"],
            "trades": len(account["fills"]), "attempts": len(account["order_attempts"]),
            **{field: account[field] for field in ("reason", "valuation_issues", "risk_windows", "share_changes")
               if field in account},
        }
    basis = "total_return" if report.get("execution_policy", {}).get("return_basis") == "gross_cash_distribution_total_return" else "raw_price_return"
    gains = {key: row[key]["metrics"][basis] for key in _ACCOUNTS}
    if report["status"] != "completed" or any(not row[k]["settled"] or gains[k] is None for k in _ACCOUNTS):
        row["status"] = "partial"
    else:
        for key in ("benchmark", "buy_hold"):
            row[f"excess_vs_{key}"] = gains["candidate"] - gains[key]
    return row


def compare_trials(reports):
    """No cross-version ranking, survivor filtering, or reinterpretation of old fees."""
    common, policy, names, trials = None, None, set(), []
    for report in reports:
        basis = {key: report[key] for key in _COMMON}
        # Old trials can still be reopened and compared together, but have
        # no proof of which share events (if any) were applied.
        basis.update({k: report[k] for k in ("share_events", "valuation_policy", "dividend_evidence") if k in report})
        if common is None:
            common = basis
        if report["run_name"] in names or common != basis:
            raise ValueError("Compare distinct runs with matching frozen inputs, costs and controls")
        names.add(report["run_name"])
        if report["status"] != "failed":
            rules = {key: report[key] for key in ("execution_basis", "execution_policy", "benchmark_members")}
            if policy is not None and policy != rules:
                raise ValueError("Different ETF pricing assumptions or controls")
            policy = rules
        trials.append(_summary(report))
    if len(trials) < 2:
        raise ValueError("Compare at least two trials")
    return {
        **common, **(policy or {}), "trials": trials, "formal_validation_eligible": False, "shadow_eligible": False,
        "status": "completed" if all(t["status"] == "completed" for t in trials) else "partial",
    }


def trial_path(roots, cycle, name):
    return store.operator_trial_path(roots, cycle, name, portfolio=True)


def _verify(report, path, binding):
    if (report["scope"] != "development" or report["data_kind"] not in {"real", "synthetic"}
            or report["run_name"] != path.name or report["cycle_id"] != binding["cycle_id"]
            or report["status"] not in {"completed", "partial", "failed"}):
        raise ValueError("Unexpected portfolio report")
    sha256_text(report["research_identity"], "ETF portfolio identity")
    if report["status"] == "failed":
        if not report["reason"] or any(key in report for key in _ACCOUNTS):
            raise ValueError("Invalid failed trial")
    elif _summary(report)["status"] != report["status"]:
        raise ValueError("Incomplete account cannot be a completed trial")


def save(path, report, binding, checkpoint):
    _verify(report, path, binding)
    store.seal_trial(path, report, binding, checkpoint, schema=_SCHEMA)


def restore(path, binding, checkpoint):
    report = store.reopen_trial(path, binding, checkpoint, schema=_SCHEMA)
    _verify(report, path, binding)
    checkpoint()
    return report
