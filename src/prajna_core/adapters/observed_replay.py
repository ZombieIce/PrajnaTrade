"""Exploratory observed-axis decision timing over the frozen native lot matcher."""

from collections import Counter
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date
from math import floor, fsum

from prajna_core.contracts import (
    DecisionContext,
    MonthlyEqualWeightBenchmark,
    TargetAllocationIntent,
)
from prajna_core.market.decision_state import initial_transition_state, reduce_decision_state
from prajna_core.market.pit import (
    OBSERVED_INITIAL_AVAILABILITY,
    available_by,
    observed_signal_clock,
    observed_signal_cutoff,
    session_cutoff,
)

from . import legacy_v1
from .lot_buying import buy_costs, buy_envelopes

OBSERVED_EXECUTION = "observed-open-lot-v2"
OBSERVED_VALUATION = "observed-adjusted-endpoints-v1"
_LOT_SIZE = 100
_CLOSE_FIELDS = ("symbol", "open", "high", "low", "close", "volume")
_EPSILON = 1e-9
_MAX_MARK_AGE = 5


def _signal_bar(row):
    return {key: row[key] for key in _CLOSE_FIELDS}


@dataclass(frozen=True)
class ObservedPanel:
    """An authorized slice only; knowledge times remain distinct from dates."""

    dates: Sequence[str]
    symbols: Sequence[str]
    bars: Mapping[tuple[str, str], dict]
    adjustments: Mapping[tuple[str, str], float]
    adjusted_opens: Mapping[tuple[str, str], float] = field(default_factory=dict)

    def before_open(self, index, shares):
        """Return changed quantities for this account's registered holdings, never orders."""
        return {}

    def openings(self, day):
        cutoff = session_cutoff(day, opening=True)
        prices, blocked = {}, {}
        for symbol in self.symbols:
            row = self.bars.get((day, symbol))
            if row is None:
                blocked[symbol] = "missing_observed_bar"
            elif row["availability_basis"] != OBSERVED_INITIAL_AVAILABILITY and not available_by(
                row["available_at"], cutoff,
            ):
                blocked[symbol] = "opening_observation_not_yet_available"
            # The daily volume is only available at the close, not at this proxy open.
            elif not legacy_v1.valid_price(row["open"]):
                blocked[symbol] = "invalid_observed_open"
            else:
                prices[symbol] = row["open"]
        return prices, blocked

    def mark(self, symbol, index, cutoff):
        for pos in range(index, -1, -1):
            source = self.dates[pos]
            row = self.bars.get((source, symbol))
            if row is not None and available_by(row["available_at"], cutoff):
                age = index - pos
                return {
                    "source_date": source, "age_observed_days": age,
                    "price": row["close"] if age <= _MAX_MARK_AGE else None,
                    "adjusted_close": self.adjustments.get((source, symbol)) if age <= _MAX_MARK_AGE else None,
                }
        return {"source_date": None, "age_observed_days": None, "price": None, "adjusted_close": None}

    def decision_inputs(self, index, cutoff, count):
        day = self.dates[index]
        current = {}
        for symbol in self.symbols:
            row = self.bars.get((day, symbol))
            if row is not None and available_by(row["available_at"], cutoff):
                current[symbol] = _signal_bar(row)
        windows, left = {}, dict.fromkeys(self.symbols, count)
        if count:
            grouped = []
            for prior in reversed(self.dates[:index]):
                rows = []
                for symbol in self.symbols:
                    row = self.bars.get((prior, symbol))
                    if left[symbol] and row is not None and available_by(row["available_at"], cutoff):
                        rows.append(_signal_bar(row))
                        left[symbol] -= 1
                if rows:
                    grouped.append({"session": prior, "rows": rows})
                if not any(left.values()):
                    break
            windows["bars"] = list(reversed(grouped))
        excepted = {symbol: n for symbol, n in left.items() if n}
        return windows, {
            "date_axis": "observed_union", "same_session_bars": current,
            "missing_same_session": sorted(set(self.symbols) - current.keys()),
            "missing_history_bars": excepted,
        }


@dataclass
class _Account:
    cash: float
    shares: dict[str, float]
    lots: legacy_v1.StockLots
    cost: float
    slippage: float
    policy: Mapping | None
    legacy: bool = False
    transition: dict = field(default_factory=initial_transition_state)

    claims: dict = field(default_factory=dict)

    def equity(self, marks):
        if any(marks[symbol] is None for symbol, amount in self.shares.items() if amount > _EPSILON):
            return None
        return self.cash + fsum(self.claims.values()) + fsum(
            amount * marks[symbol] for symbol, amount in self.shares.items() if amount > _EPSILON
        )

    def _match_native(self, day, signal, orders, prices, panel):
        if not orders:
            return [], [], True
        receipt, fills, cash, shares, _ = legacy_v1.match_open_lot_day(
            day, signal, {}, prices, panel.bars, self.cash, self.shares, self.cost, self.slippage,
            symbol_order=tuple(panel.symbols), lot_sizes=dict.fromkeys(panel.symbols, _LOT_SIZE),
            cost_policy=self.policy, stock_lots=self.lots, purpose_orders=orders,
        )
        if cash < 0:
            raise ValueError("Observed native account would borrow cash")
        self.cash, self.shares = cash, shares
        # An amount remainder smaller than a tradable lot is not an
        # outstanding executable quantity. Other native failures still block.
        rows = receipt["lot_orders"]
        complete = receipt["batch_complete"] or (not self.legacy and all(
            row["reason"] in (None, "lot_rounding_residual") and not row["shortfall_lots"] for row in rows
        ))
        return rows, fills, complete

    def match(self, panel, index, signal, intent, dependency_gaps, decision_targets):
        day = panel.dates[index]
        prices, blocked = panel.openings(day)
        opening_equity = self.equity({
            symbol: prices[symbol] if symbol in prices else (
                panel.mark(symbol, index, session_cutoff(day, opening=True))["price"]
                if index else None
            )
            for symbol in panel.symbols
        })
        weights, fixed = intent.weights or {}, intent.fixed_amounts or {}
        sparse = intent.purpose_orders or intent.target_amounts
        required = set(sparse) if sparse else {
            s for s in panel.symbols if weights.get(s, 0) or self.shares[s] > _EPSILON or s in fixed
        }
        if decision_targets is not None:
            required &= decision_targets
        sells, swing_sells, desired_buys, amount_budgets, explicit = {}, {}, {}, {}, {}
        for symbol in sorted(required):
            if symbol in dependency_gaps:
                blocked[symbol] = "declared_history_input_missing"
            if symbol in blocked:
                continue
            price = prices[symbol]
            held = self.shares[symbol]
            if intent.purpose_orders:
                explicit[symbol] = dict(intent.purpose_orders[symbol])
                continue
            if symbol in fixed:
                amount_budgets[symbol] = fixed[symbol]
                continue
            if intent.target_amounts:
                target = _LOT_SIZE * floor(intent.target_amounts[symbol] / price / _LOT_SIZE + _EPSILON)
                delta = target - held
            elif not weights.get(symbol, 0):
                delta = -held
            elif opening_equity is None:
                blocked[symbol] = "opening_equity_unavailable"
                continue
            else:
                # Registered cash claims still belong to the ETF sleeve through payment-day open.
                # They are not tradeable units and must not become a buy budget.
                amount = opening_equity * weights[symbol]
                if symbol in self.claims:
                    amount = max(0.0, amount - self.claims[symbol])
                target = amount / price
                if not self.legacy and held % _LOT_SIZE:
                    # A conversion can leave odd units. Round the difference, not the
                    # positive target: only an actual exit may clear a residual lot.
                    lots = floor(abs(target - held) / _LOT_SIZE + _EPSILON)
                    delta = lots * _LOT_SIZE * (1 if target > held else -1)
                else:
                    delta = _LOT_SIZE * floor(target / _LOT_SIZE + _EPSILON) - held
            if delta < -_EPSILON:
                core = -delta if self.legacy else min(-delta, self.lots.quantity(symbol, "core"))
                if core:
                    sells[symbol] = {"purpose": "core", "side": "sell", "amount": core * price}
                if -delta > core:
                    swing_sells[symbol] = {"purpose": "swing", "side": "sell", "amount": (-delta - core) * price}
            elif delta > _EPSILON:
                desired_buys[symbol] = delta

        if intent.purpose_orders:
            lot_orders, fills, complete = self._match_native(day, signal, explicit, prices, panel)
        else:
            sold_orders, sold, sold_complete = self._match_native(day, signal, sells, prices, panel)
            if swing_sells:
                rows, fills, ok = self._match_native(day, signal, swing_sells, prices, panel)
                sold_orders.extend(rows)
                sold.extend(fills)
                sold_complete = sold_complete and ok
            if amount_budgets and not self.legacy:
                # The native matcher must see original buy budgets to distinguish
                # unfunded lots from rounding. Let it scale the entire batch once.
                envelopes = buy_costs(
                    day, desired_buys, prices, panel.bars, self.cost, self.slippage, self.policy,
                )
                envelopes.update(amount_budgets)
            else:
                envelopes = buy_envelopes(
                    day, desired_buys, prices, panel.bars, self.cash, self.cost, self.slippage, self.policy,
                    amount_budgets=amount_budgets,
                )
            buys = {symbol: {"purpose": "core", "side": "buy", "amount": amount}
                    for symbol, amount in envelopes.items() if amount > _EPSILON}
            bought_orders, bought, bought_complete = self._match_native(day, signal, buys, prices, panel)
            fills = sold + bought
            by_symbol = {row["symbol"]: row for row in bought_orders}
            # The native matcher evaluates the funded amount envelopes. Also
            # check against the desired lots before scaling, or a funded subset
            # could incorrectly advance the original target's anchor.
            for symbol, quantity in desired_buys.items():
                row = by_symbol.setdefault(symbol, {"symbol": symbol, "side": "buy", "actual_filled_quantity": 0})
                remaining = max(0.0, quantity - row["actual_filled_quantity"])
                row.update(desired_buy_quantity=quantity, remaining_buy_quantity=remaining)
                if remaining > _EPSILON:
                    row["reason"] = row.get("reason")
                    if row["reason"] in (None, "lot_rounding_residual"):
                        row["reason"] = "cash_constrained"
                    row["status"] = "partially_filled" if row["actual_filled_quantity"] else "unfilled"
                    bought_complete = False
            if any(symbol not in buys for symbol in amount_budgets):
                bought_complete = False
            lot_orders = sold_orders + list(by_symbol.values())
            complete = sold_complete and bought_complete
        for fill in fills:
            fill["opening_eligibility"] = "unverified"
            fill["execution_basis"] = "observed_open_proxy"
        expired = {symbol: blocked[symbol] for symbol in sorted(required & blocked.keys())}
        complete = complete and not expired
        attempt = {"date": day, "signal_date": signal["date"], "purpose": intent.purpose,
                   "lot_orders": lot_orders, "expired": expired, "opening_eligibility": "unverified",
                   "batch_complete": complete, "zero_trade_satisfied": complete and not fills}
        if not self.legacy:
            attempt.update(
                opening_prices={s: prices[s] for s in sorted(required) if s in prices},
                fills=fills, shares=self.shares.copy(), cash=self.cash,
            )
        self.transition = reduce_decision_state(self.transition, {
            "kind": "settled", "attempt": attempt, "signal_date": signal["date"],
            "target_weights": dict(weights), "purpose": intent.purpose,
            "batch_ok": complete and not intent.purpose_orders,
        })["state"]
        return attempt, fills


@dataclass
class _RetrospectiveAccount:
    """Carry adjusted units alongside, not inside, the native cash ledger."""

    units: dict[str, float] = field(default_factory=dict)
    cash_bridge: float = 0.0
    trade_gaps: set[str] = field(default_factory=set)

    def apply(self, starting, fills, adjusted_opens):
        for fill in fills:
            symbol, quantity = fill["symbol"], fill["quantity"]
            adjusted_open = adjusted_opens.get((fill["date"], symbol))
            raw_value = quantity * fill["raw_open"]
            units = self.units.get(symbol, 0.0)
            if adjusted_open is None:
                self.trade_gaps.add(symbol)
            if fill["side"] == "buy":
                if adjusted_open is not None:
                    # Use the opening quote, not the slippage-adjusted execution
                    # price: native cash already bears fees and slippage.
                    self.units[symbol] = units + raw_value / adjusted_open
                starting[symbol] += quantity
            else:
                remaining = max(0.0, starting[symbol] - quantity)
                retained_units = units * remaining / starting[symbol]
                if adjusted_open is not None:
                    self.cash_bridge += (units - retained_units) * adjusted_open - raw_value
                self.units[symbol] = retained_units
                starting[symbol] = remaining

    def close(self, account, day, marks, fills):
        held = [symbol for symbol, quantity in account.shares.items() if quantity > _EPSILON]
        gaps = self.trade_gaps | {symbol for symbol in held if marks[symbol]["adjusted_close"] is None}
        gaps.update(
            fill["symbol"] for fill in fills
            if fill["side"] == "buy" and marks[fill["symbol"]]["source_date"] != day
        )
        if gaps:
            return None, gaps
        return fsum((
            account.cash,
            self.cash_bridge,
            *(self.units[symbol] * marks[symbol]["adjusted_close"] for symbol in held),
        )), gaps


def _close_marks(panel, index, cutoff):
    return {symbol: panel.mark(symbol, index, cutoff) for symbol in panel.symbols}


def allocation_state(intent):
    """Lossless price-only ETF weights/hold serialization, preserving no cycle."""
    if intent is None:
        return None
    if intent.fixed_amounts or intent.target_amounts or intent.purpose_orders or intent.clear:
        raise ValueError("Native ETF continuation requires only target weights or hold")
    return {"weights": dict(intent.weights) if intent.weights is not None else None,
            "purpose": intent.purpose, "cycle": intent.cycle}


def restore_allocation_state(value):
    if value is None:
        return None
    if set(value) != {"weights", "purpose", "cycle"}:
        raise ValueError("Invalid immutable native ETF allocation intent")
    return TargetAllocationIntent(**value)


class IncompleteClosingValuation(ValueError):
    """No complete native day can be published from these closing marks."""


class ObservedReplay:
    """One serial, isolated account on a caller-authorized observed panel.

    Both the batch driver and an incremental consumer use step(). Discard a
    failed instance and replay its authorized input, never retry a half-day.
    """

    def __init__(
        self, panel: ObservedPanel, *, decision, benchmark, history_counts, schedule, initial_cash,
        transaction_cost_bps, slippage_bps, trading_cost_policy, decision_groups=None, legacy=False,
        score_start: str | None = None, open_ended: bool = False, prior_authorized: bool = True,
        monthly_max_retries: int | None = None,
    ):
        if not panel.dates or list(panel.dates) != sorted(set(panel.dates)):
            raise ValueError("Observed sessions must be nonempty and strictly increasing")
        if (decision is None) == (benchmark is None):
            raise ValueError("Choose one candidate or benchmark per observed account")
        self.panel = panel
        self.open_ended = open_ended
        if monthly_max_retries is not None and (
            type(monthly_max_retries) is not int or monthly_max_retries < 0
            or not isinstance(benchmark, MonthlyEqualWeightBenchmark)
        ):
            raise ValueError("Monthly retries require a monthly benchmark and a nonnegative cap")
        self.monthly_max_retries = monthly_max_retries
        self.monthly_failures = 0
        self.initial_cash = initial_cash
        self.account = _Account(
            initial_cash, dict.fromkeys(panel.symbols, 0.0), legacy_v1.StockLots(panel.symbols),
            transaction_cost_bps / 10_000, slippage_bps / 10_000, trading_cost_policy, legacy,
        )
        self.decision, self.groups, self.benchmark = decision, decision_groups, benchmark
        self.clock = observed_signal_clock(schedule)
        self.signal_note_key = None if legacy else (schedule or {}).get("signal_note_key")
        self.settle_last_open = not legacy and (schedule or {}).get("settle_last_open") is True
        self.count = history_counts.get("bars", 0)
        self.other_inputs = sorted(history_counts.keys() - {"bars"})
        self.series, self.signals, self.fills, self.attempts, self.skipped = [], [], [], [], []
        self.months: Counter[str] = Counter()
        self.retrospective = _RetrospectiveAccount()
        self.evaluated = self.index = 0
        self.pending = self.state = self.construction_month = None
        self.failed = False
        start = panel.dates.index(score_start) if score_start is not None else 0
        self.sessions = panel.dates[start:]
        if start:
            # A supplied prefix is authorized history, never a portfolio to
            # inherit. Only its final close can submit for the first opening.
            self.index = start - 1
            self.months.update(day[:7] for day in panel.dates[:self.index])
            day = panel.dates[self.index]
            _, inputs = panel.decision_inputs(self.index, observed_signal_cutoff(day, self.clock), 0)
            if prior_authorized and inputs["same_session_bars"]:
                self._close(day)
            else:
                self.months[day[:7]] += 1
                reason = "no_timely_prior_close" if prior_authorized else "prior_close_not_authorized"
                self.skipped.append({"date": day, "reason": reason})
            self.index = start

    def _settle_opening(self):
        if self.failed:
            raise ValueError("Discard the interrupted account and replay from its authorized start")
        if self.index == len(self.panel.dates):
            raise StopIteration
        self.failed = True
        day = self.panel.dates[self.index]
        attempt, fills = None, []
        changed = self.panel.before_open(self.index, self.account.shares)
        if changed:
            before = self.account.shares.copy()
            self.account.shares.update(changed)
            self.account.lots.adjust_for_share_actions(before, self.account.shares)
        income = getattr(self.panel, "income", None)
        dividend_accounting = income is not None and self.panel.income_proof["complete"]
        if dividend_accounting:
            self.account.claims = {s: float(v) for s, v in income.opening_claims(day).items()}
        starting = self.account.shares.copy()
        if self.pending is not None:
            attempt, fills = self.account.match(self.panel, self.index, *self.pending)
            self.attempts.append(attempt)
            self.fills.extend(fills)
            if self.monthly_max_retries is not None:
                self.monthly_failures = 0 if attempt["batch_complete"] else self.monthly_failures + 1
                constructed = attempt["batch_complete"]
            else:
                constructed = bool(fills)  # Legacy construction month is unchanged.
            if self.construction_month is None and constructed:
                self.construction_month = day[:7]
            self.pending = None  # Every signal has exactly one opening attempt.
        return day, attempt, fills, starting, income, dividend_accounting

    def opening_snapshot(self):
        """Terminal opening-only snapshot; never value, decide a close, or advance its day."""
        if not self.open_ended or getattr(self.panel, "income", None) is not None:
            raise ValueError("Opening-only rehearsal requires an open-ended price-only account")
        pending_order = deepcopy(self.pending[0]) if self.pending is not None else None
        day, attempt, fills, starting, _, _ = self._settle_opening()
        self.account.lots.check_balances(self.account.shares)
        # Keep failed=True: this instance may not repeat the opening or proceed
        # into a full-day step. Future recovery must use the immutable record.
        return deepcopy({"date": day, "pending_order": pending_order, "attempt": attempt, "fills": fills,
                         "cash": self.account.cash, "shares": self.account.shares, "starting": starting, "lots": self.account.lots.evidence(),
                         "transition": self.account.transition, "strategy_state": self.state,
                         "monthly_failures": self.monthly_failures, "construction_month": self.construction_month,
                         "share_changes": [item for item in getattr(self.panel, "changes", ()) if item["session"] == day]})

    def continuation_state(self, day):
        """Price-only native continuation after a successful close, no history replay."""
        if (self.failed or not self.open_ended or self.index == 0 or self.panel.dates[self.index-1] != day
                or getattr(self.panel, "income", None) is not None or self.benchmark is not None):
            raise ValueError("Native continuation requires a completed price-only ETF day")
        self.account.lots.check_balances(self.account.shares)
        pending = None
        if self.pending is not None:
            signal, intent, gaps, targets = self.pending
            pending = {"signal": signal, "intent": allocation_state(intent), "gaps": gaps,
                       "targets": sorted(targets) if targets is not None else None}
        return deepcopy({"day": day, "cash": self.account.cash, "shares": self.account.shares,
                         "lots": self.account.lots.evidence(), "transition": self.account.transition,
                         "strategy_state": self.state, "pending": pending, "months": dict(self.months),
                         "monthly_failures": self.monthly_failures, "construction_month": self.construction_month,
                         "evaluated": self.evaluated, "retrospective": {"units": self.retrospective.units,
                         "cash_bridge": self.retrospective.cash_bridge, "trade_gaps": sorted(self.retrospective.trade_gaps)}})

    def restore_continuation(self, previous, snapshots):
        """Restore one verified close and immutable native snapshots; never run prior days."""
        if (self.failed or self.index != 0 or self.series or self.pending is not None or not self.open_ended
                or getattr(self.panel, "income", None) is not None or self.benchmark is not None
                or len(self.panel.dates) != 2 or previous["day"] != self.panel.dates[0]
                or not snapshots or snapshots[-1]["date"] != previous["day"]):
            raise ValueError("Native continuation requires a fresh adjacent-day price-only instance")
        row = deepcopy(previous)
        snapshots = deepcopy(snapshots)
        last = snapshots[-1]
        if (row["cash"] != last["equity"]["cash"] or row["shares"] != last["equity"]["shares"]
                or row["strategy_state"] != last["strategy_state"]
                or (row["pending"] or {}).get("signal") != last["signal"]):
            raise ValueError("Native continuation differs from immutable complete account")
        self.account.cash, self.account.shares = row["cash"], row["shares"]
        self.account.lots = legacy_v1.StockLots(self.panel.symbols, row["lots"]["acquisition_lots"])
        self.account.lots.check_balances(self.account.shares)
        if self.account.lots.evidence() != row["lots"]:
            raise ValueError("Native continuation acquisition lots differ")
        self.account.transition, self.state = row["transition"], row["strategy_state"]
        self.months = Counter(row["months"])
        self.monthly_failures, self.construction_month = row["monthly_failures"], row["construction_month"]
        self.evaluated = row["evaluated"]
        r = row["retrospective"]
        self.retrospective = _RetrospectiveAccount(r["units"], r["cash_bridge"], set(r["trade_gaps"]))
        self.series = [x["equity"] for x in snapshots]
        self.signals = [x["signal"] for x in snapshots if x["signal"] is not None]
        self.attempts = [x["attempt"] for x in snapshots if x["attempt"] is not None]
        self.fills = [fill for x in snapshots for fill in x["fills"]]
        self.skipped = [skip for x in snapshots for skip in x["skipped_decisions"]]
        if row["pending"] is not None:
            p = row["pending"]
            self.pending = p["signal"], restore_allocation_state(p["intent"]), p["gaps"], set(p["targets"]) if p["targets"] is not None else None
        self.index = 1

    def closing_snapshot(self, opening, *, allow_decision=True):
        """Resume a checked synthetic price-only opening on a newly rebuilt prefix."""
        if (self.failed or not self.open_ended or getattr(self.panel, "income", None) is not None
                or self.index == len(self.panel.dates)):
            raise ValueError("Closing recovery requires a fresh price-only prefix")
        day = self.panel.dates[self.index]
        expected_order = self.pending[0] if self.pending is not None else None
        if (opening["date"] != day or opening["pending_order"] != expected_order
                or opening["strategy_state"] != self.state or "starting" not in opening):
            raise ValueError("Closing recovery differs from the checked opening/prefix")
        self.failed = True
        row = deepcopy(opening)
        self.account.cash = row["cash"]
        self.account.shares = row["shares"]
        self.account.lots = legacy_v1.StockLots(self.panel.symbols, row["lots"]["acquisition_lots"])
        self.account.lots.check_balances(self.account.shares)
        if self.account.lots.evidence() != row["lots"]:
            raise ValueError("Closing recovery acquisition lots differ")
        self.account.transition = row["transition"]
        self.monthly_failures = row["monthly_failures"]
        self.construction_month = row["construction_month"]
        if row["attempt"] is not None:
            self.attempts.append(row["attempt"])
        self.fills.extend(row["fills"])
        self.pending = None
        return self._settle_close(day, row["attempt"], row["fills"], row["starting"], None, False, require_complete=True,
                                  allow_decision=allow_decision)

    def step(self):
        """Settle the next opening, value the account, then request one close decision."""
        day, attempt, fills, starting, income, dividend_accounting = self._settle_opening()
        return self._settle_close(day, attempt, fills, starting, income, dividend_accounting)

    def _settle_close(self, day, attempt, fills, starting, income, dividend_accounting, *, require_complete=False,
                      allow_decision=True):
        if income is not None:
            payment, dividend_state = income.close(day, self.account.shares)
            if dividend_accounting:
                self.account.claims = dividend_state["receivable_by_symbol"]
                self.account.cash += payment  # Payment-day open already settled.
                observe = getattr(self.groups, "settled_income_session", None)
                if observe:
                    observe(attempt, income)
        point = self._value(day, starting, fills)
        if income is not None:
            point["dividends"] = {**dividend_state, "accounting": (
                "included_in_equity" if dividend_accounting else "known_events_only_not_in_equity")}
        if require_complete and (point["nav"] is None or point["valuation_gaps"]):
            raise IncompleteClosingValuation("收盘估值证据不足；保留开盘，不发布完整日")
        self.series.append(point)
        before = len(self.skipped)
        if allow_decision:
            self._close(day)
        else:
            self.months[day[:7]] += 1
        snapshot = deepcopy({
            "date": day, "equity": point, "attempt": attempt, "fills": fills,
            "signal": self.pending[0] if self.pending is not None else None,
            "strategy_state": self.state, "skipped_decisions": self.skipped[before:],
        })
        self.index += 1
        self.failed = False
        return snapshot

    def _value(self, day, starting, fills):
        # This ledger values the settled day independently of the earlier
        # strategy signal cutoff. Never feed adjusted marks to the strategy.
        account = self.account
        marks = _close_marks(self.panel, self.index, session_cutoff(day))
        nav = account.equity({symbol: row["price"] for symbol, row in marks.items()})
        self.retrospective.apply(starting, fills, self.panel.adjusted_opens)
        reviewed_nav, adjustment_gaps = self.retrospective.close(account, day, marks, fills)
        return {
            "date": day, "nav": nav, "retrospective_nav": reviewed_nav,
            "cash": account.cash, "shares": account.shares.copy(), "marks": marks,
            "valuation_gaps": sorted(s for s, n in account.shares.items() if n > _EPSILON and marks[s]["price"] is None),
            "adjustment_gaps": sorted(adjustment_gaps),
        }

    def _close(self, day):
        panel, index, account = self.panel, self.index, self.account
        decision, decision_groups, benchmark = self.decision, self.groups, self.benchmark
        monthly = isinstance(benchmark, MonthlyEqualWeightBenchmark)
        month = day[:7]
        self.months[month] += 1
        last_known = index + 1 == len(panel.dates)
        terminal = last_known and not self.open_ended
        if terminal and not (
            self.settle_last_open and decision is not None and self.attempts and self.attempts[-1]["date"] == day
        ):
            return
        cutoff = observed_signal_cutoff(day, self.clock)
        if not last_known and cutoff >= session_cutoff(panel.dates[index + 1], opening=True):
            raise ValueError("Observed signals must precede the next proxy opening")
        decision_targets = None
        if benchmark is not None:
            if self.monthly_max_retries is not None and self.monthly_failures > self.monthly_max_retries:
                return  # Give up without liquidating, as for the fixed threshold policy.
            waiting_for_initial = self.monthly_max_retries is not None and self.construction_month is None
            emit = not self.signals or (
                monthly and not waiting_for_initial and self.months[month] == 1 and month != self.construction_month
            )
            if not emit:
                if self.monthly_max_retries is not None and self.monthly_failures:
                    self.pending = self.signals[-1], self.monthly_intent, {}, None
                return
            members = benchmark.constituents if monthly else (benchmark,)
            intent = TargetAllocationIntent(weights=dict.fromkeys(members, 1 / len(members)),
                                            purpose="monthly" if self.signals else "initial", cycle=month)
            self.monthly_intent = intent
            self.monthly_failures = 0
            missing = {}
        else:
            history, inputs = panel.decision_inputs(index, cutoff, self.count)
            missing = inputs["missing_history_bars"]
            if self.other_inputs or (decision_groups is None and self.count and len(missing) == len(panel.symbols)):
                self.skipped.append({"date": day, "reason": "declared_input_unavailable",
                                "unavailable": self.other_inputs or sorted(missing)})
                return
            native = account.transition
            week_start = index == 0 or date.fromisoformat(day).isocalendar()[:2] != date.fromisoformat(
                panel.dates[index - 1]
            ).isocalendar()[:2]
            signal_marks = _close_marks(panel, index, cutoff)
            signal_nav = account.equity({symbol: row["price"] for symbol, row in signal_marks.items()})
            receivables = {}
            if getattr(panel, "income", None) and panel.income_proof["complete"]:
                receivables = panel.income.state.get("receivable_by_symbol", {})
            context = DecisionContext(
                signal_date=day, cash=account.cash, shares=account.shares, equity=signal_nav,
                month_session=self.months[month], week_start=week_start,
                rebalance_anchor_date=native["rebalance_anchor_date"],
                previous_order_attempted=native["previous_order_attempted"],
                last_filled_target=native["last_filled_target"],
                last_monthly_filled_target=native["last_monthly_filled_target"],
                prior_close_weights={
                    **{s: ((n * signal_marks[s]["price"] if n > _EPSILON else 0) + receivables.get(s, 0))
                       / signal_nav for s, n in account.shares.items() if n > _EPSILON or s in receivables},
                    "CASH": account.cash / signal_nav,
                } if signal_nav else None,
                calendar_cursors={"observed_inputs": inputs},
            )
            if decision_groups is None:
                intent, self.state = decision(context, self.state, history=history)
            else:
                evaluated, intent, self.state, decision_targets = decision_groups.decide(
                    decision, context, self.state, history, inputs, self.skipped,
                )
                if not evaluated:
                    return
                missing = {}  # Required per-group history was already checked.
        if intent.assets - set(panel.symbols):
            raise ValueError("Observed target outside the authorized universe")
        self.evaluated += 1
        if terminal:
            # Consume the actual final opening feedback, but never fabricate
            # a next session or emit an order beyond the authorized calendar.
            return
        order = intent.to_legacy()
        if order is not None:
            # A simulated account cannot know the next observed day at this close.
            execution_date = None if self.open_ended else panel.dates[index + 1]
            signal = {"date": day, "decision_date": day, "execution_date": execution_date,
                      **order, "target_weights": dict(intent.weights or {})}
            # Optional, non-authoritative explanation. Do not append a trace to
            # the worker's bounded state or copy arbitrary state by default.
            if self.signal_note_key and isinstance(self.state, Mapping):
                note = self.state.get(self.signal_note_key)
                if note is not None:
                    signal["strategy_note"] = deepcopy(note)
            if decision_targets is not None:
                signal["decision_targets"] = sorted(decision_targets)
            self.signals.append(signal)
            self.pending = signal, intent, missing, decision_targets

    def result(self):
        """No partial run may claim full-period metrics."""
        if self.failed or self.index != len(self.panel.dates):
            raise ValueError("Observed replay has not finished")
        raw_complete = self.evaluated > 0 and all(row["nav"] is not None for row in self.series)
        complete = raw_complete and all(row["retrospective_nav"] is not None for row in self.series)
        final = self.series[-1]
        raw_return = final["nav"] / self.initial_cash - 1 if raw_complete else None
        total_return = final["retrospective_nav"] / self.initial_cash - 1 if complete else None
        if "dividends" in final:
            included = final["dividends"]["accounting"] == "included_in_equity"
            complete = raw_complete and included
            total_return = raw_return if complete else None
            if complete:
                raw_return = (final["nav"] - final["dividends"]["entitled"]) / self.initial_cash - 1
        versions = {} if self.account.legacy else {
            "execution_version": OBSERVED_EXECUTION, "valuation_version": OBSERVED_VALUATION,
        }
        retry = {} if self.monthly_max_retries is None else {
            "monthly_paused": self.monthly_failures > self.monthly_max_retries,
        }
        return {
            **versions, **retry,
            "signals": self.signals, "order_attempts": self.attempts, "fills": self.fills,
            "equity_curve": self.series, "skipped_decisions": self.skipped,
            "evaluated_decisions": self.evaluated, "strategy_state": self.state,
            "metrics": {
                "raw_price_return": raw_return,
                "total_return": total_return,
                "complete_interval": complete,
            },
        }


def run_observed(panel: ObservedPanel, **options):
    """Batch evaluation is the same day-by-day ledger with no second matcher."""
    account = ObservedReplay(panel, **options)
    for _ in account.sessions:
        account.step()
    return account.result()
