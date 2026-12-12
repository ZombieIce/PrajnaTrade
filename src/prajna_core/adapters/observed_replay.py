"""Exploratory observed-axis decision timing over the frozen native lot matcher."""

from collections import Counter
from collections.abc import Mapping, Sequence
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
from .lot_buying import buy_envelopes

_CLOSE_FIELDS = ("symbol", "open", "high", "low", "close", "volume")
_EPSILON = 1e-9
_MAX_MARK_AGE = 5


def _signal_bar(row):
    return {key: row[key] for key in _CLOSE_FIELDS}


@dataclass(frozen=True)
class ObservedPanel:
    """Only local Development rows; knowledge times remain distinct from dates."""

    dates: Sequence[str]
    symbols: Sequence[str]
    bars: Mapping[tuple[str, str], dict]
    adjustments: Mapping[tuple[str, str], float]
    adjusted_opens: Mapping[tuple[str, str], float] = field(default_factory=dict)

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
    transition: dict = field(default_factory=initial_transition_state)

    def equity(self, marks):
        if any(marks[symbol] is None for symbol, amount in self.shares.items() if amount > _EPSILON):
            return None
        return self.cash + fsum(
            amount * marks[symbol] for symbol, amount in self.shares.items() if amount > _EPSILON
        )

    def _match_native(self, day, signal, orders, prices, panel):
        if not orders:
            return [], [], True
        receipt, fills, cash, shares, _ = legacy_v1.match_open_lot_day(
            day, signal, {}, prices, panel.bars, self.cash, self.shares, self.cost, self.slippage,
            symbol_order=tuple(panel.symbols), lot_sizes=dict.fromkeys(panel.symbols, 100),
            cost_policy=self.policy, stock_lots=self.lots, purpose_orders=orders,
        )
        if cash < 0:
            raise ValueError("Observed native account would borrow cash")
        self.cash, self.shares = cash, shares
        return receipt["lot_orders"], fills, receipt["batch_complete"]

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
        required = set(intent.purpose_orders or {}) if intent.purpose_orders else {
            s for s in panel.symbols if weights.get(s, 0) or self.shares[s] > _EPSILON or s in fixed
        }
        if decision_targets is not None:
            required &= decision_targets
        sells, desired_buys, amount_budgets, explicit = {}, {}, {}, {}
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
            if not weights.get(symbol, 0):
                delta = -held
            elif opening_equity is None:
                blocked[symbol] = "opening_equity_unavailable"
                continue
            else:
                target = 100 * floor(opening_equity * weights[symbol] / price / 100 + _EPSILON)
                delta = target - held
            if delta < -_EPSILON:
                sells[symbol] = {"purpose": "core", "side": "sell", "amount": -delta * price}
            elif delta > _EPSILON:
                desired_buys[symbol] = delta

        if intent.purpose_orders:
            lot_orders, fills, complete = self._match_native(day, signal, explicit, prices, panel)
        else:
            sold_orders, sold, sold_complete = self._match_native(day, signal, sells, prices, panel)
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


def run_observed(
    panel: ObservedPanel, *, decision, benchmark, history_counts, schedule, initial_cash,
    transaction_cost_bps, slippage_bps, trading_cost_policy, decision_groups=None,
):
    """Replay one independent candidate or benchmark account on the same observed dates."""
    account = _Account(initial_cash, dict.fromkeys(panel.symbols, 0.0), legacy_v1.StockLots(panel.symbols),
                       transaction_cost_bps / 10_000, slippage_bps / 10_000, trading_cost_policy)
    clock = observed_signal_clock(schedule)
    count = history_counts.get("bars", 0)
    other_inputs = sorted(history_counts.keys() - {"bars"})
    series, signals, fills, attempts, skipped = [], [], [], [], []
    months: Counter[str] = Counter()
    retrospective = _RetrospectiveAccount()
    evaluated_decisions = 0
    open_next = state = construction_month = None
    monthly = isinstance(benchmark, MonthlyEqualWeightBenchmark)
    for index, day in enumerate(panel.dates):
        starting = account.shares.copy()
        daily_fills = []
        if open_next is not None:
            attempt, daily_fills = account.match(panel, index, *open_next)
            attempts.append(attempt)
            fills.extend(daily_fills)
            if monthly and construction_month is None and daily_fills:
                construction_month = day[:7]
            open_next = None  # Every signal has exactly one opening attempt.
        # The reporting ledger values the settled day independently from the
        # strategy's earlier signal clock. This ledger is never plugin input.
        marks = _close_marks(panel, index, session_cutoff(day))
        nav = account.equity({symbol: row["price"] for symbol, row in marks.items()})
        retrospective.apply(starting, daily_fills, panel.adjusted_opens)
        reviewed_nav, adjustment_gaps = retrospective.close(account, day, marks, daily_fills)
        series.append({"date": day, "nav": nav, "retrospective_nav": reviewed_nav,
                       "cash": account.cash, "shares": account.shares.copy(), "marks": marks,
                       "valuation_gaps": sorted(s for s, n in account.shares.items()
                                                if n > _EPSILON and marks[s]["price"] is None),
                       "adjustment_gaps": sorted(adjustment_gaps)})
        month = day[:7]
        months[month] += 1
        if index + 1 == len(panel.dates):
            continue
        cutoff = observed_signal_cutoff(day, clock)
        if cutoff >= session_cutoff(panel.dates[index + 1], opening=True):
            raise ValueError("Observed signals must precede the next proxy opening")
        decision_targets = None
        if benchmark is not None:
            emit = not signals or (monthly and months[month] == 1 and month != construction_month)
            if not emit:
                continue
            members = benchmark.constituents if monthly else (benchmark,)
            intent = TargetAllocationIntent(weights=dict.fromkeys(members, 1 / len(members)),
                                            purpose="monthly" if signals else "initial", cycle=month)
            missing = {}
        else:
            history, inputs = panel.decision_inputs(index, cutoff, count)
            missing = inputs["missing_history_bars"]
            if other_inputs or (decision_groups is None and count and len(missing) == len(panel.symbols)):
                skipped.append({"date": day, "reason": "declared_input_unavailable",
                                "unavailable": other_inputs or sorted(missing)})
                continue
            native = account.transition
            week_start = index == 0 or date.fromisoformat(day).isocalendar()[:2] != date.fromisoformat(
                panel.dates[index - 1]
            ).isocalendar()[:2]
            signal_marks = _close_marks(panel, index, cutoff)
            signal_nav = account.equity({symbol: row["price"] for symbol, row in signal_marks.items()})
            context = DecisionContext(
                signal_date=day, cash=account.cash, shares=account.shares, equity=signal_nav,
                month_session=months[month], week_start=week_start,
                rebalance_anchor_date=native["rebalance_anchor_date"],
                previous_order_attempted=native["previous_order_attempted"],
                last_filled_target=native["last_filled_target"],
                last_monthly_filled_target=native["last_monthly_filled_target"],
                prior_close_weights={
                    **{s: n * signal_marks[s]["price"] / signal_nav for s, n in account.shares.items()
                       if n > _EPSILON},
                    "CASH": account.cash / signal_nav,
                } if signal_nav else None,
                calendar_cursors={"observed_inputs": inputs},
            )
            if decision_groups is None:
                intent, state = decision(context, state, history=history)
            else:
                evaluated, intent, state, decision_targets = decision_groups.decide(
                    decision, context, state, history, inputs, skipped,
                )
                if not evaluated:
                    continue
                missing = {}  # Required per-group history was already checked.
        evaluated_decisions += 1
        if intent.to_legacy() is not None:
            signal = {"date": day, "decision_date": day, "execution_date": panel.dates[index + 1],
                      **intent.to_legacy(), "target_weights": dict(intent.weights or {})}
            if decision_targets is not None:
                signal["decision_targets"] = sorted(decision_targets)
            signals.append(signal)
            open_next = signal, intent, missing, decision_targets
    raw_complete = evaluated_decisions > 0 and all(row["nav"] is not None for row in series)
    complete = evaluated_decisions > 0 and all(row["retrospective_nav"] is not None for row in series)
    return {
        "signals": signals, "order_attempts": attempts, "fills": fills, "equity_curve": series,
        "skipped_decisions": skipped, "evaluated_decisions": evaluated_decisions, "strategy_state": state,
        "metrics": {
            "raw_price_return": series[-1]["nav"] / initial_cash - 1 if raw_complete else None,
            "total_return": series[-1]["retrospective_nav"] / initial_cash - 1 if complete else None,
            "complete_interval": complete,
        },
    }
