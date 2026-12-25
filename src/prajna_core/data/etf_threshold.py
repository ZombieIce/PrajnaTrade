"""One authorized fixed calendar, five isolated accounts, no new snapshot or split."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from math import fsum

from prajna_core.adapters.decision_runtime import PackageDecision
from prajna_core.adapters.observed_replay import OBSERVED_EXECUTION, ObservedPanel, run_observed
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data import etf_threshold_reports
from prajna_core.data.etf_research_cycles import native_etf_discovery
from prajna_core.data.etf_threshold_model import L3_OPEN, assumed_daily_cell, modeled_open
from prajna_core.market.pit import (
    available_by,
    observed_signal_clock,
    observed_signal_cutoff,
    session_cutoff,
)
from prajna_core.registry import RestrictedRunner
from prajna_core.registry.defaults import CASH_SETTINGS, package_defaults
from prajna_core.registry.threshold import SYMBOLS, THRESHOLDS, check_package

_FIELDS = ["etf_close", "etf_open", "suspended"]
_MAX_RETRIES = 3
REAL_FORWARD_PHASE_SCOPE = "native_etf_real_forward_phase_projection_v1"
REAL_FORWARD_PHASE_PURPOSE = "personal_real_forward_phase_economics_only"


def real_forward_phase_projection(projection):
    """Identify the separate price-only computation shape, never authority."""
    return (projection.get("scope") == REAL_FORWARD_PHASE_SCOPE
            and projection.get("purpose") == REAL_FORWARD_PHASE_PURPOSE
            and projection.get("data_kind") == "real" and projection.get("actual_forward") is False
            and projection.get("formal_validation_eligible") is False and projection.get("shadow_eligible") is False
            and "dividend_evidence" not in projection)


DELAYED_FORWARD_PHASE_SCOPE = "native_etf_delayed_forward_phase_projection_v1"
DELAYED_FORWARD_PHASE_PURPOSE = "personal_delayed_daily_phase_economics_only"


def delayed_forward_phase_projection(projection):
    """B's checked delayed daily proxy, deliberately not A's timely truth."""
    return (projection.get("scope") == DELAYED_FORWARD_PHASE_SCOPE
            and projection.get("purpose") == DELAYED_FORWARD_PHASE_PURPOSE
            and projection.get("data_kind") in ("real", "synthetic") and projection.get("actual_forward") is False
            and projection.get("formal_validation_eligible") is False and projection.get("shadow_eligible") is False
            and "dividend_evidence" not in projection)


def delayed_daily_cell(row, cutoff):
    """Actual stored receipt/read evidence, never fabricated at the session opening."""
    return (row is not None and row.get("grade") == "L3"
            and row.get("reason") == "delayed_daily_price_proxy"
            and available_by(row["effective_at"], cutoff)
            and available_by(row["release"]["upper"], cutoff)
            and datetime.fromisoformat(row["effective_at"]) <= datetime.fromisoformat(row["release"]["upper"]))


class HistoryScopeError(ValueError):
    """The frozen Development calendar is not inside the Strategy Package request."""


def _price(row):
    price = float(row["value"])
    if not 0 < price < float("inf") or Decimal(str(price)) != Decimal(row["value"]):
        raise ValueError("Invalid price or loss of threshold precision")
    return price


def _timely(row, cutoff):
    # #227 admits at 15:31. An opening needs a separate, earlier proof;
    # neither a day label nor an L3 assumption constitutes one.
    return (row is not None and row["grade"] in ("L1", "L2")
            and available_by(row["effective_at"], cutoff)
            and available_by(row["release"]["upper"], cutoff))


@dataclass(frozen=True, kw_only=True)
class FixedPanel(ObservedPanel):
    """Admit raw closes only; openings never depend on future bars."""

    evidence: dict
    modeled: bool = False
    prehistory: tuple[str, ...] = ()

    def openings(self, day):
        prices, blocked = {}, {}
        for symbol in self.symbols:
            row = self.evidence[day, symbol]
            if row["reason"]:
                blocked[symbol] = row["reason"]
            else:
                prices[symbol] = self.bars[day, symbol]["open"]
        return prices, blocked

    def mark(self, symbol, index, cutoff):
        # Fallback for sizing a different leg: at most the previous frozen
        # close. A missing held close never silently supplies a flat return.
        opening = cutoff == session_cutoff(self.dates[index], opening=True)
        day = self.dates[index - int(opening)] if index or not opening else None
        price = self.bars.get((day, symbol), {}).get("close")
        return {"source_date": day if price else None, "age_observed_days": int(opening) if price else None,
                "price": price, "adjusted_close": None}

    def decision_inputs(self, index, cutoff, count):
        day = self.dates[index]
        current = {s: {"close": self.bars[day, s]["close"]} for s in self.symbols
                   if self.bars[day, s]["signal_eligible"]}
        history = {}
        if count:
            # Keep holes on their native sessions; never splice older observations
            # into an N-session risk window. The fixed threshold path requests zero.
            prior = (*self.prehistory[-count:], *self.dates[max(0, index-count):index])[-count:]
            history["bars"] = [
                {"session": d, "rows": [{"symbol": s, "close": self.bars[d, s]["close"]}
                                       for s in self.symbols if self.bars[d, s]["signal_eligible"]]}
                for d in prior
            ]
        return history, {"date_axis": "native_etf", "same_session_bars": current,
                    "missing_same_session": sorted(set(self.symbols) - current.keys()), "missing_history_bars": {}}


def _proof(row):
    if row is None:
        return None
    return {"record_id": row["record_id"], "grade": row["grade"], "effective_at": row["effective_at"],
            "release_upper": row["release"]["upper"]}


def _modeled_close(row, cutoff):
    return (assumed_daily_cell(row)
            and datetime.fromisoformat(row["effective_at"]) == cutoff.replace(hour=15, minute=0))


def _modeled_price(row):
    try:
        return _price(row) if row else None
    except (ValueError, TypeError, ArithmeticError):
        return None


def daily_panel(projection, *, modeled=False, symbols=SYMBOLS, prehistory=(), phase_status=False):
    """Assemble authorized sessions. Prehistory is decision input, never an execution day."""
    delayed = phase_status and delayed_forward_phase_projection(projection)
    if phase_status and (modeled or not (real_forward_phase_projection(projection) or delayed or (
            projection.get("scope") == "native_etf_shadow_forward_phase_projection_v1"
            and projection.get("purpose") == "synthetic_forward_phase_economic_rehearsal"
            and projection.get("data_kind") == "synthetic" and projection.get("actual_forward") is False
            and "dividend_evidence" not in projection))):
        raise ValueError("Independent phase statuses require the synthetic price-only rehearsal scope")
    cells = {(r["session"], r["symbol"], r["field"]): r for r in projection["observations"]}
    bars, evidence = {}, {}
    for day in (*prehistory, *projection["dev_calendar"]):
        cutoff = session_cutoff(day, opening=True)
        signal_cutoff = observed_signal_cutoff(day, projection["clock"]) if modeled or phase_status else None
        historical_real = phase_status and real_forward_phase_projection(projection) and day in prehistory
        availability = observed_signal_cutoff(projection["dev_calendar"][-1], projection["clock"]) if historical_real else cutoff
        closing_availability = availability if historical_real else signal_cutoff
        for symbol in symbols:
            close, opening, status = (cells.get((day, symbol, f)) for f in _FIELDS)
            closing_status = status
            if phase_status:
                status = cells.get((day, symbol, "opening_suspended"))
                closing_status = cells.get((day, symbol, "closing_suspended"))
            reason = None
            if delayed:
                availability = datetime.fromisoformat(projection["processing_at"])
                if not delayed_daily_cell(status, availability) or type(status["value"]) is not bool:
                    reason = "opening_status_unproven"
                elif status["value"] is not False:
                    reason = "suspended"
                elif not delayed_daily_cell(opening, availability):
                    reason = "reported_open_missing_or_unverified"
            elif modeled:
                reason = modeled_open(opening, status, day)
            elif not _timely(status, availability) or (phase_status and type(status["value"]) is not bool):
                reason = "opening_status_unproven"
            elif status["value"] is not False:
                reason = "suspended"
            elif not _timely(opening, availability) or datetime.fromisoformat(opening["effective_at"]) != cutoff:
                reason = "opening_price_unproven"
            if delayed:
                price = _price(opening) if reason is None else None
                active = (delayed_daily_cell(closing_status, availability) and closing_status["value"] is False)
                nav_close = _price(close) if active and delayed_daily_cell(close, availability) else None
                proof = {"status": _proof(status), "status_at_open": "delayed_daily_proxy"}
            elif modeled:
                price = _modeled_price(opening) if reason is None else None
                if price is None and reason is None:
                    reason = "reported_open_invalid"
                nav_close = (_modeled_price(close) if _modeled_close(close, signal_cutoff)
                             and close["unit"] == "CNY/unit" else None)
                active = _modeled_close(status, signal_cutoff) and status["unit"] == "flag" and status["value"] is False
                proof = {"status_at_open": "unknown", "daily_status": _proof(status)}
            else:
                price = _price(opening) if reason is None else None
                nav_close = _price(close) if close else None
                active = status is not None and status["value"] is False
                if phase_status:
                    active = (_timely(closing_status, closing_availability) and closing_status["value"] is False)
                    nav_close = nav_close if active and _timely(close, closing_availability) else None
                proof = {"status": _proof(status)}
            evidence[day, symbol] = {"date": day, "symbol": symbol, "reason": reason,
                                      "open": _proof(opening), **proof}
            bars[day, symbol] = {"open": price, "close": nav_close, "signal_eligible": bool(nav_close and active)}
    return FixedPanel(projection["dev_calendar"], symbols, bars, {}, evidence=evidence,
                       modeled=modeled, prehistory=tuple(prehistory))


def _ledger(panel, options, *, decision=None, benchmark=None):
    replay_options = {key: value for key, value in options.items() if key != "max_retries"}
    report = run_observed(panel, decision=decision, benchmark=benchmark, history_counts={},
                          monthly_max_retries=options["max_retries"] if benchmark is not None else None,
                          **replay_options)
    curve = [{k: point[k] for k in ("date", "nav", "shares", "cash", "valuation_gaps")}
             for point in report["equity_curve"]]
    initial = options["initial_cash"]
    complete = bool(report["fills"]) and report["metrics"]["raw_price_return"] is not None
    peak, drawdown = initial, 0.0
    if complete:
        for point in curve:
            peak = max(peak, point["nav"])
            drawdown = min(drawdown, point["nav"] / peak - 1)
    state = report["strategy_state"]
    last = report["order_attempts"][-1] if report["order_attempts"] else {}
    paused = report["monthly_paused"] if benchmark is not None else bool(state and state["phase"] == "paused")
    fills = report["fills"]
    if panel.modeled:
        # Independent explicit evidence class carried by every proxy fill.
        for attempt in report["order_attempts"]:
            attempt.update(execution_basis=L3_OPEN, status_at_open="unknown")
            for fill in attempt["fills"]:
                fill.update(execution_basis=L3_OPEN, status_at_open="unknown")
    count = len(fills) if panel.modeled else 0
    return {
        "proxy_fills": {"l3_count": count, "fill_count": len(fills), "l3_share": count / len(fills) if fills else None},
        "settled": complete and bool(last.get("batch_complete")) and not paused,
        "execution_state": {"paused": paused, "retry_limit": options["max_retries"]},
        "equity_curve": curve, "metrics": {
            "raw_price_return": report["metrics"]["raw_price_return"] if complete else None,
            "max_drawdown": drawdown if complete else None,
            "turnover": fsum(fill["notional"] for fill in report["fills"]) / initial,
            "fees": fsum(fill["fee"] for fill in report["fills"]),
            "slippage": fsum(fill["slippage"] for fill in report["fills"]),
        },
        **{k: report[k] for k in ("order_attempts", "signals", "strategy_state")},
    }


def compare(roots, args, package):
    """Serialize before the final authority checkpoint, while both locks are held."""
    check_package(package)
    config, _ = package_defaults(roots.root, package, {})
    options = {key: config[key] for key in CASH_SETTINGS}
    options.update(trading_cost_policy=None, schedule=package.manifest.to_json()["schedule_policy"],
                   max_retries=_MAX_RETRIES)
    l3_mode = args.l3_price_replay
    real_options = {"allow_real_prices": True} if l3_mode else {}
    with native_etf_discovery(roots, args.name, args.cycle, args.research_grant, **real_options) as view:
        meta = view.metadata
        days = meta["dev_calendar"]
        if (meta["purpose"] != "historical_discovery" or meta["clock"] != observed_signal_clock()
                or len(days) < 2):
            raise ValueError("Expected a historical three-ETF Development cycle")
        bounds = package.manifest.data_requirements[0].history_range
        if bounds != "auto" and (days[0] < bounds.start or days[-1] > bounds.end):
            raise HistoryScopeError("Declared history_range must cover all frozen Development sessions")
        runner = RestrictedRunner(on_decision=lambda _: view.checkpoint())
        decisions = [PackageDecision(package, {"threshold_pct": pct, "max_retries": _MAX_RETRIES},
                                     runner=runner, observed_sparse_bars=True) for pct in THRESHOLDS]
        if l3_mode and meta.get("data_kind") != "real":
            raise ValueError("L3 price replay requires an authorized real ETF price cycle")
        basis = L3_OPEN if l3_mode else "observed_open_proxy"
        research_identity = digest({"snapshot": meta["dev_snapshot_id"], "options": options,
                                    "model": "native-etf-real-l3-price-v1" if l3_mode else "native-etf-price-v1",
                                    "execution": OBSERVED_EXECUTION,
                                    "decisions": [d.identity.to_json() for d in decisions]})
        request = dict(symbols=list(SYMBOLS), fields=_FIELDS, start=days[0], end=days[-1])
        if args.run:
            evidence = view.evidence(**request)
            path = etf_threshold_reports.report_path(roots, meta["cycle_id"], args.run)
            binding = {"cycle_id": meta["cycle_id"], "grant_id": args.research_grant,
                       "research_identity": research_identity, "evidence_id": evidence["evidence_id"]}
            if args.resume or args.export:
                saved = etf_threshold_reports.reopen(path, binding, view.checkpoint)
                output = canonical_json(etf_threshold_reports.export_summary(saved) if args.export else saved)
                view.checkpoint()
                print(output)
                return saved["status"]
            etf_threshold_reports.require_fresh(path)
        runner.check_available()
        projection = view.observations(**request)
        if projection["data_kind"] != ("real" if l3_mode else "synthetic"):
            raise ValueError("ETF projection must match the explicitly requested price model")
        panel = daily_panel(projection, modeled=l3_mode)
        limits = ["no_price_band_or_fill_proof", "raw_price_only_no_dividend_or_adjustment"]
        if l3_mode:
            limits += ["historical_daily_close_availability_assumed_at_1531", "historical_open_status_unknown",
                       "published_at_and_revision_lineage_unknown"]
        report = {
            "scope": "development", "data_kind": projection["data_kind"],
            **{k: meta[k] for k in ("frozen_id", "cycle_id", "dev_snapshot_id", "version_id", "clock", "dev_calendar")},
            "purpose": meta["purpose"], "same_session_system_replay": False,
            "source": sorted({row["source"] for row in projection["observations"]}),
            "system_receipts": {row["version_id"]: row["system"] for row in projection["observations"]},
            "exploration_only": l3_mode or projection["exploration_only"], "formal_validation_eligible": False,
            "shadow_eligible": False, "strict_execution_eligible": False,
            "execution_basis": basis, "opening_eligibility": "unverified",
            "limits": limits,
            "opening_evidence": list(panel.evidence.values()),
            "gaps": [{k: row[k] for k in ("session", "symbol", "field", "reason")} for row in projection["gaps"]],
            "options": options, "strategy_id": package.manifest.strategy_id, "research_identity": research_identity,
            "candidates": [],
        }
        for pct, decision in zip(THRESHOLDS, decisions, strict=True):
            view.checkpoint()
            with decision.replay() as worker:
                result = _ledger(panel, options, decision=worker)
                report["candidates"].append({"variant": f"threshold_{pct:02d}", "threshold_pct": pct, **result})
        view.checkpoint()
        report["benchmark"] = {"variant": "monthly_equal_weight",
                               **_ledger(panel, options, benchmark=package.manifest.benchmark)}
        ledgers = [*report["candidates"], report["benchmark"]]
        report["status"] = "completed" if all(r["settled"] for r in ledgers) else "partial"
        if args.run:
            report["run_name"] = args.run
            etf_threshold_reports.seal(path, report, binding, view.checkpoint)
        output = canonical_json(report)
        view.checkpoint()
        print(output)
        return report["status"]
