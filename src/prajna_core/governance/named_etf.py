"""Operator inspection of an existing named Development receipt; never a grant or a market reader."""

from contextlib import contextmanager

from prajna_core.data.etf_personal_comparison import personal_view_inputs, restore_personal_trial
from prajna_core.data.etf_personal_dataset import open_personal_discovery
from prajna_core.registry.packages import load_package, strategies_root


def _disposition(roots, trial):
    if trial["status"] != "completed":
        return "unavailable", "discovery_not_complete"
    policy = trial["execution_policy"]
    if ("dividend_evidence" in trial or policy.get("return_basis") != "unadjusted_price_only"
            or policy.get("cash_dividends") != "excluded"):
        return "unavailable", "not_original_price_only_basis"
    symbols = trial["symbols"]
    members = symbols + (["CASH"] if trial["benchmark_includes_cash"] else [])
    if (len(symbols) < 2 or trial["benchmark_name"] != "monthly_equal_weight"
            or trial["benchmark_members"] != members or trial["benchmark"]["variant"] != "monthly_equal_weight"
            or trial["buy_hold"]["variant"] != "buy_and_hold"):
        return "unavailable", "incompatible_benchmarks"
    # A local package is evidence of its current bytes, not of the interpreter that ran it in the past.
    directory = strategies_root(roots.strategies)
    selected = directory / trial["strategy_id"]
    if selected.parent != directory or selected.name != trial["strategy_id"] or selected.is_symlink():
        return "unavailable", "invalid_selected_strategy"
    package = load_package(selected)
    if package.identity(trial["parameters"]).to_json() != trial["package"]:
        return "unavailable", "restore_original_package_or_parameters"
    if "validation_runtime_sha256" in trial or "validation_execution_proof" in trial:
        # No verifier for named run-time provenance has landed. Never accept attributed caller data.
        return "unavailable", "unrecognized_execution_proof"
    return "requires_discovery_rerun", "missing_contemporaneous_execution_proof"


@contextmanager
def inspect_named_trial(roots, dataset, run, *, version_id=None):
    """Keep checked source rights alive until disclosure; read only metadata and original Development receipt."""
    with open_personal_discovery(roots, dataset, version_id=version_id) as view:
        inputs = personal_view_inputs(view)
        meta = inputs[0]
        trial = restore_personal_trial(roots, view, *inputs, run)
        status, reason = _disposition(roots, trial)
        view.checkpoint()
        yield {
            "status": status, "reason": reason, "authorization": "none",
            "data_kind": trial["data_kind"], "research_identity": trial["research_identity"],
            "dataset_id": meta["dataset_id"], "source_development_end": meta["dev_calendar"][-1],
            "warmup_sessions": len(trial["warmup"]), "scored_sessions": len(trial["development"]),
            "benchmark_members": trial.get("benchmark_members"), "origin_cycle": meta["origin_cycle"],
            "use_history": {"status": "unknown", "count": None},
        }
