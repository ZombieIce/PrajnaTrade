"""Stable ETF Discovery on the native frozen projection and observed whole-lot executor."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from math import fsum, sqrt
from statistics import stdev
from threading import get_ident

from prajna_core.adapters.decision_runtime import PackageDecision
from prajna_core.adapters.observed_replay import OBSERVED_EXECUTION, run_observed
from prajna_core.contracts import TargetAllocationIntent
from prajna_core.contracts.schema import digest, number
from prajna_core.data.etf_income import GROSS_RETURN_BASIS, income_return_basis
from prajna_core.data.etf_threshold_model import L3_OPEN
from prajna_core.data.etf_valuation import portfolio_panel
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff
from prajna_core.registry import RestrictedRunner
from prajna_core.registry.defaults import default_benchmark
from prajna_core.registry.portfolio import PORTFOLIO_DEFAULTS, validate_allocation

_FIELDS = {"etf_close", "etf_open", "suspended"}
_MAX_RETRIES = 3


def _prepare(projection, package, params, score_start):
    manifest = package.manifest
    requirement, = manifest.data_requirements
    symbols = tuple(sorted(requirement.universe))
    if (projection["scope"] != "native_etf_discovery_projection_v1"
            or projection["purpose"] != "historical_discovery" or projection["status"] != "completed"
            or projection["data_kind"] not in ("synthetic", "real")
            or projection["formal_validation_eligible"] is not False or projection["shadow_eligible"] is not False
            or projection["clock"] != observed_signal_clock()
            or observed_signal_clock(manifest.schedule_policy) != projection["clock"]):
        raise ValueError("Expected a frozen Shanghai 15:31 ETF Discovery projection")
    if (requirement.market != "cn_etf" or requirement.frequency != "1d"
            or requirement.price_basis != "unadjusted" or requirement.date_axis != "authority"
            or manifest.execution_policy != "actual-open-lot-v1" or manifest.benchmark != default_benchmark(symbols)
            or set(manifest.history_requirements) - {"bars"}
            or tuple(sorted(projection["selection"]["symbols"])) != symbols
            or set(projection["selection"]["fields"]) != _FIELDS):
        raise ValueError("Expected the declared ETF universe, benchmark and native daily fields")
    validate_allocation(symbols, params)
    days = projection["dev_calendar"]
    start = days.index(score_start) if score_start is not None else 0
    history = [*projection["warmup"], *days[:start]]
    dates = [*history, *days[start:]]
    if len(days[start:]) < 2 or dates != sorted(set(dates)):
        raise ValueError("Expected a sorted calendar with at least two scoring sessions")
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
    if count > len(history):
        raise ValueError("Insufficient fixed warmup for this window; do not move the split")
    panel = portfolio_panel({**projection, "dev_calendar": days[start:]}, prehistory=history, symbols=symbols)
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
                  include_cash=False):
    """Caller must hold the active native_etf_discovery view through report delivery."""
    return _run_portfolio(projection, package, parameters, options=options, score_start=score_start,
                          checkpoint=checkpoint, include_cash=include_cash)


@contextmanager
def portfolio_batch(projection, *, checkpoint):
    """Synthetic, serial prototype inside one verified Discovery view; not a CLI or a durable cache."""
    checkpoint()
    if projection.get("data_kind") != "synthetic":
        raise ValueError("The portfolio batch prototype accepts synthetic input only")
    sealed = deepcopy(projection)
    projection_id = digest(sealed)
    owner = get_ident()
    open_batch = True
    benchmark_ledgers = {}

    def benchmark_ledger(name, use_monthly, members, panel, options):
        checkpoint()
        key = digest({
            "projection": projection_id, "score_start": panel.dates[0], "execution": OBSERVED_EXECUTION,
            "basis": income_return_basis(panel.income_proof),
            "dividend_evidence": panel.income_proof["evidence_id"] if panel.income_proof else None,
            "model": "native-etf-portfolio-v4",
            "retry_limit": _MAX_RETRIES, "members": members, "options": options,
            "name": name, "monthly": use_monthly,
        })
        if key in benchmark_ledgers:
            return deepcopy(benchmark_ledgers[key])
        ledger = _ledger(name, panel, options, _equal(members, use_monthly), checkpoint)
        checkpoint()
        if ledger["settled"]:
            # Only the current pair is worth retaining. Different bases never hit.
            if len(benchmark_ledgers) == 2:
                del benchmark_ledgers[next(iter(benchmark_ledgers))]
            benchmark_ledgers[key] = deepcopy(ledger)
        return ledger

    def run(package, parameters=None, *, options=None, score_start=None, include_cash=False):
        if not open_batch:
            raise RuntimeError("Portfolio batch is closed")
        if get_ident() != owner:
            raise RuntimeError("Portfolio batch requires the owning Discovery caller")
        return _run_portfolio(sealed, package, parameters, options=options, score_start=score_start,
                              checkpoint=checkpoint, include_cash=include_cash,
                              projection_id=projection_id, benchmark_ledger=benchmark_ledger)

    try:
        yield run
    finally:
        open_batch = False
        benchmark_ledgers.clear()
        sealed.clear()


def _run_portfolio(projection, package, parameters, *, options, score_start, checkpoint,
                   include_cash, projection_id=None, benchmark_ledger=None):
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
    package, panel, count = _prepare(projection, package, params, score_start)
    runner = RestrictedRunner()
    decision = PackageDecision(package, params, runner=runner, observed_sparse_bars=True)
    members = [*panel.symbols, *(["CASH"] if include_cash else [])]
    benchmark = "monthly_equal_weight" if len(panel.symbols) > 1 else "buy_and_hold"
    identity = digest({
        "model": "native-etf-portfolio-v4", "execution": OBSERVED_EXECUTION,
        "projection": projection_id if projection_id is not None else digest(projection),
        "start": panel.dates[0], "decision": decision.identity.to_json(),
        "options": options, "benchmark_members": members, "max_retries": _MAX_RETRIES,
    })
    runner.check_available()
    with decision.replay() as worker:
        candidate = _ledger(package.manifest.strategy_id, panel, options, worker, checkpoint, count,
                            marked_bands=params.get("frequency") == "band")
    if benchmark_ledger is None:
        monthly = _ledger(benchmark, panel, options, _equal(members, benchmark == "monthly_equal_weight"), checkpoint)
        hold = _ledger("buy_and_hold", panel, options, _equal(members, False), checkpoint)
    else:
        monthly = benchmark_ledger(benchmark, benchmark == "monthly_equal_weight", members, panel, options)
        hold = benchmark_ledger("buy_and_hold", False, members, panel, options)
    checkpoint()
    return_basis = income_return_basis(panel.income_proof)
    with_income = return_basis == GROSS_RETURN_BASIS
    return {
        "scope": "development", "data_kind": projection["data_kind"], "research_identity": identity,
        "status": "completed" if all(item["settled"] for item in (candidate, monthly, hold)) else "partial",
        "candidate": candidate, "benchmark": monthly, "buy_hold": hold, "benchmark_includes_cash": include_cash,
        "benchmark_members": members, "options": options, "score_start": panel.dates[0],
        "execution_basis": L3_OPEN if panel.modeled else "observed_open_proxy",
        "execution_policy": {
            "clock": projection["clock"], "fill": "next_session_raw_open_proxy",
            "lot_size": 100, "minimum_commission": 0, "stamp_duty_bps": 0,
            "cash_interest_rate": 0, "volatility_sessions_per_year": 252,
            "return_basis": return_basis, "retry_limit": _MAX_RETRIES,
            "share_conversion": "announced_terms_on_registered_units", "cash_dividends": (
                "issuer_record_ex_investor_pay_close" if with_income else "excluded"),
            **({"raw_price_return_basis": "same_fills_less_entitled_distributions" if with_income else "unadjusted_price",
                "dividend_evidence_id": panel.income_proof["evidence_id"]} if panel.income_proof else {}),
        },
        "opening_evidence": list(panel.evidence.values()),
        "limits": [*([] if with_income else ["raw_price_only_no_dividend_or_adjustment"]), "no_price_band_or_fill_proof",
                   "cash_zero_interest", *(["historical_open_status_unknown",
                   "historical_daily_close_availability_assumed_at_1531",
                   "published_at_and_revision_lineage_unknown"] if panel.modeled else [])],
        "formal_validation_eligible": False, "shadow_eligible": False,
        "strict_execution_eligible": False, "exploration_only": True,
    }
