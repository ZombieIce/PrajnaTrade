"""V2 monthly benchmark order life-cycle over the native A-share lot matcher."""

from collections import defaultdict
from dataclasses import dataclass, field
from math import floor, fsum, sqrt
from statistics import mean, stdev

from prajna_core.contracts import MonthlyEqualWeightBenchmark, TargetAllocationIntent
from prajna_core.market.decision_state import initial_transition_state
from prajna_core.market.etf_execution import execution_ineligibility
from prajna_core.market.etf_valuation import score_discovery_valuation, score_observed_valuation
from prajna_core.market.pit import session_cutoff

from . import legacy_v1
from .decision_runtime import RuntimeReplay
from .etf_dividends import valuation_dividend_gaps

_EPSILON = 1e-9


@dataclass
class _Cycle:
    signal: dict
    amount: float | None = None
    targets: dict[str, float] = field(default_factory=dict)
    remaining: dict[str, float] = field(default_factory=dict)
    complete: set[str] = field(default_factory=set)


@dataclass
class _Account:
    shares: dict[str, float]
    lots: legacy_v1.StockLots
    cash: float
    dividends: dict = field(default_factory=lambda: {"booked": [], "receivables": []})
    close_positions: dict = field(default_factory=dict)
    dividend_cash_locks: list[dict] = field(default_factory=list)

    @property
    def restricted_cash(self) -> float:
        return fsum(row["amount"] for row in self.dividend_cash_locks)

    @property
    def buying_power(self) -> float:
        return max(0.0, self.cash - self.restricted_cash)

    def release_for_signal(self, day: str) -> None:
        # Settlement is confirmed by this signal close, not by an
        # earlier open. No lock is released for the superseded cycle.
        self.dividend_cash_locks = [row for row in self.dividend_cash_locks if row["confirmed_on"] > day]

    def credit_dividends(self, payment: float, day: str) -> None:
        movements = [
            *self.dividends["payments"],
            *(row for row in self.dividends["corrections"] if row["target"] == "cash"),
        ]
        for movement in movements:
            event = movement["symbol"], movement["event_id"]
            amount = movement["amount"]
            if amount > 0:
                self.dividend_cash_locks.append({"event": event, "confirmed_on": day, "amount": amount})
            elif amount < 0:
                # A reversal can remove unspent locks for this event, not
                # a different event's cash restricted to a new cycle.
                remaining = -amount
                for row in reversed(self.dividend_cash_locks):
                    if row["event"] == event:
                        reversed_amount = min(remaining, row["amount"])
                        row["amount"] -= reversed_amount
                        remaining -= reversed_amount
        self.dividend_cash_locks = [row for row in self.dividend_cash_locks if row["amount"] > _EPSILON]
        self.cash += payment

    @property
    def receivables(self) -> list[dict]:
        return self.dividends["receivables"]


def _opening_evidence(day, symbols, bars, options, carry, applied):
    pool = options.get("stock_pool")
    automatic = pool is not None and pool.get("version") == "cn-etf-authority-v1"
    prices, blockers, valuation_prices = {}, {}, {}
    for symbol in symbols:
        row = bars.get((day, symbol))
        reason = "missing_bar" if row is None else execution_ineligibility(
            row, require_band=automatic or bool(row.get("execution_price_band_required")),
            check_availability=True,
        )
        prices[symbol] = None if reason else float(row["open"])
        blockers[symbol] = reason
        # A verified opening print is a valuation even when required band
        # evidence is missing. The print cannot authorize an order by itself.
        value = float(row["open"]) if reason in (None, "price_band_unverified") else None
        if value is None and options["valuation_policy_version"] == legacy_v1.CARRY_FORWARD_SUSPENDED_VALUATION:
            # The previous trusted mark is usable only when the current
            # full-day no-trade evidence was already known at this opening.
            # An effective action can change the basis; do not guess a price.
            anchor = carry[symbol].anchor
            if (anchor and not carry[symbol].chain_broken and not applied[symbol]
                    and legacy_v1.classify_no_trade_for_valuation(
                        row, session_cutoff(day, opening=True), data_kind=options["data_kind"],
                        schema_version=options.get("schema_version"),
                    )[0]):
                value = anchor["valuation_price"]
        valuation_prices[symbol] = value
    return prices, blockers, valuation_prices


def _buy_cost(quantity, raw, band, slip, fee, policy):
    """Quote an exact quantity before selecting native matcher amount envelopes."""
    price = raw * (1 + slip)
    if band is not None:
        price = min(band["upper"], max(band["lower"], price))
    notional = quantity * price
    if policy is None:
        return notional + notional * fee
    commission = max(notional * policy["commission_rate"], policy["minimum_commission"])
    return notional + commission + notional * policy["buy_tax_rate"] + notional * policy["transfer_fee_rate"]


def _buy_envelopes(day, demands, prices, bars, cash, fee, slip, trading_cost_policy):
    policy = None
    if trading_cost_policy is not None:
        policy = next((entry for entry in reversed(trading_cost_policy["schedule"])
                       if entry["effective_from"] <= day), None)
        if policy is None:
            raise ValueError(f"No trading cost policy is effective on {day}.")
    caps = {
        symbol: _buy_cost(quantity, prices[symbol], bars[day, symbol].get("price_limits"), slip, fee, policy)
        for symbol, quantity in demands.items()
    }
    if fsum(caps.values()) <= cash:
        return caps
    deficits = {symbol: quantity * prices[symbol] for symbol, quantity in demands.items()}
    scale = max(0.0, cash) / fsum(deficits.values()) if deficits else 0.0
    return {symbol: min(caps[symbol], deficit * scale) for symbol, deficit in deficits.items()}


def _match(account, day, signal, orders, prices, bars, lots, options, *, buying=False):
    if not orders:
        return [], {}
    capital = account.buying_power if buying else account.cash
    attempt, fills, remainder, account.shares, _ = legacy_v1.match_open_lot_day(
        day, signal, {}, prices, bars, capital, account.shares,
        options["transaction_cost_bps"] / 10_000, options["slippage_bps"] / 10_000,
        lot_sizes=lots, symbol_order=tuple(lots), stock_lots=account.lots,
        purpose_orders=orders, cost_policy=options.get("trading_cost_policy"),
    )
    account.cash += remainder - capital
    if buying and remainder < -_EPSILON:
        raise ValueError("Native execution would borrow from the benchmark account")
    for fill in fills:
        if source := bars[day, fill["symbol"]].get("open_source"):
            fill["open_evidence"] = {key: source[key] for key in ("source", "evidence_id")}
    return fills, {order["symbol"]: order for order in attempt["lot_orders"]}


def _delta_quantity(shares, target, lot):
    delta = target - shares
    if delta < 0 and not target:  # The native matcher accepts a full odd-lot exit.
        return delta
    qty = lot * floor((abs(delta) + _EPSILON) / lot)
    return qty if delta >= 0 else -qty


def _at_limit(row, open_price, delta):
    band = row.get("price_limits")
    if not band:
        return None
    if delta > 0 and open_price == band["upper"]:
        return "limit_up_queue_unproven"
    if delta < 0 and open_price == band["lower"]:
        return "limit_down_queue_unproven"
    return None


def _cycle_attempt(cycle, account, day, bars, members, lots, options, opening, unresolved, dividend_value):
    prices, blockers, valuation_prices = opening
    starting = account.shares.copy()
    if cycle.amount is None and dividend_value is not None and not any(
        unresolved[symbol] or valuation_prices[symbol] is None
        for symbol in members if starting[symbol] > _EPSILON
    ):
        cycle.amount = (account.cash + dividend_value + fsum(
            starting[symbol] * valuation_prices[symbol] for symbol in members if starting[symbol] > _EPSILON
        )) / len(members)

    sells, buys = {}, {}
    remaining_members = [symbol for symbol in members if symbol not in cycle.complete]
    for symbol in remaining_members:
        if cycle.amount is None:
            blockers[symbol] = "equity_basis_unknown"
            continue
        if unresolved[symbol]:
            blockers[symbol] = "corporate_action_unverified"
            continue
        price = prices[symbol]
        if price is None:
            continue
        target = cycle.targets.get(symbol)
        if target is None:
            target = lots[symbol] * floor(cycle.amount / price / lots[symbol] + _EPSILON)
            delta = _delta_quantity(starting[symbol], target, lots[symbol])
        else:
            delta = cycle.remaining[symbol]
        if blocked := _at_limit(bars[day, symbol], price, delta):
            blockers[symbol] = blocked
            continue
        cycle.targets[symbol] = target
        cycle.remaining.setdefault(symbol, delta)
        if delta < 0:
            sells[symbol] = {"side": "sell", "purpose": "core", "amount": -delta * price}
        elif delta > 0:
            buys[symbol] = delta

    sells_filled, sell_orders = _match(account, day, cycle.signal, sells, prices, bars, lots, options)
    envelopes = _buy_envelopes(
        day, buys, prices, bars, account.buying_power, options["transaction_cost_bps"] / 10_000,
        options["slippage_bps"] / 10_000, options.get("trading_cost_policy"),
    )
    buy_orders = {symbol: {"side": "buy", "purpose": "core", "amount": amount}
                  for symbol, amount in envelopes.items() if amount > _EPSILON}
    buys_filled, buy_evidence = _match(
        account, day, cycle.signal, buy_orders, prices, bars, lots, options, buying=True,
    )
    fills = sells_filled + buys_filled
    evidence = {**sell_orders, **buy_evidence}
    filled_quantity = {fill["symbol"]: fill["quantity"] for fill in fills}
    orders = []
    for symbol in remaining_members:
        target = cycle.targets.get(symbol)
        remaining = cycle.remaining.get(symbol)
        quantity = filled_quantity.get(symbol, 0.0)
        if remaining is not None and quantity:
            remaining += quantity if remaining < 0 else -quantity
            if abs(remaining) < lots[symbol] - _EPSILON and target != 0:
                remaining = 0.0
            cycle.remaining[symbol] = remaining
        if remaining == 0:
            cycle.complete.add(symbol)
        order = evidence.get(symbol, {})
        status = "filled" if remaining == 0 else "partially_filled" if quantity else "unfilled"
        reason = None if remaining == 0 else blockers.get(symbol) or (
            "cash_constrained" if symbol in buys else order.get("reason") or "pending_lots"
        )
        orders.append({
            **order, "symbol": symbol, "target_amount": cycle.amount,
            "target_position_quantity": target, "actual_filled_quantity": quantity,
            "remaining_order_quantity": remaining, "status": status, "reason": reason,
        })
    complete = len(cycle.complete) == len(members)
    return {
        "date": day, "signal_date": cycle.signal["date"], "cycle": cycle.signal["cycle"],
        "purpose": cycle.signal["purpose"], "lot_orders": orders, "batch_complete": complete,
        "status": "filled" if complete else "partially_filled" if fills else "not_filled",
    }, fills


def _close_point(day, account, bars, unresolved, carry_states, applied, options):
    options_ = {"data_kind": options["data_kind"], "schema_version": options.get("schema_version")}
    if options["valuation_policy_version"] == legacy_v1.CARRY_FORWARD_SUSPENDED_VALUATION:
        return legacy_v1.value_carry_forward_session(
            day, bars, account.shares, account.cash, account.receivables, unresolved, carry_states, applied, **options_,
        )
    cutoff = session_cutoff(day)
    holdings, gaps = {}, []
    for symbol, quantity in account.shares.items():
        row = bars.get((day, symbol), {})
        trusted = (
            (row.get("trading_status") == "trading" or row.get("trading_status") == "partial_halt"
             and (options_["data_kind"] == "real" or (options_["schema_version"] or 0) >= 3))
            and not row.get("close_conflict") and not row.get("status_conflict")
            and legacy_v1.valid_price(row.get("close"))
            and legacy_v1.close_available(row, cutoff, options_["data_kind"])
        )
        close = row["close"] if trusted else None
        if quantity > _EPSILON and close is None:
            gaps.append({"date": day, "symbol": symbol, "reason": "missing_or_unconfirmed_unadjusted_close"})
        gaps.extend({"symbol": symbol, **gap} for gap in unresolved[symbol])
        holdings[symbol] = {
            "quantity": quantity, "close": close,
            "market_value": (quantity * close if close is not None else None) if quantity > _EPSILON else 0.0,
        }
    owed = fsum(row["amount"] for row in account.receivables)
    value = fsum(holding["market_value"] or 0.0 for holding in holdings.values())
    return {
        "date": day, "cash": account.cash, "holdings": holdings, "receivables": list(account.receivables),
        "market_value": None if gaps else value, "dividend_receivables": None if gaps else owed,
        "nav": None if gaps else account.cash + value + owed,
    }, gaps


def _metrics(curve, attempts, fills, initial_cash, gaps):
    closing = curve[-1]["nav"]
    complete = all(point["nav"] is not None for point in curve)
    peak = initial_cash
    drawdown = 0.0
    if initial_cash and complete:
        for point in curve:
            peak = max(peak, point["nav"])
            drawdown = min(drawdown, point["nav"] / peak - 1.0)
    daily = [right["nav"] / left["nav"] - 1 for left, right in zip(curve, curve[1:], strict=False)
             if left["nav"] and right["nav"] is not None]
    deviation = stdev(daily) if len(daily) > 1 else 0.0
    return {
        "sessions": len(curve), "valued_sessions": sum(point["nav"] is not None for point in curve),
        "total_return": closing / initial_cash - 1 if initial_cash and complete else None,
        "max_drawdown": drawdown if initial_cash and complete else None,
        "sharpe": mean(daily) / deviation * sqrt(252) if complete and deviation > 0 else None,
        "fees_paid": fsum(fill["fee"] for fill in fills),
        "slippage_paid": fsum(fill["slippage"] for fill in fills),
        "ending_equity": closing, "fills": len(fills), "signal_gaps": 0,
        "orders_filled": sum(attempt["status"] == "filled" for attempt in attempts),
        "orders_unfilled": sum(attempt["status"] != "filled" for attempt in attempts),
        "valuation_gaps": len(gaps),
    }


def _apply_share_actions(day, account, actions, unresolved):
    applied = {symbol: [] for symbol in account.shares}
    before = dict(account.shares)
    for row in actions:
        symbol = row["symbol"]
        if row["type"] != "share_adjustment" or account.shares[symbol] <= _EPSILON:
            continue
        if (not legacy_v1.valid_price(row.get("ratio")) or not row.get("availability_evidence")
                or not legacy_v1.instant_by(row.get("available_at"), session_cutoff(day, opening=True))):
            unresolved[symbol].append({"date": day, "reason": "share_adjustment_terms_unverified"})
            continue
        account.shares[symbol] *= row["ratio"]
        applied[symbol].append(row)
    account.lots.adjust_for_share_actions(before, account.shares)
    return applied



def _account_gaps(dividend_gaps, unresolved):
    by_symbol = {symbol: list(issues) for symbol, issues in unresolved.items()}
    for gap in dividend_gaps:
        by_symbol[gap["symbol"]].append(gap)
    return by_symbol


def _dividend_ledger(day, account, data, actions, opening_date, cutoff):
    facts = legacy_v1.for_decision(
        [row for row in data.get("dividend_facts", []) if row["symbol"] in account.shares], cutoff,
    )
    return legacy_v1.settle_stock_dividends(
        day, facts, account.dividends["booked"], account.close_positions,
        [row for row in actions if row["type"] == "cash_dividend"
         and legacy_v1.instant_by(row.get("available_at"), cutoff)],
        security_classes=("ETF",), opening_date=opening_date,
        opening_assumes_no_entitlements=True,
    )


def _settle_dividends(day, account, data, actions, options, opening_date):
    account.close_positions[day] = dict(account.shares)
    cutoff = legacy_v1.dividend_cutoff(day, options["decision_policy"])
    payment, account.dividends = _dividend_ledger(day, account, data, actions, opening_date, cutoff)
    account.credit_dividends(payment, day)


def run_monthly_benchmark(benchmark: MonthlyEqualWeightBenchmark, data, snapshot_id, content_hash, *, options):
    """Replay only the provided stage's calendar and bars; no file or provider access."""
    days = tuple(row["date"] for row in data["calendar"])
    lots = {symbol: options["lot_sizes"][symbol] for symbol in benchmark.constituents}
    members = tuple(lots)
    bars = {(row["date"], row["symbol"]): row for row in data["raw_bars"] if row["symbol"] in lots}
    actions = defaultdict(list)
    for row in data["corporate_actions"]:
        if row["symbol"] in lots:
            actions[row["date"]].append(row)
    initial_cash = options["initial_cash"]
    account = _Account(dict.fromkeys(members, 0.0), legacy_v1.StockLots(members), initial_cash)
    unresolved = {symbol: [] for symbol in members}
    carries = {symbol: legacy_v1.CarryState() for symbol in members}
    curve, attempts, signals, fills, cancellations, gaps, dividend_gaps = [], [], [], [], [], [], []
    decisions: dict = {}
    cycle: _Cycle | None = None
    scheduled: _Cycle | None = None
    built_month = None
    for index, day in enumerate(days):
        month = day[:7]
        if scheduled is not None:
            if cycle is not None:
                for symbol in members:
                    if symbol in cycle.complete:
                        continue
                    target = cycle.targets.get(symbol)
                    cancellations.append({
                        "date": day, "cycle": cycle.signal["cycle"], "symbol": symbol,
                        "target_amount": cycle.amount, "target_position_quantity": target,
                        "remaining_order_quantity": cycle.remaining.get(symbol),
                        "reason": "replaced_by_new_month",
                    })
            cycle, scheduled = scheduled, None
            account.release_for_signal(cycle.signal["date"])
        applied = _apply_share_actions(day, account, actions[day], unresolved)
        if cycle is not None and len(cycle.complete) < len(members):
            opening = _opening_evidence(day, members, bars, options, carries, applied)
            # Recognize the economic value of entitlement on an ex-date open,
            # using only disclosures already knowable then. The settlement
            # view is not committed: any modeled payment contributes to
            # equity here, not to this cycle's purchasing cash.
            payment, opening_dividends = _dividend_ledger(
                day, account, data, actions[day], days[0], session_cutoff(day, opening=True),
            )
            opening_gaps = valuation_dividend_gaps(opening_dividends["evidence_gaps"])
            basis_gaps = _account_gaps(opening_gaps, unresolved)
            dividend_value = (
                None if opening_gaps else payment + fsum(row["amount"] for row in opening_dividends["receivables"])
            )
            attempt, daily = _cycle_attempt(
                cycle, account, day, bars, members, lots, options, opening, basis_gaps, dividend_value,
            )
            attempts.append(attempt)
            fills.extend(daily)
            if built_month is None and cycle.amount is not None:
                built_month = month
        _settle_dividends(day, account, data, actions[day], options, days[0])
        dividend_gaps.extend(account.dividends["evidence_gaps"])
        closing_gaps = valuation_dividend_gaps(account.dividends["evidence_gaps"])
        point, missing = _close_point(
            day, account, bars, _account_gaps(closing_gaps, unresolved), carries, applied, options,
        )
        point.update(
            dividends=account.dividends, buying_power=account.buying_power,
            restricted_dividend_cash=account.restricted_cash,
        )
        curve.append(point)
        gaps.extend(missing)
        if index + 1 == len(days):
            continue
        if index == 0 or (
            days[index - 1][:7] != month and month != built_month
        ):
            weights = dict.fromkeys(members, 1 / len(members))
            purpose = "initial" if index == 0 else "monthly"
            intent = TargetAllocationIntent(weights=weights, purpose=purpose, cycle=month)
            signal = {"date": day, "decision_date": day, "execution_date": days[index + 1],
                      "target_weights": weights, "purpose": purpose, "cycle": month}
            decisions[day] = (intent, None)
            signals.append(signal)
            scheduled = _Cycle(signal)
    receipt = {
        "snapshot_id": snapshot_id, "partition_name": options["partition_name"],
        "partition_content_hash": content_hash, "data_kind": options["data_kind"],
        "initial_cash": initial_cash, "ending_equity": curve[-1]["nav"],
        "signals": signals, "order_attempts": attempts, "cancellations": cancellations,
        "fills": fills, "equity_curve": curve,
        "metrics": _metrics(curve, attempts, fills, initial_cash, gaps),
        "gaps": {"valuation": gaps, "dividends": dividend_gaps},
    }
    if options["partition_name"] == "discovery":
        score_discovery_valuation(receipt, data, evidence_aware=True)
    else:
        score_observed_valuation(receipt, data)
    return RuntimeReplay(decisions, None, initial_transition_state(), receipt)
