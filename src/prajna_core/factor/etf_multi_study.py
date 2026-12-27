"""Thin time-series comparator over authorized per-ETF Discovery projections."""

from prajna_core.contracts.schema import digest
from prajna_core.factor.etf_study import _window


def common_windows(series, *, fit_at, lookback, diagnostics, horizons=(1, 5, 20), rule=None, event_map=None, association_only=False):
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
                    matched_dates=dates, rule=rule, association_only=association_only)
            eligible[symbol] = dates
        cohort = set.intersection(*eligible.values())
        rows = {}
        for symbol, (decisions, cells, status) in series.items():
            report = _window(horizon, decisions, cells, status, len(decisions), fit_at, diagnostics,
                             lookback, cohort=cohort, rule=rule,
                             events=event_map[symbol] if event_map is not None else None, association_only=association_only)
            if report["matched"] != len(cohort):
                raise ValueError("ETF comparison did not preserve the common mature date pairs")
            rows[symbol] = {**report, "local_matched": len(eligible[symbol]),
                            "timing_minus_hold": (report["timing_mean"] - report["hold_mean"] if cohort and not association_only else None)}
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
    from prajna_core.factor.etf_study import _study_rule
    from prajna_core.factor.registry import resume_study
    from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff
    from prajna_core.workspace.setup import owner_workspace_reference

    meta = view.metadata
    study = resume_study(roots, args.study)
    definition = study["resolution"]
    factor = definition["factor"]
    spec = definition["definition"]
    if (meta["data_kind"] != ("real" if personal else "synthetic")
            or meta["clock"] != observed_signal_clock()
            or definition["namespace"] not in {"builtin", "workspace"}
            or spec["kind"] != "expression" or spec["output"]["shape"] != "Asset"
            or spec["output"]["type"] not in {"number", "integer", "boolean"}):
        raise ValueError("Expected a pinned causal Asset expression on the authorized Development axis")
    inputs, history, execution = fixed.calculation_plan(roots, study, None)
    selection = meta["selection"]
    if set(inputs) | {"etf_close", "suspended"} != set(selection["fields"]):
        raise ValueError("ETF factor fields differ from the narrow grant")
    volume_grant = getattr(args, "volume_grant", None)
    if bool(volume_grant) != ("etf_volume" in inputs):
        raise ValueError("Volume studies require the independent current stored-volume grant")
    # Preserve the five existing declared research policies, not a calculation whitelist.
    special = (definition["namespace"] == "builtin" and factor in
               {"etf_momentum", "etf_trend", "etf_breakout", "etf_volatility", "etf_price_volume"}
               and definition["version"] == digest(BUILTINS[factor]))
    threshold, spacing = getattr(args, "split_threshold", None), getattr(args, "event_spacing", None)
    if special:
        rule = _study_rule(factor, threshold, spacing)
        evaluation = {}
    else:
        from math import isfinite

        if spacing is not None or (threshold is not None and
                                    (not isfinite(threshold) or spec["output"]["type"] == "boolean")):
            raise ValueError("Expected explicit finite numeric threshold or association-only evaluation")
        rule = {"signal_rule": {"rule": "above", "threshold": threshold}} if threshold is not None else {}
        evaluation = {"evaluation_mode": "threshold" if rule else "association",
                      "factor_namespace": definition["namespace"], "factor_formula": spec["formula"],
                      "factor_display_name": spec.get("display_name", factor),
                      "factor_inputs": inputs, "upstream_pins": [
                          {"factor": pin["factor"], "version": pin["version"],
                           "calculation_id": pin["calculation_id"]} for pin in study.get("upstream", [])]}

    return {
        **rule, **evaluation,
        **({"volume_grant": volume_grant} if volume_grant else {}),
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
    }, study


def _access(roots, args, research, expiry, personal, volume_grant=None):
    from prajna_core.data.daily_package import package_instant
    from prajna_core.data.etf_research_cycles import narrow_native_etf_discovery
    from prajna_core.factor import fixed

    fixed.live(expiry)
    if volume_grant is not None:
        if not personal:
            raise ValueError("Stored ETF volume grant requires explicit personal research")
        from prajna_core.data.etf_volume_projection import narrow_native_etf_volume_discovery

        return narrow_native_etf_volume_discovery(roots, args.name, args.cycle, research, volume_grant,
                                                  consumer_deadline=package_instant(expiry, "expires_at"))
    return narrow_native_etf_discovery(roots, args.name, args.cycle, research,
                                       consumer_deadline=package_instant(expiry, "expires_at"),
                                       allow_real_prices=personal)


def authorize(roots, args):
    from prajna_core.factor import fixed

    with _access(roots, args, args.research_grant, args.expires_at, args.personal_research, args.volume_grant) as view:
        binding, _ = _binding(roots, args, view, args.research_grant, args.expires_at, args.personal_research)
        return {**binding, "status": "authorized",
                "grant_id": fixed.record(roots, "etf_multi_fits", binding, checkpoint=view.checkpoint)}


def _calculate_report(binding, study, projection, key):
    from collections import Counter

    from prajna_core.data.daily_package import package_instant
    from prajna_core.factor.etf_study import _series, _volume_audit
    from prajna_core.factor.etf_study_events import event_signals

    definition = study["resolution"]
    series, coverage, event_map = {}, {}, {}
    for symbol in binding["selection"]["symbols"]:
        local = {**projection, **{name: [r for r in projection[name] if r["symbol"] == symbol]
                                  for name in ("observations", "gaps")}}
        decisions, cells, status, _ = _series(local, definition,
            inputs=binding.get("factor_inputs"), upstream=study.get("upstream"))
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
        if binding["factor"] == "etf_price_volume" and "evaluation_mode" not in binding:
            coverage[symbol]["volume_audit"] = _volume_audit(local, decisions, binding["parameters"]["days"])
        if "event_policy" in binding:
            events, ignored = event_signals(decisions, binding["event_policy"]["min_spacing_sessions"])
            event_map[symbol] = events
            coverage[symbol]["price_event_signals"] = {"selected_on_decision_axis": len(events), "ignored": ignored}
    result = {**binding, "schema": "etf-multi-report-v1", "grant_id": key,
              "status": "computed", "price_basis": "unadjusted", "coverage": coverage,
              "contains_l3_evidence": any(r["grade"] == "L3" for r in projection["observations"]),
              "limitations": ["descriptive_only", "overlapping_windows", "not_executable", "no_costs_or_dividends"],
              "horizons": common_windows(series, fit_at=package_instant(binding["fit_at"], "fit_at"),
                lookback=max(1, binding["history"] - 1) if "evaluation_mode" in binding else binding["parameters"]["days"],
                diagnostics=binding["diagnostics_policy"], rule=binding.get("signal_rule"),
                event_map=event_map or None, association_only=binding.get("evaluation_mode") == "association")}
    if not any(h["matched"] for h in result["horizons"]):
        result["status"] = "insufficient_sample"
    return result


def _evaluate_many(roots, args, keys):
    from argparse import Namespace
    from prajna_core.factor import fixed

    if not keys or len(set(keys)) != len(keys):
        raise ValueError("Expected distinct ETF study authorizations")
    saved = [fixed.lookup(roots, "etf_multi_fits", key) for key in keys]
    for bound in saved:
        fixed.check_workspace(roots, bound)
        if (args.name, args.cycle) != (bound["name"], bound["cycle_id"]):
            raise ValueError("ETF multi-fit authorization mismatch")
    if any(any(item.get(k) != saved[0].get(k) for k in ("research_grant", "expires_at", "data_kind", "selection", "volume_grant"))
           for item in saved):
        raise ValueError("ETF batch requires identical live projection authorization")
    research, expiry, personal = saved[0]["research_grant"], saved[0]["expires_at"], saved[0]["data_kind"] == "real"
    with _access(roots, args, research, expiry, personal, saved[0].get("volume_grant")) as view:
        plans = []
        for key, bound in zip(keys, saved, strict=True):
            request = Namespace(study=bound["study_id"], name=args.name, cycle=args.cycle,
                                split_threshold=bound.get("signal_rule", {}).get("threshold")
                                if bound["factor"] == "etf_volatility" or bound.get("evaluation_mode") == "threshold" else None,
                                event_spacing=bound.get("event_policy", {}).get("min_spacing_sessions"),
                                volume_grant=bound.get("volume_grant"))
            binding, definition = _binding(roots, request, view, research, expiry, personal)
            if digest(binding) != key:
                raise ValueError("ETF multi-fit authorization changed")
            plans.append((binding, definition))
        projection = view.observations()
        reports = []
        for key, (binding, definition) in zip(keys, plans, strict=True):
            result = _calculate_report(binding, definition, projection, key)
            receipt = fixed.record(roots, "etf_multi_receipts", result, checkpoint=view.checkpoint)
            reports.append({**result, "receipt_id": receipt})
        view.checkpoint()
        return reports


def evaluate(roots, args):
    from prajna_core.factor import fixed

    saved = fixed.lookup(roots, "etf_multi_fits", args.grant)
    fixed.check_workspace(roots, saved)
    if args.study != saved["study_id"]:
        raise ValueError("ETF multi-fit authorization mismatch")
    return _evaluate_many(roots, args, [args.grant])[0]


def evaluate_batch(roots, args):
    return {"status": "computed", "reports": _evaluate_many(roots, args, args.grants)}


def read(roots, args):
    """Read the existing owner-local descriptive receipt without reloading prices."""
    from prajna_core.factor import fixed

    result = fixed.lookup(roots, "etf_multi_receipts", args.receipt)
    fixed.check_workspace(roots, result)
    if result["schema"] != "etf-multi-report-v1":
        raise ValueError("Expected ETF multi-study receipt")
    return {**result, "receipt_id": args.receipt}

def list_reports(roots):
    """Discover saved owner-local results without loading any market observations."""
    import re
    from argparse import Namespace
    from prajna_core.factor.storage import checked_file, study_archive

    base = study_archive(roots) / "etf_multi_receipts"
    if not base.exists():
        return []
    result = []
    for path in sorted(base.iterdir()):
        if not re.fullmatch(r"[0-9a-f]{64}", path.name):
            continue
        checked_file(path)
        result.append(read(roots, Namespace(receipt=path.name)))
    return result
