"""Bind a selected Discovery run to a checked cycle without opening Validation data."""

import base64
import json
from pathlib import Path

from prajna_core.adapters.decision_runtime import PackageDecision
from prajna_core.adapters.ml4t_research import ML4TResearchAdapter
from prajna_core.adapters.observed_replay import OBSERVED_EXECUTION, OBSERVED_VALUATION
from prajna_core.adapters.research_replay import decision_policy, history_counts
from prajna_core.contracts import CandidateDigest, DataSnapshot, DateRange, SplitDescriptor
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.development import OBSERVED_AXIS
from prajna_core.data.history_receipts import read_snapshot_receipt
from prajna_core.data.research_cycles import cycle_records, find_runs
from prajna_core.data.strategy_discovery import observed_options, research_identity
from prajna_core.market.pit import observed_signal_clock
from prajna_core.registry.compute import prepare_environment
from prajna_core.registry.packages import load_package, package_from_sources, strategies_root

from .validation import ValidationPolicy


def _snapshot(receipt):
    split = receipt["split_descriptor"]
    snapshot = DataSnapshot(
        build_id=receipt["build_id"], snapshot_id=receipt["snapshot_id"],
        trading_calendar=receipt["trading_calendar"], as_of=receipt["as_of"],
        split_descriptor=SplitDescriptor(**{
            **split, "development": DateRange(**split["development"]), "trailing": DateRange(**split["trailing"]),
        }),
    )
    if any(receipt[key] != value for key, value in snapshot.to_json().items()):
        raise ValueError("Validation snapshot differs from its split receipt")
    return snapshot


def _projection(data, run, comparison, package):
    cycle, = [row for row in cycle_records(data / "market_data", run["strategy_id"])
              if row["cycle_id"] == run["cycle_id"]]
    receipt = read_snapshot_receipt(data, cycle["snapshot_receipt_id"])
    snapshot = _snapshot(receipt)
    dev_id = sha256_text(run["dev_snapshot_id"], "dev_snapshot_id")
    projection = ML4TResearchAdapter(data / "dev_snapshots" / dev_id, expected_id=dev_id).projection
    quality = projection.to_json()["quality_metadata"]
    config = comparison["effective_config"]
    clock = observed_signal_clock(package.manifest.schedule_policy)
    if (
        receipt["scope"] != "observed" or run["scope"] != "development"
        or not all(item["date_axis"] == OBSERVED_AXIS for item in (quality, receipt, run, comparison, config))
        or not all(item["data_kind"] == run["data_kind"] for item in (quality, receipt, cycle))
        or run["data_kind"] not in {"real", "synthetic"}
        or not all(item["observed_signal_clock"] == clock for item in (quality, receipt, cycle))
        or not (cycle["dev_snapshot_id"] == receipt["dev_snapshot_id"] == snapshot.split_descriptor.development_hash == dev_id)
        or cycle["build_id"] != snapshot.build_id or cycle["universe"] != quality["symbols"]
        or list(projection.dev_calendar) != comparison["scoring_sessions"]
        or projection.dev_calendar != snapshot.trading_calendar[:len(snapshot.trading_calendar) * 7 // 10]
        or config["benchmark"] != package.manifest.to_json()["benchmark"]
        or package.manifest.strategy_id != run["strategy_id"]
        or history_counts(package).keys() - {"bars"}
    ):
        raise ValueError("Validation requires the selected observed cycle, clock and matching Discovery projection")
    return cycle, snapshot, projection


def _candidate(package, run, comparison, cycle, snapshot, projection):
    manifest, config, inputs = package.manifest, comparison["effective_config"], comparison["freeze_inputs"]
    policy = ValidationPolicy(
        runtime_revision=inputs["runtime_revision"], initial_cash=config["initial_cash"],
        transaction_cost_bps=config.get("transaction_cost_bps", inputs["transaction_cost_bps"]),
        slippage_bps=config["slippage_bps"], trading_cost_policy=config.get("trading_cost_policy"),
    )
    schedule = {**decision_policy(package), **observed_signal_clock(manifest.schedule_policy)}
    options = observed_options(schedule, policy)
    decision = PackageDecision(package, inputs["parameters"], observed_sparse_bars=True)
    if research_identity(decision, manifest, projection, policy, options, None) != run["research_identity"]:
        raise ValueError("Discovery identity changed; restore the original package and environment")
    return CandidateDigest(
        strategy_code_identity=decision.identity, data_snapshot=snapshot, split_identity=snapshot.split_identity,
        runtime_identity={
            "engine": "prajna-observed-validation-v1", "revision": policy.runtime_revision,
            "data_kind": run["data_kind"], "environment_lock": run["environment_lock"],
            "manifest_digest": digest(manifest), "research_identity": run["research_identity"],
            "cycle_id": cycle["cycle_id"], "snapshot_receipt_id": cycle["snapshot_receipt_id"],
        },
        execution_rules={
            "date_axis": OBSERVED_AXIS, "version": OBSERVED_EXECUTION, "schedule": schedule,
            "benchmark": config["benchmark"], "symbol_order": cycle["universe"],
            "lot_size": 100, "expiry": "next_observed_open", "history_requirements": history_counts(package),
        },
        valuation_rules={"version": OBSERVED_VALUATION, "cutoff": "session_end", "max_observed_age": 5},
        cost_rules={key: value for key, value in options.items() if key != "schedule"},
    )


def selected_candidate(roots, strategy_id: str, run_name: str) -> dict:
    """Use only an exact, receipted run. Mutable workspace defaults never enter a freeze."""
    data = roots.data.resolve(strict=True)
    runs = find_runs(data, strategy_id, run=run_name)["runs"]
    if len(runs) != 1 or not runs[0].get("cycle_id"):
        raise ValueError("Select one completed observed Discovery run with a research cycle")
    run = runs[0]
    comparison = json.loads((data / "research_runs" / run_name / "comparison.json").read_bytes())
    if digest(comparison) != run["comparison_digest"] or "freeze_inputs" not in comparison:
        raise ValueError("Run lacks checked freeze inputs; repeat Discovery with this platform version")
    path = strategies_root(roots.strategies) / strategy_id
    if path.is_symlink() or path.parent != roots.strategies.resolve() or path.name != strategy_id:
        raise ValueError("Invalid selected Strategy Package path")
    package = load_package(path)
    cycle, snapshot, projection = _projection(data, run, comparison, package)
    lock = sha256_text(run["environment_lock"], "environment_lock")
    package, _ = prepare_environment(roots.root, package, environment_lock=lock)
    candidate = _candidate(package, run, comparison, cycle, snapshot, projection)
    return {
        "candidate": candidate.to_json(), "strategy_id": strategy_id, "variant": run["variant"],
        "research_run": run_name, "comparison_digest": run["comparison_digest"],
        "parameters": comparison["freeze_inputs"]["parameters"],
        "sources": {key: base64.b64encode(value).decode("ascii") for key, value in package.sources.items()},
    }


def frozen_summary(bundle):
    candidate = bundle["candidate"]
    runtime, snapshot = candidate["runtime_identity"], candidate["data_snapshot"]
    return {
        "status": "frozen", "scope": "validation", "data_kind": runtime["data_kind"],
        "candidate_digest": candidate["identity"], "cycle_id": runtime["cycle_id"],
        "environment_lock": runtime["environment_lock"],
        "scoring_sessions": [d for d in snapshot["trading_calendar"] if d >= snapshot["split_descriptor"]["trailing"]["start"]],
        **{key: bundle[key] for key in ("strategy_id", "variant", "research_run", "parameters")},
        **{key: candidate[key] for key in ("strategy_code_identity", "runtime_identity", "split_identity",
                                           "execution_rules", "valuation_rules", "cost_rules")},
    }


def restore_package(root: Path, bundle):
    """Never re-resolve dependencies or read the user's current package during replay."""
    candidate = bundle["candidate"]
    runtime, execution = candidate["runtime_identity"], candidate["execution_rules"]
    package = package_from_sources({key: base64.b64decode(encoded, validate=True)
                                    for key, encoded in bundle["sources"].items()})
    package, _ = prepare_environment(root, package, environment_lock=runtime["environment_lock"])
    if (
        package.identity(bundle["parameters"]).to_json() != candidate["strategy_code_identity"]
        or digest(package.manifest) != runtime["manifest_digest"]
        or execution["date_axis"] != OBSERVED_AXIS or execution["version"] != OBSERVED_EXECUTION
        or candidate["valuation_rules"]["version"] != OBSERVED_VALUATION
        or runtime["engine"] != "prajna-observed-validation-v1"
    ):
        raise ValueError("Restore the frozen package and observed runtime versions before Validation")
    return package
