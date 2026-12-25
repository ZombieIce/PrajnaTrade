"""Stable ETF Discovery on the native frozen projection and observed whole-lot executor."""

from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from math import fsum, sqrt
from statistics import stdev

from prajna_core.adapters.decision_runtime import PackageDecision
from prajna_core.adapters.observed_replay import (
    OBSERVED_EXECUTION,
    allocation_state,
    restore_allocation_state,
    run_observed,
)
from prajna_core.contracts import TargetAllocationIntent
from prajna_core.contracts.schema import digest, number
from prajna_core.data.etf_threshold import (
    DELAYED_FORWARD_PHASE_PURPOSE,
    DELAYED_FORWARD_PHASE_SCOPE,
    REAL_FORWARD_PHASE_PURPOSE,
    REAL_FORWARD_PHASE_SCOPE,
    delayed_forward_phase_projection,
    real_forward_phase_projection,
)
from prajna_core.data.etf_threshold_model import L3_OPEN
from prajna_core.data.etf_valuation import portfolio_panel
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff
from prajna_core.registry import RestrictedRunner
from prajna_core.registry.defaults import default_benchmark
from prajna_core.registry.portfolio import PORTFOLIO_DEFAULTS, validate_allocation

_FIELDS = {"etf_close", "etf_open", "suspended"}
_PHASE_FIELDS = {"etf_close", "etf_open", "opening_suspended", "closing_suspended"}
_MAX_RETRIES = 3


def _prepare(projection, package, params, score_start, research_income=None, *, validation=False, shadow_replay=False,
             shadow_forward_drill=False, shadow_forward_phase=False, incremental=False, valuation_archive=None, real_forward_phase=False):
    manifest = package.manifest
    requirement, = manifest.data_requirements
    symbols = tuple(sorted(requirement.universe))
    scope = "native_etf_validation_projection_v1" if validation else "native_etf_discovery_projection_v1"
    purpose = "historical_validation" if validation else "historical_discovery"
    if shadow_replay:
        if validation or projection["data_kind"] != "synthetic" or "dividend_evidence" in projection:
            raise ValueError("Expected the synthetic price-only Shadow replay scope")
        if shadow_forward_drill or shadow_forward_phase:
            raise ValueError("Shadow replay and forward drill scopes are mutually exclusive")
        scope, purpose = "native_etf_shadow_replay_projection_v1", "historical_shadow_replay"
    elif real_forward_phase:
        if (validation or shadow_forward_drill or not shadow_forward_phase
                or not (real_forward_phase_projection(projection) or delayed_forward_phase_projection(projection))):
            raise ValueError("Expected the separate real price-only phase computation shape")
        scope, purpose = ((DELAYED_FORWARD_PHASE_SCOPE, DELAYED_FORWARD_PHASE_PURPOSE)
                          if delayed_forward_phase_projection(projection) else (REAL_FORWARD_PHASE_SCOPE, REAL_FORWARD_PHASE_PURPOSE))
    elif shadow_forward_drill or shadow_forward_phase:
        if (validation or projection["data_kind"] != "synthetic" or projection.get("actual_forward") is not False
                or "dividend_evidence" in projection):
            raise ValueError("Expected the synthetic price-only Shadow forward drill scope")
        scope, purpose = "native_etf_shadow_forward_drill_projection_v1", "synthetic_forward_drill_economic_rehearsal"
        if shadow_forward_phase:
            scope, purpose = "native_etf_shadow_forward_phase_projection_v1", "synthetic_forward_phase_economic_rehearsal"
    if (projection["scope"] != scope
            or projection["purpose"] != purpose or projection["status"] != "completed"
            or projection["data_kind"] not in ("synthetic", "real")
            or projection["formal_validation_eligible"] is not False or projection["shadow_eligible"] is not False
            or projection["clock"] != observed_signal_clock()
            or observed_signal_clock(manifest.schedule_policy) != projection["clock"]):
        raise ValueError("Expected the frozen Shanghai 15:31 ETF projection for this execution scope")
    if (requirement.market != "cn_etf" or requirement.frequency != "1d"
            or requirement.price_basis != "unadjusted" or requirement.date_axis != "authority"
            or manifest.execution_policy != "actual-open-lot-v1" or manifest.benchmark != default_benchmark(symbols)
            or set(manifest.history_requirements) - {"bars"}
            or tuple(sorted(projection["selection"]["symbols"])) != symbols
            or set(projection["selection"]["fields"]) != (_PHASE_FIELDS if shadow_forward_phase else _FIELDS)):
        raise ValueError("Expected the declared ETF universe, benchmark and native daily fields")
    validate_allocation(symbols, params)
    days = projection["dev_calendar"]
    start = days.index(score_start) if score_start is not None else 0
    history = [*projection["warmup"], *days[:start]]
    dates = [*history, *days[start:]]
    if len(days[start:]) < (1 if shadow_replay or shadow_forward_drill or shadow_forward_phase else 2) or dates != sorted(set(dates)):
        raise ValueError("Expected a sorted calendar with one or more Shadow scoring sessions" if shadow_replay or shadow_forward_drill or shadow_forward_phase
                         else "Expected a sorted calendar with at least two scoring sessions")
    bounds = requirement.history_range
    if bounds != "auto" and (dates[0] < bounds.start or dates[-1] > bounds.end):
        raise ValueError("The strategy history range must cover the frozen calendar")
    count = max(manifest.warmup_sessions, manifest.history_requirements.get("bars", 0))
    if params.get("template") in ("erc", "inverse_volatility"):
        count = params["window"]
        # A parameterized rolling window may vary within one *fixed* warmup.
        # The sealed sources and bound parameter digest still identify it.
        package = replace(package, manifest=replace(manifest, warmup_sessions=count,
                                                    history_requirements={"bars": count}))
    if count > len(history) + int(incremental and shadow_forward_phase and len(days) == 2):
        raise ValueError("Insufficient fixed warmup for this window; do not move the split")
    sealed = None
    if incremental:
        if valuation_archive is None or not shadow_forward_phase:
            raise ValueError("Incremental phase requires actual sealed prior market valuation archive")
        required = [*history, *days[start:-1]]
        if any(day not in valuation_archive for day in required):
            raise ValueError("Incomplete sealed rolling valuation archive")
        sealed = {day: valuation_archive[day] for day in required}
    panel = portfolio_panel({**projection, "dev_calendar": days[start:]}, prehistory=history, symbols=symbols, research_income=research_income,
                            phase_status=shadow_forward_phase, sealed_valuation=sealed)
    return package, panel, count


class _BandCash:
    """Exact view of native fills for signals, not a source of buying power."""

    def __init__(self, options):
        self.cash = Fraction(str(options["initial_cash"]))
        self.commission = Fraction(str(options["transaction_cost_bps"])) / 10_000
        self.slippage = Fraction(str(options["slippage_bps"])) / 10_000
        self.booked = None
        self.paid = Fraction(0)

    def sync_income(self, total):
        # Sync to a cumulative checkpoint, not an additive callback: stale/duplicate
        # observations of an already credited payment cannot create spending power.
        self.cash += total - self.paid
        self.paid = total

    def settle(self, attempt):
        day = attempt["date"]
        if self.booked == day:
            return
        # The ETF proxy has neither price bands nor additional fees. The caller
        # synchronizes dividend cash around this opening. Use actual native executions,
        # never the rounded receipts, requested quantities or an inferred fill.
        for fill in attempt["fills"]:
            if fill["date"] != day or fill["side"] not in ("buy", "sell"):
                raise ValueError("Inconsistent native ETF settlement")
            sign = 1 if fill["side"] == "buy" else -1
            raw = Fraction(str(fill["quantity"])) * Fraction(str(fill["raw_open"]))
            self.cash -= sign * raw * (1 + sign * self.slippage) * (1 + sign * self.commission)
        # No overdraft, consistent with the native matcher. Its budget/rounding
        # rules and its recorded settlement are not changed by this view.
        self.cash = max(Fraction(0), self.cash)
        self.booked = day


class _Orders:
    """Apply shared retry policy and supply authoritative notionals for weight bands."""

    def __init__(self, checkpoint, panel, options, *, marked_bands):
        self.checkpoint = checkpoint
        self.panel = panel
        self.band_cash = _BandCash(options) if marked_bands else None
        self.indices = {day: i for i, day in enumerate(panel.dates)} if marked_bands else {}
        self.pending = None
        self.retries = 0
        self.paused = False
        self.windows = []
        self.reason = None

    def settled_income_session(self, attempt, income):
        # Must also observe fills on a day when no strategy decision is possible.
        if self.band_cash is not None:
            self.band_cash.sync_income(income.paid_before_close)
            if attempt:
                self.band_cash.settle(attempt)
            self.band_cash.sync_income(income.paid_through_close)

    def decide(self, decision, context, state, history, view, skipped):
        self.checkpoint()
        attempt = context.previous_order_attempted
        current_attempt = attempt and attempt["date"] == context.signal_date
        income = self.panel.income
        included = income is not None and self.panel.income_proof["complete"]
        if current_attempt and self.band_cash is not None and not included:
            # Native replay offers an attempt to this close even when the
            # batch is partial or valuation/decision input is unavailable.
            self.band_cash.settle(attempt)
        if self.paused:
            return False, TargetAllocationIntent(), state, None
        if current_attempt:
            if not attempt["batch_complete"]:
                if self.retries == _MAX_RETRIES:
                    self.paused = True
                    return False, TargetAllocationIntent(), state, None
                self.retries += 1
                # The matcher can scope a retry to outstanding legs. Do not sell
                # a completed lot just because fees reduced the next day's NAV.
                remaining = set(attempt["expired"])
                remaining.update(row["symbol"] for row in attempt["lot_orders"]
                                 if row.get("remaining_buy_quantity") or row.get("shortfall_lots")
                                 or row.get("reason") not in (None, "lot_rounding_residual"))
                if not remaining:
                    raise ValueError("Incomplete ETF attempt lacks a retryable leg")
                return True, self.pending, state, remaining
            self.retries = 0
        if self.band_cash is not None and context.prior_close_weights is not None:
            # Reuse the native ledger's same cutoff and same marks. Convert the
            # sealed decimal quotes before any division.
            day = context.signal_date
            cutoff = observed_signal_cutoff(day, observed_signal_clock())
            accounted = income.state if included else {}
            marked = {"CASH": str(self.band_cash.cash)}
            for symbol in sorted(s for s, units in context.shares.items() if units > 0):
                price = self.panel.mark(symbol, self.indices[day], cutoff)["price"]
                if price is None:
                    raise ValueError("ETF weight-band mark is unavailable")
                marked[symbol] = str(Fraction(str(context.shares[symbol])) * self.panel.unit_value(day, symbol, price))
            for symbol, due in accounted.get("receivable_by_symbol", {}).items():
                marked[symbol] = str(Fraction(marked.get(symbol, "0")) + Fraction(str(due)))
            context = replace(context, calendar_cursors={
                "observed_inputs": {**view, "marked_notionals": marked},
            })
        prior_state = state
        intent, state = decision(context, state, history=history)
        failed = isinstance(state, dict) and "allocation_error" in state
        if "bars" in history and (intent.weights or failed):
            if failed and state["allocation_error"] == "held_valuation_unavailable":
                window = {"session": context.signal_date, "window": len(history["bars"])}
            else:
                window = self.panel.risk_window(history, context.signal_date)
            self.windows.append(window)
        if failed:
            code = state["allocation_error"]
            if code not in ("held_valuation_unavailable", "insufficient_history", "nonfinite_returns",
                            "infeasible_covariance", "zero_volatility", "erc_failed"):
                code = "invalid_model"
            self.reason = code
            if "bars" in history:
                window["skipped_rebalance"] = code
            return False, TargetAllocationIntent(), prior_state, None
        if intent.fixed_amounts or intent.target_amounts or intent.purpose_orders or intent.clear:
            raise ValueError("ETF strategy must emit only target weights or hold")
        self.pending = intent
        return True, intent, state, None


def _equal(members, monthly):
    weights = dict.fromkeys(members, 1 / len(members))

    def decide(context, state, *, history):
        if context.last_filled_target is None:
            return TargetAllocationIntent(weights=weights, purpose="initial"), state
        attempt = context.previous_order_attempted
        constructed = attempt and attempt["date"] == context.signal_date and attempt["purpose"] == "initial"
        if monthly and context.month_session == 1 and not constructed:
            return TargetAllocationIntent(weights=weights, purpose="monthly"), state
        return TargetAllocationIntent(), state
    return decide


def _metrics(curve, fills, initial):
    nav = [initial, *(row["nav"] for row in curve)]
    returns = []
    drawdown = None
    if None not in nav:
        peak, drawdown = initial, 0.0
        for last, current in zip(nav[:-1], nav[1:], strict=True):
            peak = max(peak, current)
            drawdown = min(drawdown, current / peak - 1)
            if last > 0:
                returns.append(current / last - 1)
    return {
        "raw_price_return": nav[-1] / initial - 1 if drawdown is not None else None,
        "max_drawdown": drawdown,
        "annualized_volatility": stdev(returns) * sqrt(252) if len(returns) == len(curve) else None,
        "turnover": fsum(f["notional"] for f in fills) / initial,
        "fees": fsum(f["fee"] for f in fills), "slippage": fsum(f["slippage"] for f in fills),
    }


def _ledger(variant, panel, options, decide, checkpoint, count=0, *, marked_bands=False):
    panel = panel.for_ledger()
    orders = _Orders(checkpoint, panel, options, marked_bands=marked_bands)
    result = run_observed(
        panel, decision=decide, decision_groups=orders, benchmark=None, history_counts={"bars": count} if count else {},
        schedule={"signal_note_key": "note"}, trading_cost_policy=None, **options,
    )
    attempts, fills = result["order_attempts"], result["fills"]
    if panel.modeled:
        for row in (*attempts, *fills):
            row.update(execution_basis=L3_OPEN, status_at_open="unknown")
    curve = [{k: p[k] for k in ("date", "nav", "cash", "shares", "valuation_gaps", "dividends") if k in p}
             for p in result["equity_curve"]]
    issues = []
    for day in curve:
        day["valuation_flags"] = panel.flags.get(day["date"], {})
        for symbol, reason in day["valuation_flags"].items():
            issue = {"session": day["date"], "symbol": symbol, "reason": reason, "held": bool(day["shares"][symbol])}
            issues.append(issue)
            if reason == "missing_open" and (day["date"], symbol) in panel.jumps:
                issues.append({**issue, "reason": "anomalous_price_jump"})
    metrics = _metrics(curve, fills, options["initial_cash"])
    complete = bool(attempts and attempts[-1]["batch_complete"])
    if orders.reason or (not fills and not complete):
        # A position never built is not evidence for a flat full-period return.
        metrics.update(raw_price_return=None, max_drawdown=None, annualized_volatility=None)
    settled = complete and metrics["raw_price_return"] is not None
    if panel.income_proof:
        valued = metrics["raw_price_return"] is not None
        # The native account owns the return arithmetic. The portfolio's
        # own fill/valuation gates still decide if either figure can be shown.
        for label in ("raw_price_return", "total_return"):
            metrics[label] = result["metrics"][label] if valued else None
    exhausted = not complete and orders.retries == _MAX_RETRIES
    return {
        "risk_windows": orders.windows, **({"reason": orders.reason} if orders.reason else {}),
        "share_changes": panel.changes, "valuation_issues": issues,
        "variant": variant, "equity_curve": curve, "metrics": metrics, "settled": settled,
        "execution_state": {"paused": exhausted, "retry_limit": _MAX_RETRIES},
        **{k: result[k] for k in ("signals", "order_attempts", "fills", "strategy_state")},
    }


def run_portfolio(projection, package, parameters=None, *, options=None, score_start=None, checkpoint,
                  include_cash=False, research_income=None, decision_scope=None):
    """Caller must hold the active native_etf_discovery view through report delivery."""
    return _run_portfolio(projection, package, parameters, options=options, score_start=score_start,
                          checkpoint=checkpoint, include_cash=include_cash, research_income=research_income,
                          decision_scope=decision_scope)


def _run_portfolio(projection, package, parameters=None, *, options=None, score_start=None, checkpoint,
                   include_cash=False, research_income=None, validation=False, decision_scope=None):
    if decision_scope and (validation or research_income is not None or "dividend_evidence" in projection):
        raise ValueError("Scoped decisions require price-only Discovery")
    checkpoint()
    if (type(include_cash) is not bool or options is not None
            and (not isinstance(options, dict) or options.keys() - PORTFOLIO_DEFAULTS.keys())):
        raise ValueError("Invalid benchmark CASH flag or unsupported ETF cost option")
    options = {**PORTFOLIO_DEFAULTS, **(options or {})}
    if number(options["initial_cash"], "initial_cash") <= 0 or any(
        not 0 <= number(options[k], k) < 10_000 for k in ("transaction_cost_bps", "slippage_bps")
    ):
        raise ValueError("Invalid ETF cash settings")
    params = package.normalized_parameters(parameters)
    package, panel, count = _prepare(projection, package, params, score_start, research_income, validation=validation)
    runner = RestrictedRunner()
    decision = PackageDecision(package, params, runner=runner, observed_sparse_bars=True)
    members = [*panel.symbols, *(["CASH"] if include_cash else [])]
    benchmark = "monthly_equal_weight" if len(panel.symbols) > 1 else "buy_and_hold"
    identity = digest({
        "model": "native-etf-portfolio-v4", "execution": OBSERVED_EXECUTION,
        "projection": digest(projection), "start": panel.dates[0], "decision": decision.identity.to_json(),
        "options": options, "benchmark_members": members, "max_retries": _MAX_RETRIES,
    })
    runner.check_available()

    def account(variant, decide, history_count=0, *, marked_bands=False):
        with (decision_scope() if decision_scope else nullcontext(checkpoint)) as current:
            def checked_decision(*args, **kwargs):
                result = decide(*args, **kwargs)
                current()
                return result

            return _ledger(variant, panel, options, checked_decision if decision_scope else decide,
                           current, history_count, marked_bands=marked_bands)

    # Only enter after the restricted worker has loaded the approved package.
    with decision.replay() as worker:
        candidate = account(package.manifest.strategy_id, worker, count, marked_bands=params.get("frequency") == "band")
    monthly = account(benchmark, _equal(members, benchmark == "monthly_equal_weight"))
    hold = account("buy_and_hold", _equal(members, False))
    checkpoint()
    if research_income is not None:
        for account in (candidate, monthly, hold):
            account.update(scope=research_income["scope"], data_kind=projection["data_kind"])
    with_income = panel.income_proof and panel.income_proof["complete"]
    return {
        "scope": "validation" if validation else "development", "data_kind": projection["data_kind"], "research_identity": identity,
        "status": "completed" if all(item["settled"] for item in (candidate, monthly, hold)) else "partial",
        "candidate": candidate, "benchmark": monthly, "buy_hold": hold, "benchmark_includes_cash": include_cash,
        "benchmark_members": members, "options": options, "score_start": panel.dates[0],
        "execution_basis": L3_OPEN if panel.modeled else "observed_open_proxy",
        "execution_policy": {
            "clock": projection["clock"], "fill": "next_session_raw_open_proxy",
            "lot_size": 100, "minimum_commission": 0, "stamp_duty_bps": 0,
            "cash_interest_rate": 0, "volatility_sessions_per_year": 252,
            "return_basis": "gross_cash_distribution_total_return" if with_income else "unadjusted_price_only", "retry_limit": _MAX_RETRIES,
            "share_conversion": "announced_terms_on_registered_units", "cash_dividends": (
                "issuer_record_ex_investor_pay_close" if with_income else "excluded"),
            **({"raw_price_return_basis": "same_fills_less_entitled_distributions" if with_income else "unadjusted_price",
                "dividend_evidence_id": panel.income_proof["evidence_id"],
                **({"dividend_evidence_tier": research_income["tier"], "dividend_scope": research_income["scope"],
                   "dividend_data_kind": research_income["data_kind"]} if research_income is not None else {})} if panel.income_proof else {}),
        },
        "opening_evidence": list(panel.evidence.values()),
        "limits": [*([] if with_income else ["raw_price_only_no_dividend_or_adjustment"]), "no_price_band_or_fill_proof",
                   "cash_zero_interest", *(["historical_open_status_unknown",
                   "historical_daily_close_availability_assumed_at_1531",
                   "published_at_and_revision_lineage_unknown"] if panel.modeled else [])],
        "formal_validation_eligible": False, "shadow_eligible": False,
        "strict_execution_eligible": False, "exploration_only": True,
    }


def run_validation_portfolio(projection, package, parameters, *, options, score_start, checkpoint, include_cash):
    """Price-only accounting on a separately authorized Validation projection, never a Discovery view."""
    return _run_portfolio(projection, package, parameters, options=options, score_start=score_start,
                          checkpoint=checkpoint, include_cash=include_cash, validation=True)



def run_shadow_replay_sessions(projection, package, parameters, *, options, checkpoint, account_roles):
    """Native price-only synthetic Shadow prefix; caller owns independent data authority.

    Reuse the same native matcher, decision grouping, retries and share conversion.
    Open-ended sessions keep last-close intent pending rather than assume a next
    observed date. The ordinary research/Validation batch API is untouched.
    """
    return _run_shadow_sessions(projection, package, parameters, options=options, checkpoint=checkpoint,
                                account_roles=account_roles, forward_drill=False)


def run_shadow_forward_drill_sessions(projection, package, parameters, *, options, checkpoint, account_roles):
    """Explicit independent synthetic forward drill scope; not an actual market or authority reader."""
    return _run_shadow_sessions(projection, package, parameters, options=options, checkpoint=checkpoint,
                                account_roles=account_roles, forward_drill=True)


def run_shadow_forward_phase_sessions(projection, package, parameters, *, options, checkpoint, account_roles):
    """Explicit synthetic phase rehearsal only; never an account or market authority."""
    return _run_shadow_sessions(projection, package, parameters, options=options, checkpoint=checkpoint,
                                account_roles=account_roles, forward_drill=True, forward_phase=True)


def run_shadow_forward_opening(projection, package, parameters, *, options, checkpoint, account_roles, expected_prefix, resume_state=None, valuation_archive=None):
    """Only an independent synthetic opening with a checked complete prefix and no closing facts."""
    day = projection["dev_calendar"][-1]
    if any(row["session"] == day and row["field"] not in {"etf_open", "opening_suspended"}
           for row in projection["observations"]):
        raise ValueError("Opening-only rehearsal cannot consume same-day closing fields")
    if (len(expected_prefix) + 1 != len(projection["dev_calendar"]) and resume_state is None
            or resume_state is not None and len(projection["dev_calendar"]) != 2):
        raise ValueError("Opening-only rehearsal requires exact prior complete prefix")
    return _run_shadow_sessions(projection, package, parameters, options=options, checkpoint=checkpoint,
                                account_roles=account_roles, forward_drill=True, forward_phase=True,
                                opening_prefix=expected_prefix, resume_state=resume_state, valuation_archive=valuation_archive)


def run_shadow_forward_closing(projection, package, parameters, *, options, checkpoint, account_roles, expected_prefix, opening,
                               resume_state=None, valuation_archive=None):
    """Offline synthetic close on the exact original immutable opening and prefix."""
    if ((len(expected_prefix) + 1 != len(projection["dev_calendar"]) and resume_state is None)
            or (resume_state is not None and len(projection["dev_calendar"]) != 2)
            or opening["date"] != projection["dev_calendar"][-1]):
        raise ValueError("Closing-only rehearsal requires exact prior complete prefix and opening")
    return _run_shadow_sessions(projection, package, parameters, options=options, checkpoint=checkpoint,
                                account_roles=account_roles, forward_drill=True, forward_phase=True,
                                opening_prefix=expected_prefix, closing_opening=opening, resume_state=resume_state, valuation_archive=valuation_archive)


def run_real_forward_phase_economics(projection, package, parameters, *, options, checkpoint, account_roles,
                                     expected_prefix, opening=None, resume_state=None, valuation_archive=None):
    """Pure native three-book phase calculation; the account owner authorizes and commits separately."""
    if not real_forward_phase_projection(projection):
        raise ValueError("Expected the distinct real phase computation scope")
    day = projection["dev_calendar"][-1]
    if ((resume_state is None and (expected_prefix or len(projection["dev_calendar"]) != 1))
            or (resume_state is not None and (not expected_prefix or len(projection["dev_calendar"]) != 2))):
        raise ValueError("Real phase requires genesis or the sealed adjacent complete continuation")
    if opening is None:
        if any(row["session"] == day and row["field"] not in {"etf_open", "opening_suspended"}
               for row in projection["observations"]):
            raise ValueError("Real opening cannot consume same-day closing fields")
    elif opening["date"] != day:
        raise ValueError("Closing requires the immutable same-day opening")
    return _run_shadow_sessions(projection, package, parameters, options=options, checkpoint=checkpoint,
                                account_roles=account_roles, forward_drill=True, forward_phase=True,
                                opening_prefix=expected_prefix, closing_opening=opening, resume_state=resume_state,
                                valuation_archive=valuation_archive, real_forward_phase=True)


def run_delayed_forward_phase_economics(projection, package, parameters, *, options, checkpoint, account_roles,
                                        expected_prefix, opening=None, resume_state=None, valuation_archive=None,
                                        lock_next=False):
    """B-only delayed economics, using the original isolated three-book engine."""
    if not delayed_forward_phase_projection(projection):
        raise ValueError("Expected the delayed daily price-only phase computation shape")
    day = projection["dev_calendar"][-1]
    if ((resume_state is None and (expected_prefix or len(projection["dev_calendar"]) != 1))
            or (resume_state is not None and (not expected_prefix or len(projection["dev_calendar"]) != 2))):
        raise ValueError("Delayed phase requires genesis or sealed adjacent complete continuation")
    if opening is None:
        if any(row["session"] == day and row["field"] not in {"etf_open", "opening_suspended"}
               for row in projection["observations"]):
            raise ValueError("Delayed opening cannot consume execution-day close")
    elif opening["date"] != day:
        raise ValueError("Delayed closing requires the immutable same-day opening")
    return _run_shadow_sessions(projection, package, parameters, options=options, checkpoint=checkpoint,
                                account_roles=account_roles, forward_drill=True, forward_phase=True,
                                opening_prefix=expected_prefix, closing_opening=opening, resume_state=resume_state,
                                valuation_archive=valuation_archive, real_forward_phase=True, lock_delayed_next=lock_next)


def _retry_state(orders):
    return {"retries": orders.retries, "paused": orders.paused,
            "intent": orders.pending.to_legacy() if orders.pending else None,
            "windows": orders.windows, "reason": orders.reason,
            "band_cash": ({"cash": str(orders.band_cash.cash), "booked": orders.band_cash.booked,
                           "paid": str(orders.band_cash.paid)} if orders.band_cash else None)}


def _continuation_group(orders):
    return {**_retry_state(orders), "intent": allocation_state(orders.pending)}


def _restore_continuation_group(orders, state):
    saved = deepcopy(state)
    orders.pending = restore_allocation_state(saved["intent"])
    orders.retries, orders.paused = saved["retries"], saved["paused"]
    orders.windows, orders.reason = saved["windows"], saved["reason"]
    band = saved["band_cash"]
    if (orders.band_cash is None) != (band is None):
        raise ValueError("Native group continuation differs from admitted band mode")
    if band is not None:
        orders.band_cash.cash = Fraction(band["cash"])
        orders.band_cash.booked = band["booked"]
        orders.band_cash.paid = Fraction(band["paid"])


def _run_shadow_sessions(projection, package, parameters, *, options, checkpoint, account_roles, forward_drill,
                         forward_phase=False, opening_prefix=None, closing_opening=None, resume_state=None, valuation_archive=None,
                         real_forward_phase=False, lock_delayed_next=None):
    from prajna_core.adapters.observed_replay import ObservedReplay

    checkpoint()
    if (not isinstance(options, dict) or options.keys() != PORTFOLIO_DEFAULTS.keys()
            or number(options["initial_cash"], "initial_cash") <= 0 or any(
                not 0 <= number(options[k], k) < 10_000 for k in ("transaction_cost_bps", "slippage_bps")
            )):
        raise ValueError("Expected exact frozen ETF cost options")
    params = package.normalized_parameters(parameters)
    package, panel, count = _prepare(projection, package, params, None, shadow_replay=not forward_drill,
                                     shadow_forward_drill=forward_drill and not real_forward_phase, shadow_forward_phase=forward_phase,
                                     real_forward_phase=real_forward_phase,
                                     incremental=resume_state is not None, valuation_archive=valuation_archive)
    candidate = account_roles["candidate"]
    members = account_roles["benchmark"]["members"]
    include_cash = "CASH" in members
    if (members != [*panel.symbols, *(["CASH"] if include_cash else [])]
            or candidate["members"] != list(panel.symbols)
            or account_roles["buy_hold"] != {"variant": "buy_and_hold", "members": members}
            or account_roles["benchmark"]["variant"] != "monthly_equal_weight"
            or candidate["variant"] != package.manifest.strategy_id
            or set(account_roles) != {"candidate", "benchmark", "buy_hold"}):
        raise ValueError("Shadow execution differs from admitted account roles")
    delayed_no_decision = delayed_forward_phase_projection(projection) and (
        closing_opening is None or lock_delayed_next is False)
    if delayed_no_decision:
        # Old-order settlement is pure account economics. Even preflight or
        # importing the strategy worker could make a lawful late settlement
        # depend on a process unrelated to the already sealed order.
        if package.identity(params).to_json() != candidate["strategy_identity"]:
            raise ValueError("Shadow execution differs from admitted strategy identity")

        def forbidden_decision(*args, **kwargs):
            raise ValueError("Delayed settlement cannot invoke the strategy")

        replay_context = nullcontext(forbidden_decision)
    else:
        runner = RestrictedRunner()
        decision = PackageDecision(package, params, runner=runner, observed_sparse_bars=True)
        if decision.identity.to_json() != candidate["strategy_identity"]:
            raise ValueError("Shadow execution differs from admitted strategy identity")
        runner.check_available()
        replay_context = decision.replay()

    def engine(decide, *, count=0, marked_bands=False):
        owned = panel.for_ledger(capture_opening_references=opening_prefix is not None)
        return ObservedReplay(
            owned, decision=decide, decision_groups=_Orders(checkpoint, owned, options, marked_bands=marked_bands),
            benchmark=None, history_counts={"bars": count} if count else {},
            schedule={"signal_note_key": "note"}, trading_cost_policy=None, open_ended=True, **options,
        )

    with replay_context as worker:
        accounts = {
            "candidate": engine(worker, count=count, marked_bands=params.get("frequency") == "band"),
            "benchmark": engine(_equal(members, len(panel.symbols) > 1)),
            "buy_hold": engine(_equal(members, False)),
        }
        days = []
        start = 0
        if resume_state is not None:
            if closing_opening is not None:
                if closing_opening["date"] != panel.dates[-1]:
                    raise ValueError("Incremental closing differs from actual next day")
            if set(resume_state) != set(accounts) or not opening_prefix:
                raise ValueError("Three native complete continuation states required")
            previous = panel.dates[0]
            for role, book in accounts.items():
                saved = resume_state[role]
                book.restore_continuation(saved, [day["accounts"][role] for day in opening_prefix])
                book.panel.restore_continuation(previous, saved["panel"])
                _restore_continuation_group(book.groups, saved["group"])
            start = 1
        for index, day in enumerate(panel.dates[start:], start=start):
            checkpoint()
            if opening_prefix is not None and (resume_state is not None or index == len(opening_prefix)):
                result, continuation = {}, {}
                for role, book in accounts.items():
                    if closing_opening is None:
                        row = book.opening_snapshot()
                        row["retry_state"] = _retry_state(book.groups)
                        row["valuation_opening_state"] = book.panel.opening_recovery_state(day)
                    else:
                        persisted = closing_opening["accounts"][role]
                        if _retry_state(book.groups) != persisted["retry_state"]:
                            raise ValueError("Rebuilt prior retry state differs from immutable opening")
                        book.panel.restore_opening_state(day, persisted["valuation_opening_state"], persisted["share_changes"])
                        # Never call the D opening on the rebuilt account.
                        row = (book.closing_snapshot(persisted, allow_decision=lock_delayed_next is not False)
                               if delayed_forward_phase_projection(projection) else book.closing_snapshot(persisted))
                        continuation[role] = {**book.continuation_state(day), "group": _continuation_group(book.groups),
                                              "panel": book.panel.continuation_state(day)}
                    result[role] = row
                checkpoint()
                return {"date": day, "accounts": result, **({"resume_state": continuation,
                        "valuation_archive": (panel.market_valuation_archive() if resume_state is None
                            else {day: panel.market_valuation_archive()[day]} if real_forward_phase else None)}
                        if closing_opening is not None else {})}
            row = {"date": day, "accounts": {role: book.step() for role, book in accounts.items()}}
            if opening_prefix is not None and row != opening_prefix[index]:
                raise ValueError("Native complete prefix differs from the immutable synthetic account")
            days.append(row)
        checkpoint()
    return days
