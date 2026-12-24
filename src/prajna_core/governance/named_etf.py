"""Operator inspection of an existing named Development receipt; never a grant or a market reader."""

import base64
from contextlib import ExitStack, closing, contextmanager

from prajna_core.contracts.schema import digest, number
from prajna_core.data.etf_personal_comparison import personal_view_inputs, restore_personal_trial
from prajna_core.data.etf_personal_dataset import open_personal_discovery
from prajna_core.registry.packages import load_package, strategies_root
from prajna_core.workspace.installed_runtime import (
    personal_validation_runtime,
    validation_runtime_pin,
)


def _disposition(roots, trial, *, personal_validation=False):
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
    if personal_validation:
        # The original receipt identifies the static source and parameters.
        # Without an old compute lock, an additional dependency environment
        # is not the same configuration; the fixed price-only slice needs
        # no such environment and makes no claim about its historical runtime.
        if "requirements.txt" in package.sources:
            return "unavailable", "original_compute_lock_not_established_for_personal_validation"
        package.verified_library()
        if not _personal_rules(trial):
            return "unavailable", "original_personal_economic_rules_not_established"
        for key, variant in (("candidate", trial["strategy_id"]), ("benchmark", "monthly_equal_weight"),
                             ("buy_hold", "buy_and_hold")):
            row = trial[key]
            if (not row["settled"] or row["variant"] != variant
                    or [point["date"] for point in row["equity_curve"]] != trial["development"]
                    or any(point["nav"] is None for point in row["equity_curve"])):
                return "unavailable", "incomplete_discovery_accounts"
        personal_validation_runtime(roots)
        return "requires_boundary_verification", "original_receipt_current_package_and_managed_setup_verified"
    proof = trial.get("validation_execution_proof")
    if proof is None:
        return "requires_discovery_rerun", "missing_contemporaneous_execution_proof"
    if (not isinstance(proof, dict) or set(proof) != {"schema", "runtime", "strategy_identity", "environment_lock"}
            or not trial.get("requested_validation_evidence")
            or proof["schema"] != "named_etf_execution_proof_v1"):
        return "unavailable", "unrecognized_execution_proof"
    lock = proof["environment_lock"]
    if ("requirements.txt" in package.sources) != (lock is not None):
        return "unavailable", "missing_strategy_compute_lock"
    if lock is not None:
        from prajna_core.registry.compute import prepare_environment

        package, _ = prepare_environment(roots.root, package, environment_lock=lock)
        package.verified_library()
    if package.identity(trial["parameters"]).to_json() != proof["strategy_identity"]:
        return "unavailable", "strategy_compute_lock_mismatch"
    if validation_runtime_pin(roots, trial["data_kind"]) != proof["runtime"]:
        return "unavailable", "installed_runtime_mismatch"
    for key, variant in (("candidate", trial["strategy_id"]), ("benchmark", "monthly_equal_weight"),
                         ("buy_hold", "buy_and_hold")):
        row = trial[key]
        if (not row["settled"] or row["variant"] != variant
                or [point["date"] for point in row["equity_curve"]] != trial["development"]
                or any(point["nav"] is None for point in row["equity_curve"])):
            return "unavailable", "incomplete_discovery_accounts"
    return "requires_boundary_verification", "contemporaneous_execution_proof_verified"


def _personal_rules(trial):
    """Reject unsupported or incomplete historical economics, never guess them."""
    from prajna_core.data.etf_events import share_events
    from prajna_core.data.etf_threshold_model import L3_OPEN
    from prajna_core.market.pit import observed_signal_clock
    from prajna_core.registry.portfolio import PORTFOLIO_DEFAULTS

    policy = {"clock": observed_signal_clock(), "fill": "next_session_raw_open_proxy", "lot_size": 100,
              "minimum_commission": 0, "stamp_duty_bps": 0, "cash_interest_rate": 0,
              "volatility_sessions_per_year": 252, "return_basis": "unadjusted_price_only", "retry_limit": 3,
              "share_conversion": "announced_terms_on_registered_units", "cash_dividends": "excluded"}
    valuation = {"confirmed_halt": "reference_only_no_fill", "missing_open": "no_fill", "missing_quote": "no_mark",
                 "missing_previous_close": "no_mark", "missing_event_evidence": "unresolved_conversion",
                 "anomalous_price_jump": "checked_at_run"}
    days = trial.get("development")
    costs = trial.get("options", {})
    if not isinstance(costs, dict) or set(costs) != set(PORTFOLIO_DEFAULTS):
        return False
    try:
        if (number(costs["initial_cash"], "initial cash") <= 0 or any(not 0 <= number(costs[key], key) < 10_000
                for key in ("transaction_cost_bps", "slippage_bps"))):
            return False
    except (TypeError, ValueError):
        return False
    return (isinstance(days, list) and len(days) >= 2 and days == sorted(set(days))
            and trial.get("score_start") == days[0] and trial.get("execution_policy") == policy
            and trial.get("valuation_policy") == valuation and trial.get("execution_basis") in (L3_OPEN, "observed_open_proxy")
            and trial.get("decision") == "Asia/Shanghai 15:31" and trial.get("execution") == "next_unadjusted_open_proxy"
            and type(trial.get("benchmark_includes_cash")) is bool and isinstance(trial.get("share_events"), list)
            and trial["share_events"] == share_events(trial["symbols"], trial["warmup"] + days, data_kind=trial["data_kind"]))


@contextmanager
def inspect_named_trial(roots, dataset, run, *, version_id=None, freeze=False, parent_dataset=None, parent_version=None,
                        personal_validation=False):
    """Keep checked source rights alive until disclosure; read only metadata and original Development receipt."""
    with open_personal_discovery(roots, dataset, version_id=version_id) as view:
        inputs = personal_view_inputs(view)
        meta = inputs[0]
        trial = restore_personal_trial(roots, view, *inputs, run)
        status, reason = _disposition(roots, trial, personal_validation=personal_validation)
        if not personal_validation and status == "requires_boundary_verification" and "validation_original" in trial:
            binding = trial["validation_original"]
            original = restore_personal_trial(roots, view, *inputs, binding["run"])
            if (digest(original) != binding["receipt"]
                    or any(digest(trial[key]) != binding["accounts"][key]
                           or digest(original[key]) != binding["accounts"][key]
                           for key in ("candidate", "benchmark", "buy_hold"))):
                status, reason = "unavailable", "original_three_account_reproduction_mismatch"
        view.checkpoint()
        result = {
            "status": status, "reason": reason, "authorization": "none",
            "data_kind": trial["data_kind"], "research_identity": trial["research_identity"],
            "dataset_id": meta["dataset_id"], "source_development_end": meta["dev_calendar"][-1],
            "warmup_sessions": len(trial["warmup"]), "scored_sessions": len(trial["development"]),
            "benchmark_members": trial.get("benchmark_members"), "origin_cycle": meta["origin_cycle"],
            "use_history": {"status": "unknown", "count": None},
        }

        if personal_validation:
            result.update(assessment_kind="personal_historical_validation", independence_verified=False,
                          historical_runtime_status="unknown", formal_validation_eligible=False, shadow_eligible=False)
        if status != "requires_boundary_verification":
            yield result
            return

    # The reference reader holds the same owner locks as Discovery. Never
    # nest these leases or pass its private date vector into a strategy process.
    from prajna_core.data.etf_personal_dataset import open_personal_validation_reference

    with ExitStack() as transaction:
        if freeze:
            from .observed_store import ObservedStore

            store = ObservedStore(roots.data)
            db = transaction.enter_context(closing(store.connect()))
            transaction.enter_context(db)
        # Enter the source lease *after* the transaction so its final check runs before commit.
        reference, checkpoint = transaction.enter_context(
            open_personal_validation_reference(roots, dataset, version_id=meta["dataset_id"],
                                               **({"parent_dataset_name": parent_dataset,
                                                   "parent_version_id": parent_version}
                                                  if parent_dataset is not None or parent_version is not None else {})))
        if (any(meta[key] != reference[key] for key in ("dataset_id", "dataset_name", "cycle_id", "frozen_id",
                                                         "build_id", "dev_snapshot_id", "data_kind",
                                                         "source_version_id", "calendar_sha256"))
                or meta["origin_cycle"] != reference["origin_cycle_id"]
                or meta["warmup"] != reference["warmup"] or meta["dev_calendar"] != reference["development"]
                or trial["symbols"] != reference["symbols"]):
            raise ValueError("Named parent boundary and selected Discovery receipt differ")
        from prajna_core.data import etf_research_reports as reports

        path = reports.personal_trial_path(roots, meta["cycle_id"], run, **{
            key: inputs[2][key] for key in ("dataset_id", "frozen_id", "snapshot")
        })
        reread = reports.restore(path, inputs[2], checkpoint)
        if (digest(reread) != digest(trial)
                or _disposition(roots, reread, personal_validation=personal_validation)[0] != "requires_boundary_verification"):
            raise ValueError("The original receipt, strategy lock or installed runtime changed before freeze")
        if not personal_validation and "validation_original" in trial:
            old = trial["validation_original"]
            prior = reports.restore(path.with_name(old["run"]), inputs[2], checkpoint)
            if digest(prior) != old["receipt"]:
                raise ValueError("The original comparison receipt changed before freeze")
        directory = strategies_root(roots.strategies)
        selected = directory / trial["strategy_id"]
        if selected.is_symlink() or selected.parent != directory:
            raise ValueError("Invalid strategy source before freeze")
        package = load_package(selected)
        if package.identity(trial["parameters"]).to_json() != trial["package"]:
            raise ValueError("Strategy package changed before freeze")
        if personal_validation:
            if (trial["warmup"] != reference["warmup"] or trial["development"] != reference["development"]
                    or "scoring_window" in trial or len(reference["development"]) < len(reference["warmup"])):
                raise ValueError("Personal Validation requires the complete original frozen Development window")
            requirement, = package.manifest.data_requirements
            warmup = len(reference["warmup"])
            first_history = (reference["development"][-warmup] if warmup else reference["validation"][0])
            if (sorted(requirement.universe) != reference["symbols"]
                    or (requirement.history_range != "auto" and (first_history < requirement.history_range.start
                        or reference["validation"][-1] > requirement.history_range.end))
                    or max(package.manifest.warmup_sessions, package.manifest.history_requirements.get("bars", 0)) > warmup):
                raise ValueError("Original strategy does not cover the fixed personal Validation prefix and window")
            proof = {"strategy_identity": package.identity(trial["parameters"]).to_json(), "environment_lock": None,
                     "runtime": personal_validation_runtime(roots)}
        else:
            proof = trial["validation_execution_proof"]
        trailing = reference["validation"]
        if len(trailing) < 2:
            raise ValueError("A Validation period requires two or more sessions")
        bundle = _frozen_bundle(trial, package, reference, proof, personal_validation=personal_validation)
        checkpoint()
        if freeze:
            result = store.stage_freeze(db, bundle)
            result["authorization"] = "none"
            result["use_history"] = {"status": "unknown", "count": None}
            if personal_validation:
                result.update(assessment_kind="personal_historical_validation", independence_verified=False,
                              historical_runtime_status="unknown", formal_validation_eligible=False, shadow_eligible=False)
            if _disposition(roots, trial, personal_validation=personal_validation)[0] != "requires_boundary_verification":
                raise ValueError("Strategy or installed runtime changed at the final freeze checkpoint")
        else:
            result.update(status="ready_to_freeze", reason=("original_receipt_and_parent_boundary_verified_personal"
                                                             if personal_validation else "proof_and_parent_boundary_verified"),
                          candidate_digest=bundle["candidate"]["identity"],
                          validation_sessions=len(trailing))
        checkpoint()
        yield result


def _frozen_bundle(trial, package, reference, proof, *, personal_validation=False):
    """Bind the actual original parent's split independently of a scored subwindow."""
    development = reference["development"]
    trailing = reference["validation"]
    parent_history = reference["warmup"] + development
    candidate = {
        "strategy_code_identity": proof["strategy_identity"],
        "data_snapshot": {
            "build_id": reference["build_id"], "snapshot_id": reference["frozen_id"],
            "trading_calendar": parent_history + trailing,
            "split_descriptor": {
                "development": {"start": parent_history[0], "end": development[-1]},
                "trailing": {"start": trailing[0], "end": trailing[-1]},
                "development_hash": reference["dev_snapshot_id"],
                "trailing_reference": digest(reference),
            },
        },
        "split_identity": digest(reference),
        "runtime_identity": {
            "engine": "prajna-named-etf-validation-v1", "cycle_id": reference["cycle_id"],
            "data_kind": reference["data_kind"], "environment_lock": proof["environment_lock"],
            **proof["runtime"], "research_identity": trial["research_identity"],
            "discovery_receipt": digest(trial), "manifest_digest": digest(package.manifest),
        },
        "execution_rules": {
            **trial["execution_policy"], "validation_mode": "personal_validation" if personal_validation else "ordinary",
            "symbol_order": trial["symbols"], "benchmark_members": trial["benchmark_members"],
            "include_cash": trial["benchmark_includes_cash"],
            "starting_state": "initial_cash_no_positions",
            "warmup_sessions": len(trial["warmup"]),
            "first_order": "prior_session_signal_next_unadjusted_open_proxy",
            "question": "Out-of-sample performance against the original monthly and buy-and-hold controls",
            "decision_criterion": "Complete explainable three-account interval; human admission, no return hurdle",
            "account_roles": {
                "candidate": {"variant": trial["strategy_id"], "members": trial["symbols"],
                              "strategy_identity": proof["strategy_identity"]},
                "benchmark": {"variant": "monthly_equal_weight", "members": trial["benchmark_members"]},
                "buy_hold": {"variant": "buy_and_hold", "members": trial["benchmark_members"]},
            },
            "discovery_share_events": trial["share_events"],
            **({"discovery_execution_basis": trial["execution_basis"],
                "discovery_account_digests": {key: digest(trial[key]) for key in ("candidate", "benchmark", "buy_hold")}}
               if personal_validation else {}),
        },
        "valuation_rules": trial["valuation_policy"], "cost_rules": trial["options"],
    }
    return {
        "candidate": {**candidate, "identity": digest(candidate)}, "strategy_id": trial["strategy_id"],
        "variant": trial["label"], "research_run": trial["run_name"], "comparison_digest": digest(trial),
        "parameters": trial["parameters"], "named_reference": reference,
        "discovery_window": {"warmup": trial["warmup"], "development": trial["development"]},
        "sources": {key: base64.b64encode(value).decode("ascii") for key, value in package.sources.items()},
    }
