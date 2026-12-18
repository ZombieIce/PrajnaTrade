"""Operator-only bridge from a selected native ETF portfolio trial to its original holdout."""

import base64
import re
from contextlib import contextmanager
from dataclasses import replace

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_events import share_events
from prajna_core.data.etf_evidence_refs import evidence_deadline
from prajna_core.data.etf_handoff import read_field_handoff_headers
from prajna_core.data.etf_portfolio import portfolio_research_identity, run_validation_portfolio
from prajna_core.data.etf_research_cycles import native_etf_operator_cycle
from prajna_core.data.etf_research_grants import (
    PORTFOLIO_DISCOVERY_FIELDS,
    require_saved_report_grant,
    research_grant_lock,
)
from prajna_core.data.etf_research_reports import restore, trial_path
from prajna_core.registry import IsolationUnavailable, RestrictedRunner, RunnerLimits
from prajna_core.registry.compute import prepare_environment
from prajna_core.registry.packages import load_package, package_from_sources, strategies_root
from prajna_core.registry.worker_protocol import WorkerLimitExceeded
from prajna_core.workspace.installed_runtime import validation_runtime_pin
from prajna_core.workspace.setup import (
    previous_overlap_owners,
)

from .observed_freeze import frozen_summary

NATIVE_ETF_ENGINE = "prajna-native-etf-validation-v1"


def _selected_package(roots, strategy, trial, projection, compute_lock):
    # Package manifests, parameters and source bytes are checked before
    # inspecting the installed dependency stack.
    selected = strategies_root(roots.strategies) / strategy
    if selected.is_symlink():
        raise ValueError("Expected a direct ETF Strategy Package")
    package = load_package(selected)
    params = trial["parameters"]
    if package.identity(params).to_json() != trial["package"]:
        raise ValueError("Restore the original ETF strategy package and parameters")
    lock = None
    if "requirements.txt" in package.sources:
        package, receipt = prepare_environment(roots.root, package, environment_lock=compute_lock)
        lock = receipt["environment_lock"]
    elif compute_lock is not None:
        raise ValueError("The original ETF strategy does not declare a compute library")
    identity = package.identity(params).to_json()
    if portfolio_research_identity(projection, identity, trial["options"], trial["score_start"],
                                   trial["benchmark_members"]) != trial["research_identity"]:
        raise ValueError("Restore the exact original ETF Discovery compute lock and inputs")
    return package, identity, lock


def freeze_native_etf(roots, strategy, run, cycle, grant, mode, *, compute_lock=None):
    """Verify a completed sealed trial without opening any protected partition."""
    sha256_text(cycle, "ETF cycle")
    if mode not in {"ordinary", "strict"} or not re.fullmatch(r"[a-z][a-z0-9_]*", strategy):
        raise ValueError("Invalid selected ETF strategy or Validation mode")
    with native_etf_operator_cycle(roots, cycle, grant) as operator:
        view = operator.discovery
        meta = view.metadata
        split = operator.reference()
        days = meta["warmup"] + meta["dev_calendar"]
        selection = dict(symbols=sorted(meta["selection"]["symbols"]), fields=PORTFOLIO_DISCOVERY_FIELDS,
                         start=days[0], end=days[-1])
        evidence = view.evidence(**selection)
        binding = {"cycle_id": cycle, "grant_id": grant, "evidence_id": evidence["evidence_id"],
                   "version_id": meta["version_id"], "snapshot": meta["dev_snapshot_id"]}
        trial = restore(trial_path(roots, cycle, run), binding, view.checkpoint)
        if (trial["status"] != "completed" or trial["strategy_id"] != strategy
                or trial["frozen_id"] != meta["frozen_id"] or trial["version_id"] != meta["version_id"]
                or trial["build_id"] != meta["build_id"] or trial["frozen_warmup"] != meta["warmup"]
                or trial["frozen_development"] != meta["dev_calendar"]
                or trial["warmup"] + trial["development"] != days or len(split["validation"]) < 2):
            raise ValueError("Select one completed price-only ETF Discovery trial with its original complete split")
        policy = trial["execution_policy"]
        if ("dividend_evidence" in trial or "dividend_evidence_id" in policy
                or policy.get("return_basis", "unadjusted_price_only") != "unadjusted_price_only"
                or policy.get("cash_dividends") != "excluded"):
            raise ValueError("Native ETF Validation requires an unreviewed price-only Discovery trial; "
                             "reviewed dividend evidence needs separate Validation support")
        runtime_pin = validation_runtime_pin(roots, meta["data_kind"])
        if trial.get("validation_runtime_sha256") != digest(runtime_pin):
            raise ValueError("Original Discovery installed runtime was not verified or has changed; "
                             "select a compatible verified run on the same frozen cycle")
        projection = view.observations(**selection)
        projection["share_events"] = share_events(selection["symbols"], days, data_kind=meta["data_kind"])
        package, identity, lock = _selected_package(roots, strategy, trial, projection, compute_lock)
        # Unlike the legacy DataSnapshot, the native split includes a fixed
        # warmup prefix and may inherit a prior basket's exact holdout. Never
        # reapply 70% to the remaining intersection.
        snapshot = {
            "build_id": meta["build_id"], "snapshot_id": meta["frozen_id"],
            "trading_calendar": days + split["validation"],
            "split_descriptor": {
                "development": {"start": days[0], "end": days[-1]},
                "trailing": {"start": split["validation"][0], "end": split["validation"][-1]},
                "development_hash": meta["dev_snapshot_id"],
                "trailing_reference": digest({"dates": split["validation"], "version_id": meta["version_id"],
                                              "evidence_plan": split["evidence_plan_id"]}),
            },
        }
        custody = operator.report_custody()
        runtime = {
            "engine": NATIVE_ETF_ENGINE, **runtime_pin, "data_kind": meta["data_kind"],
            "version_id": meta["version_id"],
            "cycle_id": cycle, "environment_lock": lock, "research_identity": trial["research_identity"],
            "manifest_digest": digest(package.manifest), "source_grant_fingerprint": digest(grant),
            "source_custody_fingerprint": digest(custody),
            "history_lineage": "known" if meta["data_kind"] == "synthetic"
            or previous_overlap_owners(roots) is not None else "unknown",
        }
        candidate = {
            "strategy_code_identity": identity, "data_snapshot": snapshot, "split_identity": digest(split),
            "runtime_identity": runtime, "cost_rules": trial["options"],
            "execution_rules": {
                **trial["execution_policy"], "validation_mode": mode, "benchmark": trial["benchmark_name"],
                "benchmark_members": trial["benchmark_members"], "include_cash": trial["benchmark_includes_cash"],
                "symbol_order": selection["symbols"], "randomness": "package_parameters",
            },
            "valuation_rules": trial["valuation_policy"],
        }
        view.checkpoint()
        return {
            "candidate": {**candidate, "identity": digest(candidate)}, "strategy_id": strategy,
            "variant": trial["label"], "research_run": run, "comparison_digest": digest(trial),
            "parameters": trial["parameters"], "discovery_grant": grant, "native_split": split,
            "source_custody": custody,
            "discovery_result": {
                "scoring_sessions": [trial["development"][0], trial["development"][-1]],
                **{name: trial[name]["metrics"] for name in ("candidate", "benchmark")},
            },
            "sources": {key: base64.b64encode(value).decode("ascii") for key, value in package.sources.items()},
        }


def is_native_etf(bundle):
    return bundle["candidate"]["runtime_identity"]["engine"] == NATIVE_ETF_ENGINE


def _source(roots, bundle):
    runtime = bundle["candidate"]["runtime_identity"]
    if (validation_runtime_pin(roots, runtime["data_kind"]) != {
            key: runtime[key] for key in ("revision", "workspace_ref", "runtime_sha256")
        }
            or digest(bundle["discovery_grant"]) != runtime["source_grant_fingerprint"]):
        raise ValueError("Restore the original pinned ETF workspace before Validation")
    return native_etf_operator_cycle(roots, runtime["cycle_id"], bundle["discovery_grant"])


@contextmanager
def native_report_lease(roots, bundle):
    """Keep original source custody current through disclosure, without replay or runtime checks."""
    runtime = bundle["candidate"]["runtime_identity"]
    custody = bundle["source_custody"]
    if (digest(custody) != runtime["source_custody_fingerprint"] or not custody
            or digest(custody[0]["grant_id"]) != runtime["source_grant_fingerprint"]
            or custody[0]["workspace_ref"] != runtime["workspace_ref"]):
        raise ValueError("ETF Validation report lost its original source binding")
    lifetimes = [(entry, package_instant(entry["source_deadline"], "source deadline")
                  if entry["source_deadline"] is not None else None) for entry in custody]

    def require(entry, deadline):
        grant = require_saved_report_grant(roots, entry["grant_id"], entry["workspace_ref"],
                                           source_deadline=deadline)
        if grant["version_id"] != entry["version_id"] or grant["data_kind"] != runtime["data_kind"]:
            raise ValueError("ETF Validation report source authority changed")

    def checkpoint():
        for entry, deadline in lifetimes:
            require(entry, deadline)

    with research_grant_lock(roots):
        checkpoint()
        for entry, deadline in lifetimes:
            stored, _, receipts = read_field_handoff_headers(roots, entry["version_id"], checkpoint)
            if stored["plan_id"] != entry["evidence_plan_id"] or evidence_deadline(receipts.values()) != deadline:
                raise ValueError("ETF Validation report source evidence changed")
        yield checkpoint


def _restore(roots, bundle):
    bound = bundle["candidate"]
    runtime = bound["runtime_identity"]
    package = package_from_sources({key: base64.b64decode(value, validate=True)
                                    for key, value in bundle["sources"].items()})
    if runtime["environment_lock"] is not None:
        package, _ = prepare_environment(roots.root, package, environment_lock=runtime["environment_lock"])
    if (package.identity(bundle["parameters"]).to_json() != bound["strategy_code_identity"]
            or digest(package.manifest) != runtime["manifest_digest"]):
        raise ValueError("Frozen ETF strategy code, parameters or dependencies do not match")
    package.verified_library()
    return package


def _check_source_pin(operator, bundle):
    if operator.reference() != bundle["native_split"]:
        raise ValueError("The original ETF boundary has changed")
    if operator.report_custody() != bundle["source_custody"]:
        raise ValueError("The original ETF source custody has changed")
    view = operator.discovery
    meta = view.metadata
    view.evidence(symbols=meta["selection"]["symbols"], fields=PORTFOLIO_DISCOVERY_FIELDS,
                  start=(meta["warmup"] + meta["dev_calendar"])[0], end=meta["dev_calendar"][-1])
    view.checkpoint()


def check_native_source(roots, bundle):
    """Verify source and exact pins before recording a new authorization."""
    with _source(roots, bundle) as operator:
        _check_source_pin(operator, bundle)


def check_native_use(roots, store, identity, authorization, bundle):
    """Batch preflight: a finished use needs custody, not an executable runtime."""
    if store.cached_use_receipt(identity, authorization):
        with native_report_lease(roots, bundle) as checkpoint:
            store.require_authorization(identity, authorization)
            checkpoint()
    else:
        check_native_source(roots, bundle)
        _restore(roots, bundle)


def native_result(bundle, package, authorization_id, operator, checkpoint, *, limits=None):
    """Produce only an operator-side report. The restricted worker sees normal daily point-in-time inputs."""
    summary = frozen_summary(bundle)
    if summary["execution_rules"]["validation_mode"] == "strict":
        # Native ETF price observations do not establish strict open
        # eligibility, release/revision coverage or executable fills.
        return {**summary, "status": "blocked", "authorization_id": authorization_id,
                "reason": "strict_native_open_and_release_evidence_unavailable",
                "evidence_grade": "insufficient_evidence", "comparison": {"rank_eligible": False}}
    runner = RestrictedRunner(replace(RunnerLimits.compute_defaults() if package.environment else RunnerLimits(),
                                      **(limits or {})))
    view = operator.discovery
    projection = operator.observations(bundle["native_split"], operator_checkpoint=checkpoint)
    days = projection["warmup"] + projection["dev_calendar"]
    projection["share_events"] = share_events(projection["selection"]["symbols"], days,
                                             data_kind=projection["data_kind"])
    trial = run_validation_portfolio(projection, package, summary["parameters"], options=summary["cost_rules"],
                                     checkpoint=lambda: (checkpoint(), view.checkpoint()),
                                     include_cash=summary["execution_rules"]["include_cash"], runner=runner)
    checkpoint()
    view.checkpoint()
    scoring = summary["scoring_sessions"]
    for name in ("candidate", "benchmark", "buy_hold"):
        account = trial[name]
        complete = (account["settled"] and [p["date"] for p in account["equity_curve"]] == scoring
                    and all(p["nav"] is not None for p in account["equity_curve"]))
        account["metrics"]["complete_interval"] = complete
        account.update(scope="validation", data_kind=summary["data_kind"])
    candidate, benchmark = trial["candidate"], trial["benchmark"]
    complete = all(side["metrics"]["complete_interval"] for side in (candidate, benchmark))
    scored_dates = set(scoring)
    clocks = [{key: row[key] for key in ("session", "symbol", "field", "effective_at", "release",
                                        "system", "revision", "grade")} for row in projection["observations"]
              if row["session"] in scored_dates]
    return {
        **summary, "status": "completed" if complete else "blocked", "authorization_id": authorization_id,
        "candidate": candidate, "benchmark": benchmark, "buy_hold": trial["buy_hold"],
        "return_basis": "unadjusted_price_only", "evidence_grade": "L3", "opening_eligibility": "unverified",
        "execution_basis": trial["execution_basis"], "limits": trial["limits"],
        "assumptions": ["decision_at_1531_Asia_Shanghai", "next_unadjusted_open_proxy",
                        "not_confirmed_fills", "release_and_revision_history_not_established", "dividends_excluded"],
        "evidence_gaps": projection["gaps"], "opening_evidence": trial["opening_evidence"],
        "actual_source_observations": clocks,
        "discovery_context": bundle["discovery_result"],
        "warmup_sessions": {"bars": projection["warmup"]},
        "comparison": {"rank_eligible": complete, "relative_return":
                       candidate["metrics"]["raw_price_return"] - benchmark["metrics"]["raw_price_return"]
                       if complete else None},
    }


def _reference_report(report):
    return {key: report[key] for key in (
        "status", "scope", "data_kind", "candidate_digest", "strategy_id", "variant", "cycle_id",
        "authorization_id", "validation_receipt_id", "report_id", "reason", "use_number", "warnings",
    ) if key in report}


def _cached_result(roots, store, identity, authorization, bundle):
    saved = store.cached_use_receipt(identity, authorization)
    if saved is None:
        return None
    with native_report_lease(roots, bundle) as checkpoint:
        report = _reference_report(store.report(saved))
        checkpoint()
        return report


def execute_native_etf(roots, store, identity, authorization, bundle, *, limits, acknowledge_overlap):
    """Reserve and publish exactly one protected use, or restore its existing receipt."""
    def checkpoint():
        store.require_authorization(identity, authorization)

    # Serialize operator execution and revocation. Under this lock only the
    # source lease can proceed to touch market data; the two locks are never
    # acquired in the opposite order.
    with store.serialized_use():
        cached = _cached_result(roots, store, identity, authorization, bundle)
        if cached is not None:
            return cached
        with _source(roots, bundle) as operator:
            _check_source_pin(operator, bundle)
            package = _restore(roots, bundle)
            mode = bundle["candidate"]["execution_rules"]["validation_mode"]
            if mode != "strict":
                try:
                    RestrictedRunner().check_available()
                except IsolationUnavailable:
                    return {"status": "error", "stage": "strategy_preflight",
                            "error": "Native ETF Validation requires OS strategy isolation"}
            _, usage = store.reserve(bundle, authorization, acknowledge_overlap=acknowledge_overlap)
            if usage.get("status") == "warning":
                return usage
            store.record_attempt(identity, authorization, "started")
            try:
                report = native_result(bundle, package, authorization, operator, checkpoint, limits=limits)
                package.verified_library()
                operator.discovery.checkpoint()
                report = store.publish({**report, **usage}, require_authorization=True,
                                       before_write=operator.discovery.checkpoint)
            except (ArithmeticError, LookupError, OSError, RuntimeError, TypeError, ValueError) as error:
                # The restriction is still in force at the publication
                # boundary. Do not emit the operator's underlying data error.
                store.record_attempt(identity, authorization, "failed")
                result = {"status": "error", "stage": "validation_execution", "use_retained": True,
                          "error": "Frozen ETF source or restricted replay failed; retry with the same authorization."}
                if isinstance(error, WorkerLimitExceeded):
                    result["worker_limit"] = error.detail
                return result
            return _reference_report(report)
