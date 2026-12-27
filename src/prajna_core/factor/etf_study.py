"""Private descriptive fit from a frozen Development projection, without a strategy."""

from collections import Counter
from math import fsum, isclose, isfinite
from statistics import fmean

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_research_cycles import native_etf_discovery
from prajna_core.factor import fixed
from prajna_core.factor.alignment import Cell
from prajna_core.factor.definitions import BUILTINS
from prajna_core.factor.etf_diagnostics import describe, diagnostic_policy
from prajna_core.factor.etf_study_events import event_signals
from prajna_core.factor.expression import evaluate_projected_asset, evaluate_projected_closes
from prajna_core.factor.label_returns import LabelWindow
from prajna_core.factor.registry import resume_study
from prajna_core.market.pit import available_by, observed_signal_clock, observed_signal_cutoff
from prajna_core.workspace.setup import owner_workspace_reference

_HORIZONS = (1, 5, 20)
_FIELDS = ["etf_close", "suspended"]


def study_rule(name, threshold, spacing):
    if name == "etf_volatility":
        if threshold is None or not isfinite(threshold) or threshold < 0:
            raise ValueError("Volatility requires a finite nonnegative predeclared split threshold")
        if spacing is not None:
            raise ValueError("Event spacing requires the pinned ETF breakout study")
        return {"signal_rule": {"rule": "above", "threshold": threshold}}
    if threshold is not None:
        raise ValueError("A split threshold is supported only for volatility")
    if name == "etf_breakout":
        spacing = 5 if spacing is None else spacing
        if type(spacing) is not int or not 1 <= spacing <= 252:
            raise ValueError("Expected 1..252 sessions for minimum ETF event spacing")
        return {"signal_rule": {"rule": "price_breakout"},
                "event_policy": {"min_spacing_sessions": spacing, "trigger": "observed_false_to_true_with_no_gap"}}
    if spacing is not None:
        raise ValueError("Event spacing requires the pinned ETF breakout study")
    if name == "etf_price_volume":
        return {"signal_rule": {"rule": "above", "threshold": 0.0}}
    return {}


def _plan(roots, args, view, *, research, symbol, end, expiry, personal, diagnostics=None, compare_study=None,
          threshold=None, spacing=None):
    meta = view.metadata
    selected, days = meta["selection"], meta["dev_calendar"]
    if (meta["purpose"] != "historical_discovery" or meta["clock"] != observed_signal_clock()
            or meta["data_kind"] != ("real" if personal else "synthetic")
            or symbol not in selected["symbols"] or not set(_FIELDS) <= set(selected["fields"])
            or end not in days):
        raise ValueError("Expected a single authorized ETF and a historical Development fit session")
    study = resume_study(roots, args.study)
    resolved = study["resolution"]
    name = resolved["factor"]
    if (resolved["namespace"] != "builtin" or name not in {"etf_momentum", "etf_breakout", "etf_volatility", "etf_price_volume"}
            or resolved["version"] != digest(BUILTINS[name])):
        raise ValueError("Expected a pinned built-in ETF study")
    rule = study_rule(name, threshold, spacing)
    inputs, history, execution = fixed.calculation_plan(roots, study, None)
    fields = sorted(inputs.keys() | set(_FIELDS))
    if not set(fields) <= set(selected["fields"]):
        raise ValueError("Required ETF study fields are not authorized in this cycle")
    companion = None
    paired = {}
    if compare_study is not None:
        if name != "etf_momentum":
            raise ValueError("Only the pinned momentum study accepts a trend comparison")
        trend = resume_study(roots, compare_study)
        companion = trend["resolution"]
        if (companion["namespace"] != "builtin" or companion["factor"] != "etf_trend"
                or companion["version"] != digest(BUILTINS["etf_trend"])
                or companion["parameters"] != resolved["parameters"]):
            raise ValueError("Expected a pinned built-in etf_trend study with the identical lookback")
        _, trend_history, trend_execution = fixed.calculation_plan(roots, trend, None)
        history = max(history, trend_history)
        paired = {"paired_study": {"study_id": compare_study, "execution_id": trend_execution,
                                  **{k: companion[k] for k in ("factor", "version", "parameters", "calculation_id")}}}
    warmup = meta["warmup"][-(history - 1):]
    selection = {"symbols": [symbol], "fields": fields, "start": warmup[0] if warmup else days[0], "end": end}
    versioned = {} if diagnostics is None else {"diagnostics_policy": diagnostics}
    family = "etf-momentum-trend" if companion is not None else name.replace("_", "-")
    return {
        "scope": "fixed_etf_discovery", "schema": f"{family}-fit-v{2 if diagnostics else 1}",
        "purpose": "descriptive_close_fit", **versioned, **paired, **rule,
        "decision_input": False, "decision_ready": False,
        "formal_validation_eligible": False, "shadow_eligible": False, "price_basis": "unadjusted",
        "workspace_ref": owner_workspace_reference(roots), "research_grant": research, "expires_at": expiry,
        "name": args.name, "study_id": args.study, "factor": resolved["factor"], "version": resolved["version"],
        "parameters": resolved["parameters"], "calculation_id": resolved["calculation_id"], "execution_id": execution,
        **{k: meta[k] for k in ("data_kind", "cycle_id", "frozen_id", "build_id", "version_id", "dev_snapshot_id",
                                "evidence_plan_id", "calendar_sha256", "clock")},
        "selection": selection, "symbol": symbol, "warmup_used": len(warmup), "development_start": days[0],
        "fit_at": observed_signal_cutoff(end, meta["clock"]).isoformat(), "fit_session": end,
        "windows": list(_HORIZONS), **view.evidence(**selection),
    }, resolved, companion


def _access(roots, args, research, expiry, personal, *, volume=False):
    fixed.live(expiry)
    return native_etf_discovery(roots, args.name, args.cycle, research, allow_real_prices=personal,
                                consumer_deadline=package_instant(expiry, "expires_at"),
                                allow_volume_extension=volume)


def authorize(roots, args):
    if not args.diagnostics and (args.rolling_sessions is not None or args.rolling_min_pairs is not None):
        raise ValueError("Rolling settings need explicit ETF diagnostics authorization")
    diagnostics = diagnostic_policy(args.rolling_sessions, args.rolling_min_pairs) if args.diagnostics else None
    study = resume_study(roots, args.study)["resolution"]
    with _access(roots, args, args.research_grant, args.expires_at, args.personal_research,
                 volume=study["namespace"] == "builtin" and study["factor"] == "etf_price_volume") as view:
        grant, _, _ = _plan(roots, args, view, research=args.research_grant, symbol=args.symbol,
                         end=args.fit_session, expiry=args.expires_at, personal=args.personal_research,
                         diagnostics=diagnostics, compare_study=args.compare_study,
                         threshold=args.split_threshold, spacing=args.event_spacing)
        key = fixed.record(roots, "etf_fits", grant, checkpoint=view.checkpoint)
        return {**grant, "grant_id": key, "status": "authorized"}


def study_series(projection, resolved, companion=None, *, inputs=None, upstream=None):
    # #227 already admits each field at that session's own cutoff. Never compact gaps.
    sessions = projection["warmup"] + projection["dev_calendar"]
    rows = {(row["session"], row["field"]): row for row in projection["observations"]}
    cells, status = [], []
    for day in sessions:
        halted = rows.get((day, "suspended"), {}).get("value")
        row = rows.get((day, "etf_close"))
        price = float(row["value"]) if row else None
        state = "observed" if halted is False else "suspended" if halted else "missing"
        if price is None or not 0 < price < float("inf"):
            state = "missing"
        status.append(state)
        # The modeled cutoff admits the pair of price and status together.
        # It never substitutes an L3 assumption for a publication timestamp.
        cells.append(Cell(
            asset=row["symbol"], field=row["field"], unit=row["unit"], basis="raw",
            economic_at=row["effective_at"], available_at=row["release"]["upper"], usable_at=row["cutoff"],
            lag_seconds=None, value=price, reason=None,
        ) if state == "observed" else None)
    closes = [c.value if c else None for c in cells]
    inputs = resolved["definition"]["inputs"] if inputs is None else inputs
    fields = {field: closes if field == "etf_close" else
              [rows.get((day, field), {}).get("value") for day in sessions] for field in inputs}
    decisions = evaluate_projected_asset(resolved, sessions, fields, status, upstream=upstream)
    start = len(projection["warmup"])
    paired = None if companion is None else evaluate_projected_closes(companion, sessions, closes, status)[start:]
    return decisions[start:], cells[start:], status[start:], paired


def volume_audit(projection, decisions, lookback):
    dates = projection["warmup"] + projection["dev_calendar"]
    rows = {(row["session"], row["field"]): row for row in projection["observations"]}
    volumes = [rows.get((day, "etf_volume"), {}).get("value") for day in dates]
    closes = [rows.get((day, "etf_close"), {}).get("value") for day in dates]
    signal = next((row for row in decisions if row["reason"] is None), None)
    check = None
    if signal is not None:
        end = dates.index(signal["session"])
        start = end - lookback
        if start < 0 or None in closes[start:end + 1] or None in volumes[start + 1:end + 1]:
            raise ValueError("Computed volume-weighted signal has an incomplete source window")
        denominator = sum(volumes[start + 1:end + 1])
        numerator = fsum((float(closes[i]) / float(closes[i - 1]) - 1) * volumes[i]
                         for i in range(start + 1, end + 1))
        if not denominator or not isclose(numerator / denominator, signal["value"], rel_tol=1e-10, abs_tol=1e-12):
            raise ValueError("Volume-weighted return arithmetic audit disagrees with the pinned expression")
        check = {"start": dates[start], "end": dates[end], "returns": lookback, "numerator": numerator,
                 "denominator_units": denominator, "independent_ratio": numerator / denominator,
                 "expression_ratio": signal["value"]}
    counts = Counter(g["reason"] for g in projection["gaps"] if g["field"] == "etf_volume")
    return {"sessions": len(dates), "volume_present": sum(v is not None for v in volumes),
            "volume_zero": sum(v == 0 for v in volumes) + counts.get("zero_volume", 0),
            "volume_missing_or_excluded": sum(v is None for v in volumes), "volume_gap_reasons": dict(counts),
            "suspended": sum(rows.get((day, "suspended"), {}).get("value") is True for day in dates),
            "unit": "units", "first_complete_window": check}


def study_window(horizon, decisions, cells, status, total, fit_at, diagnostics, lookback, companion=None, *,
            rule=None, events=None, cohort=None, matched_dates=None, association_only=False, cohort_loss="other_asset_unavailable"):
    """Matched event windows. No same-close fill, compounding or portfolio inference."""
    positive, nonpositive, pairs, unconditional = [], [], [], []
    trend_positive, trend_nonpositive, trend_pairs = [], [], []
    disagreement = 0
    losses, event_losses = Counter(), Counter()
    event_values = []
    last = event_last = None
    overlapping = event_overlapping = 0

    def reject(index, reason):
        losses[reason] += 1
        if events is not None and index in events:
            event_losses[reason] += 1
    for index, row in enumerate(decisions):
        exit_index = index + horizon
        if exit_index >= total:
            reject(index, "clipped")
        elif exit_index >= len(decisions):
            reject(index, "pending")
        elif row["reason"]:
            reject(index, "signal:" + row["reason"])
        elif companion is not None and companion[index]["reason"]:
            reject(index, "trend:" + companion[index]["reason"])
        elif status[index] != "observed":
            reject(index, "signal:" + status[index])
        elif status[exit_index] != "observed":
            reject(index, "exit:" + status[exit_index])
        else:
            # Same statistical close path as labels: no opening-status inference.
            window = LabelWindow(cells[index], cells[exit_index], "tradable", "tradable")
            outcome = window.measure({"metrics": ["raw"]}, [], None, None)["raw"]
            if outcome["reason"]:
                reject(index, outcome["reason"])
                continue
            if not available_by(outcome["mature_at"], fit_at):
                reject(index, "pending")
                continue
            dates = (row["session"], decisions[exit_index]["session"])
            if cohort is not None and dates not in cohort:
                reject(index, cohort_loss)
                continue
            if matched_dates is not None:
                matched_dates.add(dates)
            unconditional.append(outcome["value"])
            if not association_only:
                selected = (row["value"] is True if rule and rule["rule"] == "price_breakout"
                            else row["value"] > (rule["threshold"] if rule else 0))
                (positive if selected else nonpositive).append(outcome["value"])
            if events is not None and index in events:
                event_values.append(outcome["value"])
                event_overlapping += int(event_last is not None and index < event_last)
                event_last = exit_index
            if diagnostics is not None:
                pairs.append((index, row["value"], outcome["value"]))
            if companion is not None:
                trend = companion[index]["value"]
                (trend_positive if trend > 0 else trend_nonpositive).append(outcome["value"])
                disagreement += int((row["value"] > 0) != (trend > 0))
                if diagnostics is not None:
                    trend_pairs.append((index, trend, outcome["value"]))
            overlapping += int(last is not None and index < last)
            last = exit_index
    matched = len(unconditional)
    study = {} if diagnostics is None else {
        "diagnostics": describe(pairs, [row["session"] for row in decisions], horizon, lookback, diagnostics),
    }
    paired = {} if companion is None else {
        "direction_disagreement": disagreement,
        "trend": {
            "positive": len(trend_positive), "nonpositive": len(trend_nonpositive),
            "positive_mean": fmean(trend_positive) if trend_positive else None,
            "nonpositive_mean": fmean(trend_nonpositive) if trend_nonpositive else None,
            "timing_mean": fmean(trend_positive + [0.0] * len(trend_nonpositive)) if matched else None,
            **({"diagnostics": describe(trend_pairs, [row["session"] for row in decisions], horizon, lookback,
                                        diagnostics)} if diagnostics is not None else {}),
        },
    }
    hold = fmean(unconditional) if association_only and matched else fmean(positive + nonpositive) if matched else None
    yes, no = ("selected", "other") if rule else ("positive", "nonpositive")
    groups = {yes: len(positive), no: len(nonpositive),
              f"{yes}_mean": fmean(positive) if positive else None,
              f"{no}_mean": fmean(nonpositive) if nonpositive else None}
    if association_only:
        groups = {}
    event_report = {}
    if events is not None:
        average = fmean(event_values) if event_values else None
        event_report = {"price_events": {"paired": len(event_values), "mean": average,
                                        "always_hold_mean": hold, "overlapping": event_overlapping,
                                        "losses": dict(event_losses),
                                        "event_minus_always_hold": average - hold if event_values else None}}
    return {
        **study, **paired, **event_report,
        "kind": "statistical", "path": "close_close",
        "sessions": horizon, "matched": matched, **groups,
        "hold_mean": hold,
        "timing_mean": fmean(positive + [0.0] * len(nonpositive)) if matched and not association_only else None,
        "overlapping": overlapping, "pending": losses.pop("pending", 0), "clipped": losses.pop("clipped", 0),
        "losses": dict(losses),
    }


def evaluate(roots, args):
    if args.verify is not None:
        sha256_text(args.verify, "ETF fit receipt")
    saved = fixed.lookup(roots, "etf_fits", args.grant)
    fixed.check_workspace(roots, saved)
    if (args.study, args.name, args.cycle) != (saved["study_id"], saved["name"], saved["cycle_id"]):
        raise ValueError("ETF fit authorization mismatch")
    research, expiry, personal = saved["research_grant"], saved["expires_at"], saved["data_kind"] == "real"
    diagnostics = None
    if saved["schema"] in ("etf-momentum-fit-v2", "etf-momentum-trend-fit-v2",
                            "etf-breakout-fit-v2", "etf-volatility-fit-v2", "etf-price-volume-fit-v2"):
        policy = saved["diagnostics_policy"]
        diagnostics = diagnostic_policy(policy["rolling_sessions"], policy["rolling_min_pairs"])
    with _access(roots, args, research, expiry, personal, volume=saved["factor"] == "etf_price_volume") as view:
        grant, resolved, companion = _plan(roots, args, view, research=research, symbol=saved["symbol"],
                                end=saved["fit_session"], expiry=expiry, personal=personal, diagnostics=diagnostics,
                                            compare_study=saved.get("paired_study", {}).get("study_id"),
                                            threshold=(saved["signal_rule"]["threshold"] if saved["factor"] == "etf_volatility" else None),
                                            spacing=saved.get("event_policy", {}).get("min_spacing_sessions"))
        if digest(grant) != args.grant:
            raise ValueError("ETF fit authorization no longer matches this projection")
        projection = view.observations(**grant["selection"])
        decisions, cells, status, trend = study_series(projection, resolved, companion)
        total = len(view.metadata["dev_calendar"])
        fit_at = package_instant(grant["fit_at"], "fit_at")
        lookback = grant["parameters"]["days"]
        rule = grant.get("signal_rule")
        events, ignores = None, {}
        if "event_policy" in grant:
            events, ignores = event_signals(decisions, grant["event_policy"]["min_spacing_sessions"])
        horizons = [study_window(h, decisions, cells, status, total, fit_at, diagnostics, lookback, trend,
                            rule=rule, events=events) for h in _HORIZONS]
        result = {
            **grant, "schema": grant["schema"].replace("-fit-", "-report-"),
            "grant_id": args.grant,
            "status": "computed" if any(w["matched"] for w in horizons) else "insufficient_sample",
            "development_sessions": len(decisions), "decision_series_id": digest(decisions),
            "signal_losses": dict(Counter(r["reason"] for r in decisions if r["reason"])),
            "evidence_gaps": dict(Counter(g["reason"] for g in projection["gaps"])),
            "contains_l3_evidence": any(r["grade"] == "L3" for r in projection["observations"]),
            "executable_open": {"value": None, "reason": "opening_execution_evidence_unavailable"},
            **({"trend_series_id": digest(trend),
                "trend_signal_losses": dict(Counter(r["reason"] for r in trend if r["reason"]))}
               if trend is not None else {}),
            **({"price_event_signals": {"selected_on_decision_axis": len(events), "ignored": ignores}}
               if events is not None else {}),
            **({"volume_audit": volume_audit(projection, decisions, lookback)}
               if grant["factor"] == "etf_price_volume" else {}),
            "comparison": ("matched_close_windows: positive_momentum_and_trend_each_else_cash_zero_vs_always_hold"
                           if trend is not None else "matched_close_windows: selected_signal_else_cash_zero_vs_always_hold"
                           if rule else "matched_close_windows: positive_momentum_else_cash_zero_vs_always_hold"),
            "limitations": ["descriptive_only", "overlapping_windows_not_independent", "not_executable",
                            "no_costs_or_dividends", "not_proof_of_original_release_or_significance"],
            "horizons": horizons,
        }
        if args.verify is None:
            key = fixed.record(roots, "receipts", result, checkpoint=view.checkpoint)
        else:
            # Recompute first; never open a receipt from a different scope or
            # repair a missing/damaged archive as a side effect of verification.
            key = digest(result)
            view.checkpoint()
            if key != args.verify or fixed.lookup(roots, "receipts", key) != result:
                raise ValueError("ETF study receipt mismatch")
        view.checkpoint()
        return {**result, "receipt_id": key}
