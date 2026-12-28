"""Thin time-series comparator over authorized per-ETF Discovery projections."""

from prajna_core.contracts.schema import digest
from prajna_core.factor.etf_study import study_window


def common_windows(series, *, fit_at, lookback, diagnostics, horizons=(1, 5, 20), rule=None, event_map=None, association_only=False,
                   required_cohorts=None, output_cohorts=None):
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
            study_window(horizon, decisions, cells, status, len(decisions), fit_at, None, lookback,
                    matched_dates=dates, rule=rule, association_only=association_only)
            eligible[symbol] = dates
        cohort = set.intersection(*eligible.values())
        if required_cohorts is not None:
            cohort &= required_cohorts[horizon]
        if output_cohorts is not None:
            output_cohorts[horizon] = cohort
        rows = {}
        for symbol, (decisions, cells, status) in series.items():
            report = study_window(horizon, decisions, cells, status, len(decisions), fit_at, diagnostics,
                             lookback, cohort=cohort, rule=rule,
                             events=event_map[symbol] if event_map is not None else None, association_only=association_only,
                             cohort_loss="other_study_or_asset_unavailable" if required_cohorts is not None
                             else "other_asset_unavailable")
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



def study_selection(meta, args, history, required):
    """A research score window and only its authorized preceding history."""
    parent = meta["selection"]
    dev = meta["dev_calendar"]
    from prajna_core.data.etf_scoring_window import development_sessions
    requested = getattr(args, "symbols", None)
    symbols = sorted(requested) if requested is not None else parent["symbols"]
    if not symbols or len(symbols) != len(set(symbols)) or not set(symbols) <= set(parent["symbols"]):
        raise ValueError("Selected ETFs are outside the original authorized Development basket")
    score_start = getattr(args, "score_start", None) or dev[0]
    score_end = getattr(args, "score_end", None) or dev[-1]
    if not set(required) <= set(parent["fields"]):
        raise ValueError("Missing required fields in the current ETF Development selection")
    prefix, _ = development_sessions(meta["warmup"], dev, score_start, score_end, history - 1)
    start = prefix[0] if prefix else score_start
    selection = {**parent, "symbols": symbols, "fields": sorted(required), "start": start, "end": score_end}
    return selection, {"start": score_start, "end": score_end}


def _study_projection(projection, binding):
    """Filter a compatible shared read back to exactly one pinned study."""
    selected = binding["selection"]
    dates = [d for d in projection["warmup"] + projection["dev_calendar"]
             if selected["start"] <= d <= selected["end"]]
    score = binding.get("score_window")
    if score:
        warmup = [d for d in dates if d < score["start"]]
        development = [d for d in dates if score["start"] <= d <= score["end"]]
    else:
        warmup = [d for d in projection["warmup"] if d in dates]
        development = [d for d in projection["dev_calendar"] if d in dates]
    if not development or (score and (development[0] != score["start"] or development[-1] != score["end"])):
        raise ValueError("Shared projection failed to cover the pinned score window")
    symbols, fields = set(selected["symbols"]), set(selected["fields"])
    return {**projection, "selection": selected, "warmup": warmup, "dev_calendar": development,
            **{key: [row for row in projection[key] if row["symbol"] in symbols and row["field"] in fields
                     and selected["start"] <= row["session"] <= selected["end"]]
               for key in ("observations", "gaps")}}


def evaluation_policy(study, inputs, args):
    from prajna_core.factor.definitions import BUILTINS
    from prajna_core.factor.etf_study import study_rule

    definition = study["resolution"]
    factor, spec = definition["factor"], definition["definition"]
    # Preserve the five existing declared research policies, not a calculation whitelist.
    special = (definition["namespace"] == "builtin" and factor in
               {"etf_momentum", "etf_trend", "etf_breakout", "etf_volatility", "etf_price_volume"}
               and definition["version"] == digest(BUILTINS[factor]))
    threshold, spacing = getattr(args, "split_threshold", None), getattr(args, "event_spacing", None)
    if special:
        rule = study_rule(factor, threshold, spacing)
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

    return special, rule, evaluation


def _binding(roots, args, view, research, expiry, personal, *, direct=False):
    from prajna_core.factor import fixed
    from prajna_core.factor.etf_diagnostics import diagnostic_policy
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
    required = set(inputs) | {"etf_close", "suspended"}
    if not required <= set(selection["fields"]) or (not direct and required != set(selection["fields"])):
        raise ValueError("ETF factor fields differ from the narrow grant")
    volume_grant = getattr(args, "volume_grant", None)
    if not direct and bool(volume_grant) != ("etf_volume" in inputs):
        raise ValueError("Volume studies require the independent current stored-volume grant")
    special, rule, evaluation = evaluation_policy(study, inputs, args)

    window = {}
    if (direct or not special or any(getattr(args, k, None) is not None for k in ("symbols", "score_start", "score_end"))):
        selection, score = study_selection(meta, args, history, required)
        window = {"score_window": score}
    return {
        **rule, **evaluation, **window,
        **({"in_sample": True} if meta.get("in_sample") else {}),
        **({"volume_grant": volume_grant} if volume_grant else {}),
        "schema": "etf-multi-plan-v1" if direct else "etf-multi-fit-v1", "scope": "fixed_etf_discovery",
        "workspace_ref": owner_workspace_reference(roots), "study_id": args.study,
        "name": args.name, "cycle_id": args.cycle,
        **({"dataset_id": meta["dataset_id"]} if research is None else {"research_grant": research}),
        **({} if direct else {"expires_at": expiry}), "selection": selection, "data_kind": meta["data_kind"],
        "factor": factor, "parameters": definition["parameters"], "factor_version": definition["version"],
        "execution_id": execution, "history": history, "frozen_id": meta["frozen_id"],
        "build_id": meta["build_id"], "version_id": meta["version_id"],
        "dev_snapshot_id": meta["dev_snapshot_id"], "evidence_plan_id": meta["evidence_plan_id"],
        "calendar_sha256": meta["calendar_sha256"], "clock": meta["clock"],
        "fit_at": observed_signal_cutoff(window.get("score_window", {}).get("end", meta["dev_calendar"][-1]),
                                         meta["clock"]).isoformat(),
        "windows": [1, 5, 20], "diagnostics_policy": diagnostic_policy(60, 20),
        "decision_ready": False, "formal_validation_eligible": False, "shadow_eligible": False,
        **(view.evidence(**selection) if window else view.evidence()),
    }, study


def study_access(roots, args, research, expiry, personal, volume_grant=None):
    from prajna_core.data.daily_package import package_instant
    from prajna_core.data.etf_research_cycles import narrow_native_etf_discovery
    from prajna_core.factor import fixed

    fixed.live(expiry)
    if volume_grant is not None:
        if not personal:
            raise ValueError("Stored ETF volume grant requires explicit personal research")
        from prajna_core.data.etf_research_cycles import narrow_native_etf_volume_discovery

        return narrow_native_etf_volume_discovery(roots, args.name, args.cycle, research, volume_grant,
                                                  consumer_deadline=package_instant(expiry, "expires_at"))
    return narrow_native_etf_discovery(roots, args.name, args.cycle, research,
                                       consumer_deadline=package_instant(expiry, "expires_at"),
                                       allow_real_prices=personal)


def authorize(roots, args):
    from prajna_core.factor import fixed

    with study_access(roots, args, args.research_grant, args.expires_at, args.personal_research, args.volume_grant) as view:
        binding, _ = _binding(roots, args, view, args.research_grant, args.expires_at, args.personal_research)
        return {**binding, "status": "authorized",
                "grant_id": fixed.record(roots, "etf_multi_fits", binding, checkpoint=view.checkpoint)}


def _calculate_report(binding, study, projection, key):
    from collections import Counter

    from prajna_core.data.daily_package import package_instant
    from prajna_core.factor.etf_study import study_series, volume_audit
    from prajna_core.factor.etf_study_events import event_signals

    definition = study["resolution"]
    series, coverage, event_map = {}, {}, {}
    for symbol in binding["selection"]["symbols"]:
        local = {**projection, **{name: [r for r in projection[name] if r["symbol"] == symbol]
                                  for name in ("observations", "gaps")}}
        decisions, cells, status, _ = study_series(local, definition,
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
            coverage[symbol]["volume_audit"] = volume_audit(local, decisions, binding["parameters"]["days"])
        if "event_policy" in binding:
            events, ignored = event_signals(decisions, binding["event_policy"]["min_spacing_sessions"])
            event_map[symbol] = events
            coverage[symbol]["price_event_signals"] = {"selected_on_decision_axis": len(events), "ignored": ignored}
    cohorts = {}
    policy = {"fit_at": package_instant(binding["fit_at"], "fit_at"),
              "lookback": max(1, binding["history"] - 1) if "evaluation_mode" in binding else binding["parameters"]["days"],
              "diagnostics": binding["diagnostics_policy"], "rule": binding.get("signal_rule"),
              "event_map": event_map or None, "association_only": binding.get("evaluation_mode") == "association"}
    identity = "plan_id" if binding["schema"] == "etf-multi-plan-v1" else "grant_id"
    result = {**binding, "schema": "etf-multi-report-v1", identity: key,
              "status": "computed", "price_basis": "unadjusted", "coverage": coverage,
              "contains_l3_evidence": any(r["grade"] == "L3" for r in projection["observations"]),
              "limitations": ["descriptive_only", "overlapping_windows", "not_executable", "no_costs_or_dividends"],
               "horizons": common_windows(series, output_cohorts=cohorts, **policy)}
    if not any(h["matched"] for h in result["horizons"]):
        result["status"] = "insufficient_sample"
    return result, series, policy, cohorts


def _evaluate_many(roots, args, keys):
    from argparse import Namespace

    from prajna_core.factor import fixed

    if not keys or len(set(keys)) != len(keys):
        raise ValueError("Expected distinct ETF study authorizations")
    if getattr(args, "compare", False) and len(keys) < 2:
        raise ValueError("Explicit comparison requires at least two reports")
    saved = [fixed.lookup(roots, "etf_multi_fits", key) for key in keys]
    for bound in saved:
        fixed.check_workspace(roots, bound)
        if (args.name, args.cycle) != (bound["name"], bound["cycle_id"]):
            raise ValueError("ETF multi-fit authorization mismatch")
    if any(any(item.get(k) != saved[0].get(k) for k in ("research_grant", "expires_at", "data_kind", "volume_grant", "score_window"))
           or any(item["selection"][k] != saved[0]["selection"][k] for k in ("symbols", "fields", "end", "as_of"))
           for item in saved):
        raise ValueError("ETF batch requires identical live projection authorization")
    research, expiry, personal = saved[0]["research_grant"], saved[0]["expires_at"], saved[0]["data_kind"] == "real"
    with study_access(roots, args, research, expiry, personal, saved[0].get("volume_grant")) as view:
        plans = []
        for key, bound in zip(keys, saved, strict=True):
            request = Namespace(study=bound["study_id"], name=args.name, cycle=args.cycle,
                                split_threshold=bound.get("signal_rule", {}).get("threshold")
                                if bound["factor"] == "etf_volatility" or bound.get("evaluation_mode") == "threshold" else None,
                                event_spacing=bound.get("event_policy", {}).get("min_spacing_sessions"),
                                volume_grant=bound.get("volume_grant"),
                                symbols=bound["selection"]["symbols"] if "score_window" in bound else None,
                                score_start=bound.get("score_window", {}).get("start"),
                                score_end=bound.get("score_window", {}).get("end"))
            binding, definition = _binding(roots, request, view, research, expiry, personal)
            if digest(binding) != key:
                raise ValueError("ETF multi-fit authorization changed")
            plans.append((binding, definition))
        return _compute_batch(roots, view, plans, keys, getattr(args, "compare", False))


def compute_expressions(roots, view, requests, research, *, personal, compare):
    """Execute the current resolved expressions without creating durable calculation grants."""
    plans = [_binding(roots, request, view, research, None, personal, direct=True) for request in requests]
    if any(plan["execution_id"] != req.execution_id for (plan, _), req in zip(plans, requests, strict=True)):
        raise ValueError("ETF expression plan changed while preparing the study")
    keys = [digest(binding) for binding, _ in plans]
    reports, comparison = _compute_batch(roots, view, plans, keys, compare)
    return {"status": "computed", "reports": reports, **({"comparison": comparison} if comparison else {})}


def _compute_batch(roots, view, plans, keys, compare):
    from prajna_core.factor import fixed

    saved = [binding for binding, _ in plans]
    combined = {**saved[0]["selection"], "start": min(item["selection"]["start"] for item in saved)}
    read = view.portfolio_projection if "dataset_id" in saved[0] else view.observations
    projection = read(**combined)
    reports, computed = [], []
    for key, (binding, definition) in zip(keys, plans, strict=True):
        result, series, policy, cohorts = _calculate_report(binding, definition, _study_projection(projection, binding), key)
        receipt = fixed.record(roots, "etf_multi_receipts", result, checkpoint=view.checkpoint)
        reports.append({**result, "receipt_id": receipt})
        computed.append((series, policy, cohorts))
    comparison = None
    if compare:
        shared = {h: set.intersection(*(cohorts[h] for _, _, cohorts in computed))
                  for h in reports[0]["windows"]}
        body = {"schema": "etf-multi-comparison-v1", "workspace_ref": saved[0]["workspace_ref"],
                **({"in_sample": True} if saved[0].get("in_sample") else {}),
                "reports": [r["receipt_id"] for r in reports], "version_id": saved[0]["version_id"],
                "frozen_id": saved[0]["frozen_id"], "selection": combined,
                "score_window": saved[0].get("score_window"), "decision_ready": False,
                "results": {report["receipt_id"]: common_windows(series, required_cohorts=shared, **policy)
                            for report, (series, policy, _) in zip(reports, computed, strict=True)}}
        key = fixed.record(roots, "etf_multi_comparisons", body, checkpoint=view.checkpoint)
        comparison = {**body, "comparison_id": key}
    view.checkpoint()
    return reports, comparison


def evaluate(roots, args):
    from prajna_core.factor import fixed

    saved = fixed.lookup(roots, "etf_multi_fits", args.grant)
    fixed.check_workspace(roots, saved)
    if args.study != saved["study_id"]:
        raise ValueError("ETF multi-fit authorization mismatch")
    return _evaluate_many(roots, args, [args.grant])[0][0]


def evaluate_batch(roots, args):
    reports, comparison = _evaluate_many(roots, args, args.grants)
    return {"status": "computed", "reports": reports, **({"comparison": comparison} if comparison else {})}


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
    from argparse import Namespace

    from prajna_core.factor import fixed

    return [read(roots, Namespace(receipt=key)) for key in fixed.list_keys(roots, "etf_multi_receipts")]


def reuse_in_discovery(roots, args):
    """Pin only the chosen definition and its dependency closure in a strategy.

    The saved result is an immutable pointer, never a decision data grant,
    a label, or an automated promotion. Native Discovery must separately
    authorize the strategy, data, decision date and fields.
    """
    from prajna_core.factor import fixed
    from prajna_core.factor.registry import (
        resolve_factor,
        resolve_upstream,
        resume_study,
        start_study,
    )

    report = read(roots, args)
    original = resume_study(roots, report["study_id"])
    definition = original["resolution"]
    inputs, history, execution = fixed.calculation_plan(roots, original, None)
    if (report["factor"], report["factor_version"], report["parameters"], report["history"],
            report["execution_id"]) != (definition["factor"], definition["version"], definition["parameters"],
                                       history, execution):
        raise ValueError("Research receipt does not match its fixed definition plan")
    if definition["namespace"] not in {"builtin", "workspace"}:
        raise ValueError("Research result is not a shareable fixed definition")
    resolved = resolve_factor(roots, definition["factor"], namespace=definition["namespace"],
                              strategy_id=args.for_strategy, version=definition["version"],
                              parameters=definition["parameters"])
    closure = resolve_upstream(roots, resolved)

    def identity(pin):
        return {k: pin[k] for k in ("factor", "requested", "namespace", "version", "parameters", "calculation_id")}

    if (resolved["calculation_id"] != definition["calculation_id"]
            or [identity(p) for p in closure] != [identity(p) for p in original.get("upstream", [])]):
        raise ValueError("Pinned research dependency closure is unavailable in the strategy")
    # Use the existing registry's exact version selection; never copy research returns or authority.
    pinned = start_study(roots, definition["factor"], strategy_id=args.for_strategy,
                         namespace=definition["namespace"], version=definition["version"],
                         parameters=definition["parameters"])
    reopened = resume_study(roots, pinned["study_id"], strategy_id=args.for_strategy)
    if fixed.calculation_plan(roots, reopened, None) != (inputs, history, execution):
        raise ValueError("Strategy pin differs from the chosen research calculation")
    return {"status": "definition_pinned", "study_id": pinned["study_id"], "strategy_id": args.for_strategy,
            "factor": definition["factor"], "namespace": definition["namespace"], "version": definition["version"],
            "parameters": definition["parameters"], "upstream": [identity(p) for p in closure],
            "calculation_id": definition["calculation_id"], "execution_id": execution,
            "inputs": inputs, "history": history, "decision_authorized": False,
            "formal_validation_eligible": False, "shadow_eligible": False}


def list_comparisons(roots, receipts):
    from prajna_core.factor import fixed

    results = []
    for key in fixed.list_keys(roots, "etf_multi_comparisons"):
        body = fixed.lookup(roots, "etf_multi_comparisons", key)
        fixed.check_workspace(roots, body)
        if body["schema"] != "etf-multi-comparison-v1":
            raise ValueError("Unknown comparison record")
        if set(body["reports"]) <= set(receipts):
            results.append({**body, "comparison_id": key})
    return results
