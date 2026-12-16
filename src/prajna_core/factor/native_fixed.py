"""Fixed ETF computation against the exact authorized native Discovery cycle."""

from contextlib import contextmanager

from prajna_core.contracts.schema import digest
from prajna_core.data.daily_package import daily_units, package_instant
from prajna_core.data.etf_research_cycles import native_etf_discovery
from prajna_core.factor import fixed
from prajna_core.factor.registry import checked_strategy_package, resume_study
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff
from prajna_core.workspace.setup import owner_workspace_reference

_POLICY = {
    "scope": "fixed_discovery", "data_kind": "synthetic", "purpose": "discovery_decision",
    "formal_validation_eligible": False, "shadow_eligible": False, "decision_ready": False, "price_basis": "unadjusted",
}


def _check_request(args, grant):
    if (args.for_strategy, args.study, args.name, args.cycle) != tuple(
        grant[key] for key in ("strategy_id", "study_id", "name", "cycle_id")
    ):
        raise ValueError("Fixed authorization mismatch")


def strategy_members(package, clock, dates):
    if (package.market != "cn_etf" or {"signal_cutoff", "signal_timezone"} & package.schedule_policy.keys()
            and observed_signal_clock(package.schedule_policy) != clock):
        raise ValueError("Expected a fixed ETF strategy with the frozen decision clock")
    return {symbol for requirement in package.data_requirements
            if requirement.market == "cn_etf" and requirement.frequency in ("1d", "daily")
            and requirement.price_basis == "unadjusted" and {"bars", "status"} <= set(requirement.data_kinds)
            and (requirement.history_range == "auto" or
                 requirement.history_range.start <= dates[0] <= dates[-1] <= requirement.history_range.end)
            for symbol in requirement.universe}


def _plan(roots, args, view, symbols, day, expiry, lock, parent):
    fixed.live(expiry)
    meta = view.metadata
    development, warmup = meta["dev_calendar"], meta["warmup"]
    if day not in development or not symbols or not set(symbols) <= set(meta["selection"]["symbols"]):
        raise ValueError("Expected a fixed Discovery member and decision session")
    study = resume_study(roots, args.study, strategy_id=args.for_strategy)
    package = checked_strategy_package(roots, args.for_strategy).manifest
    resolution = study["resolution"]
    if resolution["definition"]["price_basis"] != "raw" or resolution["definition"]["timing"] != "close":
        raise ValueError("Native fixed factors require unadjusted after-close decision inputs")
    inputs, history, execution = fixed.calculation_plan(roots, study, lock)
    fields = sorted(inputs.keys() | {"suspended"})
    units = daily_units({"etf"})
    if (not (1 <= history <= 4096) or "etf_open" in inputs
            or not set(fields) <= set(meta["selection"]["fields"])
            or any(units.get(name) != spec["unit"] for name, spec in inputs.items())):
        raise ValueError("Missing fixed strategy, history or field permission")
    sessions = (warmup + development[:development.index(day) + 1])[-history:]
    if not set(symbols) <= strategy_members(package, meta["clock"], sessions):
        raise ValueError("Missing fixed strategy, history or field permission")
    selection = {"symbols": symbols, "fields": fields, "start": sessions[0], "end": sessions[-1]}
    return {
        **_POLICY, "schema": fixed.NATIVE_GRANT_SCHEMA, "research_grant": parent,
        "workspace_ref": owner_workspace_reference(roots), "strategy_id": args.for_strategy,
        "study_id": args.study, "manifest_id": digest(package.to_json()), "name": args.name,
        "cycle_id": meta["cycle_id"], "frozen_id": meta["frozen_id"], "build_id": meta["build_id"],
        "version_id": meta["version_id"], "projection_id": meta["dev_snapshot_id"],
        "evidence_plan_id": meta["evidence_plan_id"], "calendar_sha256": meta["calendar_sha256"],
        "source_purpose": meta["purpose"], "clock": meta["clock"],
        **view.evidence(**selection),
        "symbol": symbols[0] if len(symbols) == 1 else None, "symbols": symbols, "session": day,
        "sessions": sessions, "warmup": [d for d in warmup if d in sessions], "selection": selection,
        "inputs": inputs, "history": history, "version": resolution["version"], "parameters": resolution["parameters"],
        "calculation_id": resolution["calculation_id"], "execution_id": execution, "environment_lock": lock,
        "decision_at": observed_signal_cutoff(day, meta["clock"]).isoformat(),
        "discovery_end": observed_signal_cutoff(development[-1], meta["clock"]).isoformat(),
        "expires_at": expiry,
    }, study


def authorize_native(roots, args):
    fixed.live(args.expires_at)
    deadline = package_instant(args.expires_at, "expires_at")
    with native_etf_discovery(roots, args.name, args.cycle, args.research_grant, consumer_deadline=deadline) as view:
        symbols = view.metadata["selection"]["symbols"] if args.basket else [args.symbol]
        grant, _ = _plan(roots, args, view, symbols, args.session, args.expires_at, args.environment_lock,
                         args.research_grant)
        key = fixed.record(roots, "decisions", grant, checkpoint=view.checkpoint)
        return {**grant, "grant_id": key, "status": "authorized"}


@contextmanager
def permitted_native(roots, args, key, saved):
    fixed.check_workspace(roots, saved)
    fixed.live(saved["expires_at"])
    _check_request(args, saved)
    deadline = package_instant(saved["expires_at"], "expires_at")
    with native_etf_discovery(roots, args.name, args.cycle, saved["research_grant"], consumer_deadline=deadline) as view:
        grant, study = _plan(roots, args, view, saved["symbols"], saved["session"], saved["expires_at"],
                             saved["environment_lock"], saved["research_grant"])
        if digest(grant) != key:
            raise ValueError("Fixed authorization mismatch")
        view.checkpoint()
        yield view, grant, study


def evaluate_native(roots, args, saved):
    with permitted_native(roots, args, args.grant, saved) as (view, grant, study):
        projection = view.observations(**grant["selection"])
        rows = projection["observations"]
        values = {(row["symbol"], row["session"], row["field"]): (
            float(row["value"]) if isinstance(row["value"], str) else row["value"],
        ) for row in rows}
        results = []
        for symbol in grant["symbols"]:
            view.checkpoint()
            result = fixed.calculate_window(roots, grant, study, values, symbol, before_compute=view.checkpoint)
            results.append({"symbol": symbol, **result})
        evidence = [{key: value for key, value in row.items() if key != "value"} for row in rows]
        body = {
            **grant, **(results[0] if len(results) == 1 else {"status": "evaluated", "results": results}),
            "schema": "native-fixed-receipt-v1", "grant_id": args.grant,
            "evidence": evidence, "gaps": projection["gaps"],
            "contains_l3_evidence": any(row["grade"] == "L3" for row in evidence),
        }
        return {**body, "receipt_id": fixed.record(roots, "receipts", body, checkpoint=view.checkpoint)}
