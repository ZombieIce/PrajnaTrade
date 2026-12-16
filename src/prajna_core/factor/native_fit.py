"""A distinct fit authorization cannot repair missing native opening evidence."""

import json

from prajna_core.contracts.schema import digest
from prajna_core.data.daily_package import package_instant
from prajna_core.factor import fixed, native_fixed
from prajna_core.factor.fixed_fit import NATIVE_FIT_SCHEMA, fit_windows, validate_fit_window
from prajna_core.factor.label_returns import LabelWindow
from prajna_core.factor.registry import checked_strategy_package
from prajna_core.market.pit import observed_signal_cutoff

_OPEN = "etf_open"
_MISSING = "opening_execution_evidence_unavailable"


def _plan(roots, args, view, decision, decision_id, fit_session, horizons, benchmark):
    meta = view.metadata
    # A decision grant is not a license for the opening price field. Even
    # with opening price scope, daily suspension is not opening eligibility.
    if _OPEN not in meta["selection"]["fields"]:
        raise ValueError("Cycle has no opening price permission")
    if decision["symbol"] is None:
        raise ValueError("Authorize a single native asset before requesting fit labels")
    days = meta["dev_calendar"]
    validate_fit_window(decision, days, fit_session, horizons)
    selected = meta["selection"]["symbols"]
    if benchmark is not None and (benchmark not in selected or benchmark == decision["symbol"]):
        raise ValueError("Expected an authorized, distinct benchmark")
    fit_at = min(
        observed_signal_cutoff(fit_session, meta["clock"]),
        package_instant(decision["discovery_end"], "Discovery end"),
        package_instant(meta["selection"]["as_of"], "cycle availability ceiling"),
    )
    plan = {
        **decision, "schema": NATIVE_FIT_SCHEMA, "purpose": "discovery_fit", "decision_input": False,
        "decision_grant": decision_id, "fit_session": fit_session, "fit_at": fit_at.isoformat(),
        "horizons": horizons, "benchmark": benchmark, "path": "next_open_open",
        "opening_field": _OPEN, "metrics": ["raw", "excess"] if benchmark else ["raw"],
    }
    windows, pending, clipped = fit_windows(plan, days)
    endpoints = sorted({d for _, entry, end in windows for d in (entry, end)})
    symbols = {decision["symbol"]} | ({benchmark} if benchmark else set())
    package = checked_strategy_package(roots, args.for_strategy).manifest
    if not symbols <= native_fixed.strategy_members(package, meta["clock"], [decision["session"], fit_session]):
        raise ValueError("Expected authorized fit strategy membership")
    # Native producer has no opening execution evidence to authorize from
    # either clock. Do not open the otherwise-scoped endpoint price or read
    # an arbitrary local fixture to attempt to repair that missing evidence.
    plan.update(fit_sessions=endpoints, opening_evidence=_MISSING)
    return plan, windows, pending, clipped


def authorize_native_fit(roots, args, decision):
    if not args.native or args.fixture_version is not None:
        raise ValueError("An opening fixture cannot supply native ETF fit evidence; select --native")
    with native_fixed.permitted_native(roots, args, args.grant, decision) as (view, parent, _):
        grant, *_ = _plan(roots, args, view, parent, args.grant, args.fit_session, json.loads(args.horizons),
                          args.benchmark)
        key = fixed.record(roots, "fits", grant, checkpoint=lambda: native_fixed.checkpoint(view, grant))
        return {**grant, "grant_id": key, "status": "authorized"}


def evaluate_native_fit(roots, args, saved):
    parent = fixed.lookup(roots, "decisions", saved["decision_grant"])
    with native_fixed.permitted_native(roots, args, saved["decision_grant"], parent) as (view, decision, _):
        grant, windows, pending, clipped = _plan(
            roots, args, view, decision, saved["decision_grant"], saved["fit_session"], saved["horizons"],
            saved["benchmark"],
        )
        if digest(grant) != args.grant:
            raise ValueError("Mismatched fit authorization")
        blocked = LabelWindow(None, None, _MISSING, _MISSING)
        rows = [
            {"horizon": horizon, "entry_session": entry, "exit_session": end,
             "returns": blocked.measure(grant, [], None, None)}
            for horizon, entry, end in windows
        ]
        body = {**grant, "schema": "native-fixed-fit-receipt-v1", "grant_id": args.grant,
                "status": "evaluated", "rows": rows, "pending": pending, "clipped": clipped}
        key = fixed.record(roots, "receipts", body, checkpoint=lambda: native_fixed.checkpoint(view, grant))
        return {**body, "receipt_id": key}
