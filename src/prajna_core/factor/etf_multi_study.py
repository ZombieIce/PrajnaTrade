"""Thin time-series comparator over authorized per-ETF Discovery projections."""

from prajna_core.contracts.schema import digest
from prajna_core.factor.etf_study import _window


def common_windows(series, *, fit_at, lookback, diagnostics, horizons=(1, 5, 20)):
    """Intersect mature (signal, exit) date pairs separately per horizon.

    Each asset's own slot axis and original signal/label validity remain intact.
    The only new loss is a usable local label absent for another selected ETF.
    This comparator performs no data access, trading, or cross-sectional IC.
    """
    if not series:
        raise ValueError("Select at least one ETF")
    result = []
    for horizon in horizons:
        eligible = {}
        for symbol, (decisions, cells, status) in series.items():
            dates = set()
            _window(horizon, decisions, cells, status, len(decisions), fit_at, None, lookback,
                    matched_dates=dates)
            eligible[symbol] = dates
        cohort = set.intersection(*eligible.values())
        rows = {}
        for symbol, (decisions, cells, status) in series.items():
            report = _window(horizon, decisions, cells, status, len(decisions), fit_at, diagnostics,
                             lookback, cohort=cohort)
            if report["matched"] != len(cohort):
                raise ValueError("ETF comparison did not preserve the common mature date pairs")
            rows[symbol] = {**report, "local_matched": len(eligible[symbol]),
                            "timing_minus_hold": (report["timing_mean"] - report["hold_mean"] if cohort else None)}
        ordered = sorted(cohort)
        result.append({"sessions": horizon, "matched": len(cohort),
                       "first_signal": ordered[0][0] if ordered else None,
                       "last_signal": ordered[-1][0] if ordered else None,
                       "last_exit": max(d[1] for d in ordered) if ordered else None,
                       "cohort_id": digest(ordered), "assets": rows})
    return result


def _binding(roots, args, view, research, expiry, personal):
    from prajna_core.factor import fixed
    from prajna_core.factor.definitions import BUILTINS
    from prajna_core.factor.etf_diagnostics import diagnostic_policy
    from prajna_core.factor.registry import resume_study
    from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff
    from prajna_core.workspace.setup import owner_workspace_reference

    meta = view.metadata
    study = resume_study(roots, args.study)
    definition = study["resolution"]
    factor = definition["factor"]
    if (meta["data_kind"] != ("real" if personal else "synthetic")
            or meta["clock"] != observed_signal_clock()
            or definition["namespace"] != "builtin" or factor not in {"etf_momentum", "etf_trend"}
            or definition["version"] != digest(BUILTINS[factor])):
        raise ValueError("Expected a pinned close-only ETF study on the authorized Development axis")
    inputs, history, execution = fixed.calculation_plan(roots, study, None)
    selection = meta["selection"]
    if set(inputs) | {"suspended"} != set(selection["fields"]):
        raise ValueError("ETF factor fields differ from the narrow grant")
    return {
        "schema": "etf-multi-fit-v1", "scope": "fixed_etf_discovery",
        "workspace_ref": owner_workspace_reference(roots), "study_id": args.study,
        "name": args.name, "cycle_id": args.cycle, "research_grant": research,
        "expires_at": expiry, "selection": selection, "data_kind": meta["data_kind"],
        "factor": factor, "parameters": definition["parameters"], "factor_version": definition["version"],
        "execution_id": execution, "history": history, "frozen_id": meta["frozen_id"],
        "build_id": meta["build_id"], "version_id": meta["version_id"],
        "dev_snapshot_id": meta["dev_snapshot_id"], "evidence_plan_id": meta["evidence_plan_id"],
        "calendar_sha256": meta["calendar_sha256"], "clock": meta["clock"],
        "fit_at": observed_signal_cutoff(meta["dev_calendar"][-1], meta["clock"]).isoformat(),
        "windows": [1, 5, 20], "diagnostics_policy": diagnostic_policy(60, 20),
        "decision_ready": False, "formal_validation_eligible": False, "shadow_eligible": False,
        **view.evidence(),
    }, definition


def _access(roots, args, research, expiry, personal):
    from prajna_core.data.daily_package import package_instant
    from prajna_core.data.etf_research_cycles import narrow_native_etf_discovery
    from prajna_core.factor import fixed

    fixed.live(expiry)
    return narrow_native_etf_discovery(roots, args.name, args.cycle, research,
                                       consumer_deadline=package_instant(expiry, "expires_at"),
                                       allow_real_prices=personal)


def authorize(roots, args):
    from prajna_core.factor import fixed

    with _access(roots, args, args.research_grant, args.expires_at, args.personal_research) as view:
        binding, _ = _binding(roots, args, view, args.research_grant, args.expires_at, args.personal_research)
        return {**binding, "status": "authorized",
                "grant_id": fixed.record(roots, "etf_multi_fits", binding, checkpoint=view.checkpoint)}


def evaluate(roots, args):
    from collections import Counter

    from prajna_core.data.daily_package import package_instant
    from prajna_core.factor import fixed
    from prajna_core.factor.etf_study import _series

    saved = fixed.lookup(roots, "etf_multi_fits", args.grant)
    fixed.check_workspace(roots, saved)
    if (args.study, args.name, args.cycle) != (saved["study_id"], saved["name"], saved["cycle_id"]):
        raise ValueError("ETF multi-fit authorization mismatch")
    research, expiry, personal = saved["research_grant"], saved["expires_at"], saved["data_kind"] == "real"
    with _access(roots, args, research, expiry, personal) as view:
        binding, definition = _binding(roots, args, view, research, expiry, personal)
        if digest(binding) != args.grant:
            raise ValueError("ETF multi-fit authorization changed")
        projection = view.observations()
        series, coverage = {}, {}
        for symbol in binding["selection"]["symbols"]:
            local = {**projection, **{key: [r for r in projection[key] if r["symbol"] == symbol]
                                      for key in ("observations", "gaps")}}
            decisions, cells, status, _ = _series(local, definition)
            series[symbol] = (decisions, cells, status)
            coverage[symbol] = {
                "development_sessions": len(decisions),
                "first_session": decisions[0]["session"], "last_session": decisions[-1]["session"],
                "quote_status": dict(Counter(status)), "signal_losses": dict(Counter(
                    r["reason"] for r in decisions if r["reason"])),
                "evidence_gaps": dict(Counter(g["reason"] for g in local["gaps"])),
                "field_rows": dict(Counter(r["field"] for r in local["observations"])),
                "signal_series_id": digest(decisions),
            }
        result = {**binding, "schema": "etf-multi-report-v1", "grant_id": args.grant,
                  "status": "computed", "price_basis": "unadjusted", "coverage": coverage,
                  "contains_l3_evidence": any(r["grade"] == "L3" for r in projection["observations"]),
                  "limitations": ["descriptive_only", "overlapping_windows", "not_executable", "no_costs_or_dividends"],
                  "horizons": common_windows(series, fit_at=package_instant(binding["fit_at"], "fit_at"),
                    lookback=binding["parameters"]["days"], diagnostics=binding["diagnostics_policy"])}
        if not any(h["matched"] for h in result["horizons"]):
            result["status"] = "insufficient_sample"
        key = fixed.record(roots, "etf_multi_receipts", result, checkpoint=view.checkpoint)
        return {**result, "receipt_id": key}


def read(roots, args):
    """Read the existing owner-local descriptive receipt without reloading prices."""
    from prajna_core.factor import fixed

    result = fixed.lookup(roots, "etf_multi_receipts", args.receipt)
    fixed.check_workspace(roots, result)
    if result["schema"] != "etf-multi-report-v1":
        raise ValueError("Expected ETF multi-study receipt")
    return {**result, "receipt_id": args.receipt}
