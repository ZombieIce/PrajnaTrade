"""Trusted observed-only operator replay, separate from archived authority policies."""

from dataclasses import replace

from prajna_core.adapters.decision_runtime import PackageDecision
from prajna_core.adapters.observed_decisions import ObservedDecisionGroups
from prajna_core.adapters.observed_replay import ObservedPanel, run_observed
from prajna_core.adapters.research_replay import history_counts
from prajna_core.contracts import StrategyCodeIdentity
from prajna_core.contracts.schema import digest, text
from prajna_core.data.development import OBSERVED_AXIS, OBSERVED_LIMITS, visible_rows
from prajna_core.data.history_build import read_history_build
from prajna_core.market.pit import observed_signal_cutoff
from prajna_core.registry import (
    IsolationUnavailable,
    PluginExecutionError,
    RestrictedRunner,
    RunnerLimits,
)
from prajna_core.registry.worker_protocol import WorkerLimitExceeded

from .observed_freeze import frozen_summary, restore_package


def validation_panel(lake, bundle):
    """Check the full Build, then expose only the authorized calendar to the daily ledger."""
    candidate = bundle["candidate"]
    snapshot = candidate["data_snapshot"]
    build, source = read_history_build(lake, snapshot["build_id"], observed=True)
    calendar = snapshot["trading_calendar"]
    symbols = candidate["execution_rules"]["symbol_order"]
    split = snapshot["split_descriptor"]
    scoring = set(frozen_summary(bundle)["scoring_sessions"])
    tables = {**build["rows"], "calendar": [{"date": day, "basis": "observed"} for day in calendar]}
    trailing = {key: [row for row in rows if row["date"] in scoring] for key, rows in tables.items()}
    if (
        build["snapshot_id"] != snapshot["snapshot_id"] or source["date_axis"] != OBSERVED_AXIS
        or source["universe"] != symbols or source["formal_validation_eligible"] is not False
        or not (source["data_kind"] == build["data_kind"] == candidate["runtime_identity"]["data_kind"])
        or set(calendar) - set(source["calendar"]) or digest(trailing) != split["trailing_hash"]
        or tables["dividend_facts"] or tables["corporate_actions"]
    ):
        raise ValueError("Build or Validation rows do not match the frozen observed split")
    raw = visible_rows(tables["raw_bars"], calendar, daily=False, include_status=False)
    bars = {(row["date"], row["symbol"]): row for row in raw}
    levels = {(row["date"], row["symbol"]): row for row in tables["derived"]
              if row["role"] == "retrospective_valuation_only" and (row["date"], row["symbol"]) in bars}
    if len(bars) != len(raw) or any(symbol not in symbols for _, symbol in bars):
        raise ValueError("Invalid observed Validation rows")
    return ObservedPanel(
        tuple(calendar), tuple(symbols), bars,
        {key: row["adjusted_close"] for key, row in levels.items()},
        {key: row["adjusted_open"] for key, row in levels.items() if row.get("adjusted_open") is not None},
    )


def _compare(panel, package, bundle, runner, authorization_id):
    summary = frozen_summary(bundle)
    sessions = summary["scoring_sessions"]
    schedule = summary["execution_rules"]["schedule"]
    counts = history_counts(package)
    index = panel.dates.index(sessions[0]) - 1
    prior = panel.dates[index]
    history, _ = panel.decision_inputs(index, observed_signal_cutoff(prior, schedule), counts.get("bars", 0))
    decision = PackageDecision(
        package, summary["parameters"], expected_identity=StrategyCodeIdentity(**summary["strategy_code_identity"]),
        runner=runner, observed_sparse_bars=True,
    )
    groups = package.manifest.schedule_policy.get("observed_decision_groups")
    options = {**summary["cost_rules"], "schedule": schedule, "score_start": sessions[0]}
    with decision.replay() as worker:
        strategy = run_observed(
            panel, decision=worker, benchmark=None, history_counts=counts,
            decision_groups=ObservedDecisionGroups(groups, panel.symbols) if groups is not None else None, **options,
        )
        benchmark = run_observed(panel, decision=None, benchmark=package.manifest.benchmark, history_counts={}, **options)
    complete = all(side["metrics"]["complete_interval"] for side in (strategy, benchmark))
    for side in (strategy, benchmark):
        if [point["date"] for point in side["equity_curve"]] != sessions:
            raise ValueError("Incomplete Validation session coverage")
        side.update(scope="validation", data_kind=summary["data_kind"])
    return {
        **summary, "status": "completed" if complete else "blocked", "authorization_id": authorization_id,
        "prior_close": prior, "warmup_sessions": {key: [row["session"] for row in rows] for key, rows in history.items()},
        "candidate": strategy, "benchmark": benchmark, "limits": list(OBSERVED_LIMITS),
        "execution_basis": "observed_open_proxy", "opening_eligibility": "unverified",
        "return_basis": "retrospective_backward_adjusted_holding_endpoint_difference",
        "comparison": {
            "rank_eligible": complete,
            "relative_return": (
                strategy["metrics"]["total_return"] - benchmark["metrics"]["total_return"] if complete else None
            ),
        },
    }


def validate(roots, store, identity, authorization_id, *, limits=None, acknowledge_overlap=False):
    text(authorization_id, "authorization_id")
    bundle = store.bundle(identity)
    if bundle["candidate"]["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1":
        from .named_validation import execute_named_validation

        if limits:
            raise ValueError("Named Validation does not support budget overrides")
        return execute_named_validation(roots, store, identity, authorization_id,
                                        acknowledge_overlap=acknowledge_overlap)
    package = restore_package(roots.root, bundle)
    defaults = RunnerLimits.compute_defaults() if package.environment else RunnerLimits()
    runner = RestrictedRunner(replace(defaults, **(limits or {})))
    try:
        # The pre-debit OS probe is not a strategy decision.
        RestrictedRunner().check_available()
    except IsolationUnavailable as error:
        return {
            "status": "error", "stage": "strategy_preflight", "error": str(error),
            "next_action": "Retry this command on an authorized host; keep OS isolation enabled.",
        }
    cached, usage = store.reserve(bundle, authorization_id, acknowledge_overlap=acknowledge_overlap)
    if usage.get("status") == "warning":
        return usage
    if cached:
        report = store.report(cached)
    else:
        stage = "validation_read"
        try:
            panel = validation_panel(roots.data.resolve() / "market_data", bundle)
            stage = "validation_execution"
            result = _compare(panel, package, bundle, runner, authorization_id)
        except (ArithmeticError, LookupError, OSError, RuntimeError, TypeError, ValueError) as error:
            # Only the restricted runner's sanitized errors may cross the operator boundary.
            failure = {
                "status": "error", "stage": stage, "authorization_id": authorization_id, "use_retained": True, **usage,
                "scope": "validation", "data_kind": bundle["candidate"]["runtime_identity"]["data_kind"],
                "error": str(error) if isinstance(error, PluginExecutionError) else "Frozen Validation inputs or replay failed",
            }
            if isinstance(error, WorkerLimitExceeded):
                return {
                    **failure, "worker_limit": error.detail,
                    "next_action": "Review --worker-limits, then retry with the same authorization ID.",
                }
            return {**failure, "next_action": "Restore verified inputs and retry with the same authorization ID."}
        report = store.publish({**result, **usage})
    return {key: report[key] for key in (
        "status", "scope", "data_kind", "candidate_digest", "strategy_id", "variant", "cycle_id",
        "authorization_id", "validation_receipt_id", "report_id", "comparison", "use_number", "warnings",
    ) if key in report}
