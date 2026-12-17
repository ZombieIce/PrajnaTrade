"""Private descriptive fit from a frozen Development projection, without a strategy."""

from collections import Counter
from math import isfinite
from statistics import fmean

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_research_cycles import native_etf_discovery
from prajna_core.factor import fixed
from prajna_core.factor.alignment import Cell
from prajna_core.factor.definitions import BUILTINS
from prajna_core.factor.etf_diagnostics import describe, diagnostic_policy
from prajna_core.factor.etf_study_profile import FactorProfile, profile_options, profile_policy
from prajna_core.factor.expression import evaluate_projected_asset
from prajna_core.factor.label_returns import LabelWindow
from prajna_core.factor.registry import resume_study
from prajna_core.market.pit import available_by, observed_signal_clock, observed_signal_cutoff
from prajna_core.workspace.setup import owner_workspace_reference

_HORIZONS = (1, 5, 20)
_FIELDS = ["etf_close", "suspended"]
_EXTENSIONS = {"etf_trend", "etf_returns", "etf_breakout", "etf_volatility", "etf_price_volume"}
_MOMENTUM = "etf_momentum"


def _signal_rule(name, threshold):
    if name == "etf_volatility":
        if threshold is None or not isfinite(threshold) or threshold < 0:
            raise ValueError("Volatility requires a finite nonnegative predeclared split threshold")
        return {"rule": "above", "threshold": threshold}
    if threshold is not None:
        raise ValueError("A split threshold is supported only for volatility")
    if name == _MOMENTUM:
        return None
    if name == "etf_breakout":
        return {"rule": "price_breakout"}
    return {"rule": "above", "threshold": 0.0}


def _plan(roots, args, view, *, research, symbol, end, expiry, personal, threshold=None, diagnostics=None,
          profile_settings=None):
    meta = view.metadata
    selected, days = meta["selection"], meta["dev_calendar"]
    if (meta["purpose"] != "historical_discovery" or meta["clock"] != observed_signal_clock()
            or meta["data_kind"] != ("real" if personal else "synthetic")
            or symbol not in selected["symbols"]
            or end not in days):
        raise ValueError("Expected a single authorized ETF and a historical Development fit session")
    study = resume_study(roots, args.study)
    resolved = study["resolution"]
    name = resolved["factor"]
    if (resolved["namespace"] != "builtin" or name not in (_EXTENSIONS | {_MOMENTUM})
            or resolved["version"] != digest(BUILTINS[name])):
        raise ValueError("Expected an allowed pinned built-in ETF study")
    if name != _MOMENTUM and personal:
        raise ValueError("Extended ETF studies require a synthetic engineering cycle")
    rule = _signal_rule(name, threshold)
    schema = "etf-momentum-fit-v1"
    versioned = {}
    if diagnostics is not None:
        schema = "etf-momentum-fit-v2"
        versioned["diagnostics_policy"] = diagnostics
    if rule is not None:
        schema = "etf-stat-fit-v2" if diagnostics is not None else "etf-stat-fit-v1"
        versioned.update(signal_rule=rule, analysis_policy=profile_policy(rule, **(profile_settings or {})))
    elif any(value is not None for value in (profile_settings or {}).values()):
        raise ValueError("Profile settings require an extended synthetic ETF study")
    inputs, history, execution = fixed.calculation_plan(roots, study, None)
    fields = sorted(inputs.keys() | set(_FIELDS))
    if not set(fields) <= set(selected["fields"]):
        raise ValueError("Required ETF study fields are not authorized in this cycle")
    warmup = meta["warmup"][-(history - 1):] if history > 1 else []
    selection = {"symbols": [symbol], "fields": fields, "start": warmup[0] if warmup else days[0], "end": end}
    return {
        "scope": "fixed_etf_discovery", "schema": schema, "purpose": "descriptive_close_fit",
        **versioned, "decision_input": False, "decision_ready": False,
        "formal_validation_eligible": False, "shadow_eligible": False, "price_basis": "unadjusted",
        "workspace_ref": owner_workspace_reference(roots), "research_grant": research, "expires_at": expiry,
        "name": args.name, "study_id": args.study, "factor": resolved["factor"], "version": resolved["version"],
        "parameters": resolved["parameters"], "calculation_id": resolved["calculation_id"], "execution_id": execution,
        **{k: meta[k] for k in ("data_kind", "cycle_id", "frozen_id", "build_id", "version_id", "dev_snapshot_id",
                                "evidence_plan_id", "calendar_sha256", "clock")},
        "selection": selection, "symbol": symbol, "warmup_used": len(warmup), "development_start": days[0],
        "fit_at": observed_signal_cutoff(end, meta["clock"]).isoformat(), "fit_session": end,
        "windows": list(_HORIZONS), **view.evidence(**selection),
    }, resolved, history


def _access(roots, args, research, expiry, personal):
    fixed.live(expiry)
    return native_etf_discovery(roots, args.name, args.cycle, research, allow_real_prices=personal,
                                consumer_deadline=package_instant(expiry, "expires_at"))


def authorize(roots, args):
    if not args.diagnostics and (args.rolling_sessions is not None or args.rolling_min_pairs is not None):
        raise ValueError("Rolling settings need explicit ETF diagnostics authorization")
    diagnostics = diagnostic_policy(args.rolling_sessions, args.rolling_min_pairs) if args.diagnostics else None
    settings = {name: getattr(args, name) for name in ("event_spacing", "quantile_lookback", "quantile_min_history")}
    if args.stationarity:
        settings["stationarity_on"] = True
    with _access(roots, args, args.research_grant, args.expires_at, args.personal_research) as view:
        grant, *_ = _plan(roots, args, view, research=args.research_grant, symbol=args.symbol,
                         end=args.fit_session, expiry=args.expires_at, personal=args.personal_research,
                         threshold=args.split_threshold, diagnostics=diagnostics, profile_settings=settings)
        key = fixed.record(roots, "etf_fits", grant, checkpoint=view.checkpoint)
        return {**grant, "grant_id": key, "status": "authorized"}


def _series(projection, resolved, prefix, history):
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
    fields = {"etf_close": [c.value if c else None for c in cells]}
    if "etf_volume" in resolved["definition"]["inputs"]:
        fields["etf_volume"] = [rows.get((day, "etf_volume"), {}).get("value") for day in sessions]
    start = len(projection["warmup"])
    first_new = start + len(prefix)
    offset = max(0, first_new - history + 1) if prefix else 0
    decisions = evaluate_projected_asset(resolved, sessions, fields, status, offset=offset)
    return prefix + decisions[first_new - offset:], cells[start:], status[start:]


def _window(horizon, sample, total, fit_at, grant, profile):
    """Matched event windows. No same-close fill, compounding or portfolio inference."""
    decisions, cells, status = sample
    rule, diagnostics = grant.get("signal_rule"), grant.get("diagnostics_policy")
    positive, nonpositive, pairs = [], [], []
    losses = Counter()
    last = None
    overlapping = 0
    for index, row in enumerate(decisions):
        exit_index = index + horizon
        if exit_index >= total:
            losses["clipped"] += 1
        elif exit_index >= len(decisions):
            losses["pending"] += 1
        elif row["reason"]:
            losses["signal:" + row["reason"]] += 1
        elif status[exit_index] != "observed":
            losses["exit:" + status[exit_index]] += 1
        else:
            # Same statistical close path as labels: no opening-status inference.
            window = LabelWindow(cells[index], cells[exit_index], "tradable", "tradable")
            outcome = window.measure({"metrics": ["raw"]}, [], None, None)["raw"]
            if outcome["reason"]:
                losses[outcome["reason"]] += 1
                continue
            if not available_by(outcome["mature_at"], fit_at):
                losses["pending"] += 1
                continue
            selected = (row["value"] is True if rule and rule["rule"] == "price_breakout"
                        else row["value"] > (rule["threshold"] if rule else 0))
            sample = positive if selected else nonpositive
            sample.append(outcome["value"])
            if diagnostics is not None or profile is not None:
                pairs.append((index, row["value"], outcome["value"]))
            overlapping += int(last is not None and index < last)
            last = exit_index
    matched = len(positive) + len(nonpositive)
    yes, no = ("selected", "other") if rule else ("positive", "nonpositive")
    groups = {yes: len(positive), no: len(nonpositive),
              f"{yes}_mean": fmean(positive) if positive else None,
              f"{no}_mean": fmean(nonpositive) if nonpositive else None}
    lookback = grant["parameters"]["days"]
    study = {} if diagnostics is None else {
        "diagnostics": describe(pairs, [row["session"] for row in decisions], horizon, lookback, diagnostics,
                                regression=rule is not None),
    }
    hold = fmean(positive + nonpositive) if matched else None
    contrasts = {} if profile is None else profile.matched(pairs, hold)
    return {
        **study, **contrasts, "kind": "statistical", "path": "close_close",
        "sessions": horizon, "matched": matched, **groups,
        "hold_mean": hold,
        "timing_mean": fmean(positive + [0.0] * len(nonpositive)) if matched else None,
        "overlapping": overlapping, "pending": losses.pop("pending", 0), "clipped": losses.pop("clipped", 0),
        "losses": dict(losses),
    }


def _report_group(fit, extended):
    return f"etf_stat_receipts-{fit}" if extended else "receipts"


def _cache_group(fit):
    return f"etf_stat_signals-{fit}"


def _stable_binding(grant):
    """Everything except the advancing fit end, its evidence, and its own deadline."""
    bound = {k: v for k, v in grant.items() if k not in {"fit_session", "fit_at", "evidence_id", "expires_at"}}
    bound["selection"] = {k: v for k, v in grant["selection"].items() if k != "end"}
    return digest(bound)


def _prefix_fit(roots, view, grant, args):
    """Verify the earlier and current authorizations before opening either cache or prices."""
    old = fixed.lookup(roots, "etf_fits", args.extend_from)
    fixed.check_workspace(roots, old)
    fixed.live(old["expires_at"])
    if _stable_binding(old) != _stable_binding(grant) or old["fit_session"] >= grant["fit_session"]:
        raise ValueError("ETF prefix needs the same fit scope and an earlier cutoff")
    if old["fit_session"] not in view.metadata["dev_calendar"] or old["selection"]["end"] != old["fit_session"]:
        raise ValueError("Invalid earlier ETF fit window")
    evidence = view.evidence(**old["selection"])
    if evidence != {k: old[k] for k in evidence}:
        raise ValueError("Earlier ETF fit evidence no longer matches")
    return old


def _scope_labels(grant):
    return {key: grant.get(key) for key in ("scope", "data_kind")}


def _signal_cache(fit, grant, decisions):
    return {"schema": "etf-stat-signal-cache-v1", **_scope_labels(grant), "fit_grant": fit,
            "evidence_id": grant["evidence_id"], "decisions": decisions}


def _cache_row(row, session):
    if not isinstance(row, dict) or row.keys() != {"session", "reason", "value"} or row["session"] != session:
        return False
    value, reason = row["value"], row["reason"]
    return (value is None and isinstance(reason, str) and bool(reason)) or (
        reason is None and (type(value) is bool or (type(value) is float and isfinite(value)))
    )


def _cached_prefix(roots, args, old, sessions, checkpoint):
    checkpoint()
    scope = _scope_labels(old)
    previous = fixed.lookup(roots, _report_group(args.extend_from, True), args.prior_receipt)
    if (not isinstance(previous, dict) or previous.get("schema") not in ("etf-stat-report-v1", "etf-stat-report-v2")
            or previous.get("grant_id") != args.extend_from or _scope_labels(previous) != scope
            or previous.get("evidence_id") != old["evidence_id"]
            or scope != {"scope": "fixed_etf_discovery", "data_kind": "synthetic"}):
        raise ValueError("Earlier ETF report does not match this grant")
    checkpoint()
    packet = fixed.lookup(roots, _cache_group(args.extend_from), previous.get("signal_cache_id"))
    expected = [day for day in sessions if day <= old["fit_session"]]
    rows = packet.get("decisions") if isinstance(packet, dict) else None
    if (not isinstance(rows, list) or len(rows) != len(expected)
            or any(not _cache_row(row, day) for row, day in zip(rows, expected, strict=True))
            or packet != _signal_cache(args.extend_from, old, rows)
            or digest(rows) != previous.get("decision_series_id")):
        raise ValueError("Earlier ETF signal cache does not match this fit scope")
    return rows


def evaluate(roots, args):
    if args.verify is not None:
        sha256_text(args.verify, "ETF fit receipt")
    extending = args.extend_from is not None
    if extending != (args.prior_receipt is not None) or (extending and args.verify is not None):
        raise ValueError("Provide both prefix fit and prior receipt, separately from independent verification")
    if extending:
        sha256_text(args.extend_from, "earlier ETF fit grant")
        sha256_text(args.prior_receipt, "earlier ETF report receipt")
    saved = fixed.lookup(roots, "etf_fits", args.grant)
    fixed.check_workspace(roots, saved)
    if (args.study, args.name, args.cycle) != (saved["study_id"], saved["name"], saved["cycle_id"]):
        raise ValueError("ETF fit authorization mismatch")
    research, expiry, personal = saved["research_grant"], saved["expires_at"], saved["data_kind"] == "real"
    diagnostics = None
    if saved["schema"] in ("etf-momentum-fit-v2", "etf-stat-fit-v2"):
        policy = saved["diagnostics_policy"]
        diagnostics = diagnostic_policy(policy["rolling_sessions"], policy["rolling_min_pairs"])
    settings = profile_options(saved["analysis_policy"]) if "analysis_policy" in saved else None
    with _access(roots, args, research, expiry, personal) as view:
        threshold = saved["signal_rule"]["threshold"] if saved["factor"] == "etf_volatility" else None
        grant, resolved, history = _plan(roots, args, view, research=research, symbol=saved["symbol"],
                                end=saved["fit_session"], expiry=expiry, personal=personal, threshold=threshold,
                                         diagnostics=diagnostics, profile_settings=settings)
        if digest(grant) != args.grant:
            raise ValueError("ETF fit authorization no longer matches this projection")
        rule = grant.get("signal_rule")
        if extending and rule is None:
            raise ValueError("Incremental comparison is only supported for extended synthetic studies")
        old = _prefix_fit(roots, view, grant, args) if extending else None

        def checkpoint():
            view.checkpoint()
            if old is not None:
                fixed.live(old["expires_at"])

        days = view.metadata["dev_calendar"]
        prefix = _cached_prefix(roots, args, old, days, checkpoint) if old is not None else []
        # Still verify current payload integrity: only computation of the
        # prefix signals is reused, not data authorization or label outcomes.
        projection = view.observations(**grant["selection"])
        checkpoint()
        sample = _series(projection, resolved, prefix, history)
        decisions = sample[0]
        fit_at = package_instant(grant["fit_at"], "fit_at")
        profile = FactorProfile(decisions, grant["analysis_policy"]) if rule is not None else None
        horizons = [_window(h, sample, len(days), fit_at, grant, profile) for h in _HORIZONS]
        schema = "etf-momentum-report-v2" if diagnostics is not None else "etf-momentum-report-v1"
        if rule is not None:
            schema = "etf-stat-report-v2" if diagnostics is not None else "etf-stat-report-v1"
        extra = profile.report() if profile is not None else {}
        result = {
            **grant, **extra, "schema": schema, "grant_id": args.grant,
            "status": "computed" if any(w["matched"] for w in horizons) else "insufficient_sample",
            "development_sessions": len(decisions), "decision_series_id": digest(decisions),
            "signal_losses": dict(Counter(r["reason"] for r in decisions if r["reason"])),
            "evidence_gaps": dict(Counter(g["reason"] for g in projection["gaps"])),
            "contains_l3_evidence": any(r["grade"] == "L3" for r in projection["observations"]),
            "executable_open": {"value": None, "reason": "opening_execution_evidence_unavailable"},
            "comparison": (
                "matched_close_windows: selected_signal_else_cash_zero_vs_always_hold" if rule
                else "matched_close_windows: positive_momentum_else_cash_zero_vs_always_hold"
            ),
            "limitations": ["descriptive_only", "overlapping_windows_not_independent", "not_executable",
                            "no_costs_or_dividends", "not_proof_of_original_release_or_significance"],
            "horizons": horizons,
        }
        group = _report_group(args.grant, bool(rule))
        if rule:
            packet = _signal_cache(args.grant, grant, decisions)
            result["signal_cache_id"] = digest(packet)
            if args.verify is None:
                fixed.record(roots, _cache_group(args.grant), packet, checkpoint=checkpoint)
        if args.verify is None:
            key = fixed.record(roots, group, result, checkpoint=checkpoint)
        else:
            # Recompute first; never open a receipt from a different scope or
            # repair a missing/damaged archive as a side effect of verification.
            key = digest(result)
            checkpoint()
            if key != args.verify or fixed.lookup(roots, group, key) != result:
                raise ValueError("ETF study receipt mismatch")
        checkpoint()
        return {**result, "receipt_id": key}
