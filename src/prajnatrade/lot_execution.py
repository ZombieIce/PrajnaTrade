"""Pre-open target-weight / fixed-amount freezing and actual-open whole-lot settlement."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from datetime import date
from typing import Any

from prajnatrade.trading_status import (
    ACTUAL_OPEN_LOT_RULES,
    ETF_SYMBOLS,
    halt_conflicts_with_volume,
    halt_covers_session,
)

DEFAULT_LOT_SIZE = 100
_EPSILON = 1e-12
_CASH_TOLERANCE = 1e-12
POSITION_PURPOSES = ("core", "swing")


def stock_execution_policy() -> dict[str, str]:
    return {
        "version": "stock-open-constraints-v1",
        "sell_eligibility": "acquired_before_execution_session",
        "sell_odd_lot": "entire_sellable_purpose_balance",
        "limit_queue": "no_fill_at_own_side_limit",
        "slippage": "bounded_by_declared_price_limits",
        "undeclared_price_limits": "no_band_applied",
    }


def validate_stock_price_limits(row: Mapping[str, Any]) -> None:
    if "price_limits" not in row:
        return
    limits = row["price_limits"]
    if not isinstance(limits, dict) or set(limits) != {"lower", "upper", "evidence"}:
        raise ValueError("Stock price_limits require lower, upper and evidence.")
    lower, upper = limits["lower"], limits["upper"]
    if (
        any(type(price) not in (int, float) or not math.isfinite(price) or price <= 0
            for price in (lower, upper))
        or lower >= upper
        or not isinstance(limits["evidence"], str)
        or not limits["evidence"].strip()
    ):
        raise ValueError("Stock price_limits require positive ordered prices and evidence.")
    if any(
        price is not None and not lower <= price <= upper
        for price in (row["open"], row["high"], row["low"], row["close"])
    ):
        raise ValueError("Stock OHLC must lie inside the evidenced price_limits.")


def normalize_purpose_orders(
    orders: object, symbols: Sequence[str],
) -> dict[str, dict[str, Any]]:
    if not isinstance(orders, Mapping) or not orders:
        raise ValueError("purpose_orders must be a nonempty mapping of symbol to order.")
    normalized = {}
    for symbol, order in orders.items():
        if symbol not in symbols:
            raise ValueError(f"purpose_orders symbol {symbol!r} is outside the pool.")
        if not isinstance(order, Mapping) or set(order) != {"purpose", "side", "amount"}:
            raise ValueError("A purpose order requires purpose, side and amount.")
        if order["purpose"] not in POSITION_PURPOSES or order["side"] not in ("buy", "sell"):
            raise ValueError("A purpose order requires core or swing and buy or sell.")
        amount = order["amount"]
        if type(amount) not in (int, float) or not math.isfinite(amount) or amount <= 0:
            raise ValueError("A purpose order amount must be finite and positive.")
        normalized[symbol] = {**order, "amount": float(amount)}
    return normalized


class StockLots:
    """Trusted FIFO acquisition ledger. The purposes partition actual shares."""

    def __init__(
        self, symbols: Sequence[str], persisted: Mapping[str, Any] | None = None,
    ) -> None:
        self._lots = {
            symbol: [dict(lot) for lot in (persisted or {}).get(symbol, [])]
            for symbol in symbols
        }

    def evidence(self) -> dict[str, Any]:
        return {
            "purpose_positions": {
                symbol: {purpose: self.quantity(symbol, purpose) for purpose in POSITION_PURPOSES}
                for symbol in self._lots
            },
            "acquisition_lots": {
                symbol: deepcopy(lots) for symbol, lots in self._lots.items()
            },
        }

    def quantity(self, symbol: str, purpose: str) -> float:
        return math.fsum(
            lot["quantity"] for lot in self._lots[symbol] if lot["position_purpose"] == purpose
        )

    def sale_availability(self, symbol: str, purpose: str, day: str) -> tuple[float, float, float]:
        """Return sellable, T+1-locked and acquisition-date-unknown quantities."""
        sellable, locked, unknown = [], [], []
        for lot in self._lots[symbol]:
            if lot["position_purpose"] == purpose:
                acquired = lot["acquired_on"]
                quantities = unknown if acquired is None else sellable if acquired < day else locked
                quantities.append(lot["quantity"])
        return math.fsum(sellable), math.fsum(locked), math.fsum(unknown)

    def adjust_for_share_actions(
        self, before: Mapping[str, float], after: Mapping[str, float],
    ) -> None:
        """Mirror quantity adjustments already applied by the stage's action engine."""
        self.check_balances(before)
        for symbol, lots in self._lots.items():
            if before[symbol] == after[symbol]:
                continue
            ratio = after[symbol] / before[symbol]
            for lot in lots:
                lot["quantity"] *= ratio
                if lot.get("cost_per_share") is not None:
                    lot["cost_per_share"] /= ratio

    def check_balances(self, shares: Mapping[str, float]) -> None:
        for symbol, lots in self._lots.items():
            total = math.fsum(lot["quantity"] for lot in lots)
            if not math.isclose(shares[symbol], total, rel_tol=_EPSILON, abs_tol=_EPSILON):
                raise ValueError(f"{symbol} shares do not reconcile to actual acquisition lots.")

    def record(self, fill: dict[str, Any], purpose: str) -> None:
        symbol = fill["symbol"]
        lots = self._lots[symbol]
        quantity = fill["quantity"]
        items = []
        if fill["side"] == "buy":
            day = fill["date"]
            item = {"lot_id": f"{symbol}:{day}:{purpose}", "acquired_on": day, "quantity": quantity}
            lots.append({**item, "position_purpose": purpose})
            items.append(item)
        else:
            for lot in lots:
                if quantity <= _EPSILON:
                    break
                acquired = lot["acquired_on"]
                if lot["position_purpose"] != purpose or acquired is None or acquired >= fill["date"]:
                    continue
                taken = min(lot["quantity"], quantity)
                items.append({
                    "lot_id": lot["lot_id"], "acquired_on": acquired, "quantity": taken,
                    **{key: deepcopy(lot[key])
                       for key in ("cost_per_share", "evidence", "status", "pending_fields") if key in lot},
                })
                quantity -= taken
                lot["quantity"] -= taken
            if quantity > _EPSILON:
                raise ValueError("Sale exceeds sellable acquisition lots for its purpose.")
            self._lots[symbol] = [lot for lot in lots if lot["quantity"] > _EPSILON]
        fill.update(position_purpose=purpose, acquisition_lots=items)


def normalize_lot_sizes(
    lot_sizes: Mapping[str, int] | None = None,
    *,
    default_lot_size: int = DEFAULT_LOT_SIZE,
    symbols: Sequence[str] = ETF_SYMBOLS,
) -> dict[str, int]:
    """Validate and normalize per-symbol lot sizes as positive integers."""
    if (
        isinstance(default_lot_size, bool)
        or not isinstance(default_lot_size, int)
        or default_lot_size <= 0
    ):
        raise ValueError(f"Lot size must be a positive integer, got {default_lot_size!r}.")
    normalized = {symbol: default_lot_size for symbol in symbols}
    if lot_sizes is None:
        return normalized
    if not isinstance(lot_sizes, Mapping):
        raise ValueError("lot_sizes must be a mapping of symbol to positive integer.")
    unknown = set(lot_sizes) - set(symbols)
    if unknown:
        raise ValueError(f"Unknown symbol(s) in lot_sizes: {', '.join(sorted(unknown))}.")
    for symbol, value in lot_sizes.items():
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(
                f"Lot size for {symbol} must be a positive integer, got {value!r}."
            )
        normalized[symbol] = value
    return normalized


def normalize_trading_cost_policy(policy: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a frozen, date-effective fee and tax schedule."""
    if not isinstance(policy, Mapping) or set(policy) != {"version", "schedule"}:
        raise ValueError("trading_cost_policy requires only version and schedule.")
    if policy["version"] != "dated-trading-cost-v1":
        raise ValueError("Unsupported trading cost policy version.")
    schedule = policy["schedule"]
    if not isinstance(schedule, list) or not schedule:
        raise ValueError("trading_cost_policy.schedule must be a non-empty list.")
    normalized: list[dict[str, Any]] = []
    previous_date: date | None = None
    fields = {
        "effective_from",
        "policy_id",
        "commission_rate",
        "minimum_commission",
        "buy_tax_rate",
        "sell_tax_rate",
        "transfer_fee_rate",
    }
    for entry in schedule:
        if not isinstance(entry, Mapping) or set(entry) != fields:
            raise ValueError("Each trading cost schedule entry has an invalid shape.")
        if (
            not isinstance(entry["effective_from"], str)
            or not isinstance(entry["policy_id"], str)
            or not entry["policy_id"].strip()
        ):
            raise ValueError("Each cost policy needs an ISO date and non-empty policy_id.")
        try:
            effective = date.fromisoformat(entry["effective_from"])
        except ValueError as error:
            raise ValueError("Cost policy effective_from must be an ISO date.") from error
        if effective.isoformat() != entry["effective_from"]:
            raise ValueError("Cost policy effective_from must be an ISO date.")
        if previous_date is not None and effective <= previous_date:
            raise ValueError("Cost policy effective dates must be unique and increasing.")
        previous_date = effective
        item = {
            "effective_from": effective.isoformat(),
            "policy_id": entry["policy_id"].strip(),
        }
        for field in fields - {"effective_from", "policy_id"}:
            value = entry[field]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
                or (field.endswith("_rate") and value >= 1)
            ):
                raise ValueError(f"{field} must be a finite nonnegative rate or amount.")
            item[field] = float(value)
        normalized.append(item)
    return {"version": policy["version"], "schedule": normalized}


def _cost_policy_for_day(
    policy: Mapping[str, Any] | None, day: str,
) -> Mapping[str, Any] | None:
    if policy is None:
        return None
    selected = None
    for entry in policy["schedule"]:
        if entry["effective_from"] > day:
            break
        selected = entry
    if selected is None:
        raise ValueError(f"No trading cost policy is effective on {day}.")
    return selected


def _fill_costs(
    notional: float,
    side: str,
    fee_rate: float,
    policy: Mapping[str, Any] | None,
) -> dict[str, float | str]:
    if policy is None:
        return {"fee": notional * fee_rate}
    commission = max(
        notional * float(policy["commission_rate"]),
        float(policy["minimum_commission"]) if notional > _EPSILON else 0.0,
    )
    tax_rate = float(policy[f"{side}_tax_rate"])
    tax = notional * tax_rate
    transfer_fee = notional * float(policy["transfer_fee_rate"])
    return {
        "fee": commission + tax + transfer_fee,
        "commission": commission,
        "tax": tax,
        "transfer_fee": transfer_fee,
        "cost_policy_id": str(policy["policy_id"]),
        "cost_policy_effective_from": str(policy["effective_from"]),
    }


def _affordable_lots(
    budget: float,
    lot_unit: int,
    fill_price: float,
    fee_rate: float,
    policy: Mapping[str, Any] | None,
) -> int:
    """Find the largest whole-lot buy whose notional and charges fit the budget."""
    lots = max(0, math.floor((budget + _CASH_TOLERANCE) / (lot_unit * fill_price)))
    while lots:
        notional = lots * lot_unit * fill_price
        charges = float(_fill_costs(notional, "buy", fee_rate, policy)["fee"])
        if notional + charges <= budget + _CASH_TOLERANCE:
            break
        lots -= 1
    while True:
        next_notional = (lots + 1) * lot_unit * fill_price
        charges = float(_fill_costs(next_notional, "buy", fee_rate, policy)["fee"])
        if next_notional + charges > budget + _CASH_TOLERANCE:
            break
        lots += 1
    return lots


def classify_unfilled_reason(row: Mapping[str, Any] | None) -> str:
    """Classify why a required symbol cannot match at today's open."""
    if row is None:
        return "missing_bar"
    status = row.get("trading_status")
    if status == "unknown":
        return "unknown_trading_status"
    if status == "suspended":
        return "confirmed_no_trade"
    if row.get("open_conflict") is not None:
        return "missing_required_open"
    if status == "partial_halt":
        halt, day = row.get("halt"), row.get("date")
        if halt_conflicts_with_volume(halt, str(day), row.get("volume")):
            return "unknown_trading_status"
        if halt_covers_session(halt, str(day)):
            return "confirmed_no_trade"
    return "missing_required_open"


def _is_late_resume_bar(row: Mapping[str, Any] | None) -> bool:
    return isinstance(row, Mapping) and row.get("trading_status") == "partial_halt"


def _bounded_fill_price(
    raw_open: float, slippage: float, limits: Mapping[str, Any] | None,
) -> float:
    price = raw_open * (1.0 + slippage)
    if limits is not None:
        price = min(limits["upper"], max(limits["lower"], price))
    return price


def _make_fill(
    day: str,
    symbol: str,
    side: str,
    quantity: float,
    raw_open: float,
    fill_price: float,
    fee: float,
    slippage_cost: float,
    cost_details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    fill = {
        "date": day,
        "symbol": symbol,
        "side": side,
        "quantity": float(quantity),
        "raw_open": float(raw_open),
        "price": float(fill_price),
        "price_basis": "unadjusted_open",
        "notional": float(quantity * raw_open),
        "fee": float(fee),
        "slippage": float(slippage_cost),
    }
    if cost_details is not None:
        fill.update(cost_details)
    return fill


def match_open_lot_day(
    day: str,
    signal: Mapping[str, Any],
    weights: Mapping[str, float],
    open_prices: Mapping[str, float | None],
    raw_bars: Mapping[tuple[str, str], Mapping[str, Any]],
    cash: float,
    shares: Mapping[str, float],
    fee_rate: float,
    slippage_rate: float,
    *,
    lot_sizes: Mapping[str, int] | None = None,
    symbol_order: Sequence[str] = ETF_SYMBOLS,
    fixed_amounts: Mapping[str, float] | None = None,
    cost_policy: Mapping[str, Any] | None = None,
    stock_lots: StockLots | None = None,
    purpose_orders: Mapping[str, Mapping[str, Any]] | None = None,
    sale_withholding: Callable[[dict, Sequence[dict]], float] | None = None,
    order_scope: Sequence[str] | None = None,
    personal_history: bool = False,
    opening_marks: Mapping[str, float] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], float, dict[str, float], dict[str, float]]:
    """Match target weights or amount instructions at actual open with whole-lot rounding.

    Sells execute first in ``symbol_order``; only realized net sell proceeds add to
    available cash. When any held symbol lacks an executable open, portfolio open
    equity is unknown: explicit full exits (``w_s == 0``) and explicit fixed-amount
    instructions still execute, while weight-dependent orders are unfilled with
    ``equity_basis_unknown``. A stock sale can consume only its own purpose's
    acquisition lots. Remaining buy demands are scaled proportionally if
    they exceed available cash, then floored to whole lots without overspending.
    """
    ordered_symbols = tuple(symbol_order)
    lots_map = normalize_lot_sizes(lot_sizes, symbols=ordered_symbols)
    selected_cost_policy = _cost_policy_for_day(
        normalize_trading_cost_policy(cost_policy) if cost_policy is not None else None,
        day,
    )
    fixed_map = {
        symbol: float(amount)
        for symbol, amount in (fixed_amounts or {}).items()
        if amount is not None and float(amount) > _EPSILON
    }
    new_shares = {symbol: float(shares.get(symbol, 0.0)) for symbol in ordered_symbols}
    purpose_orders = purpose_orders or {}
    if purpose_orders and stock_lots is None:
        raise ValueError("purpose_orders require a stock lot account.")
    purposes = {symbol: purpose_orders.get(symbol, {}).get("purpose", "core") for symbol in ordered_symbols}
    current_cash = float(cash)
    starting_cash = current_cash

    required = [
        symbol
        for symbol in ordered_symbols
        if symbol in purpose_orders
    ] if purpose_orders else [
        symbol
        for symbol in ordered_symbols
        if weights.get(symbol, 0.0) > _EPSILON or new_shares[symbol] > _EPSILON or symbol in fixed_map
    ]
    if order_scope is not None:
        scope = set(order_scope)
        if not scope <= set(ordered_symbols):
            raise ValueError("Order scope includes unknown stocks.")
        required = [symbol for symbol in required if symbol in scope]
    equity_prices = {symbol: open_prices.get(symbol) for symbol in ordered_symbols}
    for symbol, price in (opening_marks or {}).items():
        if symbol not in equity_prices or not math.isfinite(price) or price <= 0.0:
            raise ValueError("Invalid valuation-only opening mark.")
        if equity_prices[symbol] is None:
            equity_prices[symbol] = price
    unfilled_reasons: dict[str, str] = {
        symbol: ((raw_bars.get((day, symbol)) or {})["personal_open_feature_gap"][0]
                 if order_scope is not None and (raw_bars.get((day, symbol)) or {}).get("personal_open_feature_gap")
                 else "opening_price_reference_after_cutoff"
                 if personal_history and (raw_bars.get((day, symbol)) or {}).get("personal_open_reference_late")
                 else classify_unfilled_reason(raw_bars.get((day, symbol))))
        for symbol in required
        if open_prices.get(symbol) is None
    }
    equity_unknown = any(
        new_shares[symbol] > _EPSILON and equity_prices.get(symbol) is None
        for symbol in ordered_symbols
    )

    open_equity: float | None = None
    if not equity_unknown:
        open_equity = current_cash + math.fsum(
            new_shares[symbol] * float(equity_prices[symbol])
            for symbol in ordered_symbols
            if new_shares[symbol] > _EPSILON and equity_prices.get(symbol) is not None
        )

    sell_quantities: dict[str, float] = {}
    buy_demands: dict[str, float] = {}
    target_amounts: dict[str, float] = {}
    target_sides: dict[str, str] = {}
    requested_sells: dict[str, float] = {}
    for symbol in ordered_symbols:
        if symbol not in required:
            continue
        open_price = open_prices.get(symbol)
        if purpose_orders:
            order = purpose_orders[symbol]
            amount = target_amounts[symbol] = order["amount"]
            side = target_sides[symbol] = order["side"]
            if open_price is not None:
                if side == "buy":
                    buy_demands[symbol] = amount
                else:
                    requested_sells[symbol] = amount / open_price
                    sell_quantities[symbol] = (
                        math.floor((requested_sells[symbol] + _EPSILON) / lots_map[symbol])
                        * lots_map[symbol]
                    )
            continue
        if open_price is None:
            if symbol in fixed_map:
                target_amounts[symbol] = fixed_map[symbol]
                target_sides[symbol] = "buy"
            elif weights.get(symbol, 0.0) <= _EPSILON and new_shares[symbol] > _EPSILON:
                target_sides[symbol] = "sell"
            elif (
                weights.get(symbol, 0.0) > _EPSILON
                and not equity_unknown
                and open_equity is not None
            ):
                target_amounts[symbol] = open_equity * float(weights[symbol])
                target_sides[symbol] = "buy"
            continue
        held_qty = new_shares[symbol]
        if symbol in fixed_map:
            buy_demands[symbol] = fixed_map[symbol]
            target_amounts[symbol] = fixed_map[symbol]
            target_sides[symbol] = "buy"
            continue
        weight = float(weights.get(symbol, 0.0))
        if weight <= _EPSILON:
            if held_qty > _EPSILON:
                sell_quantities[symbol] = held_qty
                target_amounts[symbol] = held_qty * float(open_price)
                target_sides[symbol] = "sell"
                if stock_lots is not None:
                    requested_sells[symbol] = held_qty
            continue
        if equity_unknown or open_equity is None:
            unfilled_reasons.setdefault(symbol, "equity_basis_unknown")
            continue
        target_value = open_equity * weight
        current_value = held_qty * float(open_price)
        delta = target_value - current_value
        if delta < -_EPSILON:
            lot_unit = lots_map[symbol]
            lots_to_sell = math.floor((abs(delta) / float(open_price) + _EPSILON) / lot_unit)
            sell_qty = min(held_qty, float(lots_to_sell * lot_unit))
            if sell_qty > _EPSILON or stock_lots is not None:
                sell_quantities[symbol] = sell_qty
                target_amounts[symbol] = abs(delta)
                target_sides[symbol] = "sell"
                if stock_lots is not None:
                    requested_sells[symbol] = abs(delta) / float(open_price)
        elif delta > _EPSILON:
            buy_demands[symbol] = delta
            target_amounts[symbol] = delta
            target_sides[symbol] = "buy"

    sell_targets = dict(sell_quantities)
    price_limits: dict[str, Mapping[str, Any]] = {}
    availability: dict[str, tuple[float, float, float]] = {}
    limit_blocked: set[str] = set()
    if stock_lots is not None:
        for symbol in required:
            availability[symbol] = stock_lots.sale_availability(symbol, purposes[symbol], day)
            row = raw_bars.get((day, symbol))
            if row is not None and "price_limits" in row:
                price_limits[symbol] = row["price_limits"]
        for symbol, requested in requested_sells.items():
            available, locked, unknown = availability[symbol]
            lot_unit = lots_map[symbol]
            rounded = math.floor((requested + _EPSILON) / lot_unit) * lot_unit
            if requested + _EPSILON >= available:
                # The odd remainder may leave only with the entire sellable balance.
                sell_targets[symbol] = max(rounded, available)
                sell_quantities[symbol] = available
            else:
                sell_targets[symbol] = sell_quantities[symbol] = rounded
            if requested > available + _EPSILON:
                if requested > available + locked + unknown + _EPSILON:
                    unfilled_reasons[symbol] = "purpose_quantity_limit"
                elif requested > available + locked + _EPSILON:
                    unfilled_reasons[symbol] = "opening_acquisition_date_unverified"
                else:
                    unfilled_reasons[symbol] = "t_plus_one_quantity_limit"
            elif sell_quantities[symbol] + _EPSILON < requested:
                unfilled_reasons.setdefault(symbol, "lot_rounding_residual")
        for symbol, limits in price_limits.items():
            opening = open_prices.get(symbol)
            if opening is None:
                continue
            side = target_sides.get(symbol)
            if side == "buy" and opening == limits["upper"]:
                unfilled_reasons[symbol] = "limit_up_queue_unproven"
                limit_blocked.add(symbol)
            elif side == "sell" and opening == limits["lower"]:
                unfilled_reasons[symbol] = "limit_down_queue_unproven"
                limit_blocked.add(symbol)

    day_fills: list[dict[str, Any]] = []
    costs = {"notional": 0.0, "fees": 0.0, "slippage": 0.0}
    if selected_cost_policy is not None:
        costs.update({"commission": 0.0, "tax": 0.0, "transfer_fee": 0.0})
    late_resume_sell_symbols: list[str] = []
    funded_buy_symbols: list[str] = []

    for symbol in ordered_symbols:
        sell_qty = sell_quantities.get(symbol, 0.0)
        if sell_qty <= _EPSILON or symbol in limit_blocked:
            continue
        raw_open = float(open_prices[symbol])  # type: ignore[arg-type]
        fill_price = _bounded_fill_price(raw_open, -slippage_rate, price_limits.get(symbol))
        notional = sell_qty * raw_open
        cost_details = _fill_costs(
            sell_qty * fill_price, "sell", fee_rate, selected_cost_policy,
        )
        fee = float(cost_details["fee"])
        slippage_cost = sell_qty * (raw_open - fill_price)
        current_cash += sell_qty * fill_price - fee
        new_shares[symbol] -= sell_qty
        if abs(new_shares[symbol]) <= _EPSILON:
            new_shares[symbol] = 0.0
        day_fills.append(
            _make_fill(
                day, symbol, "sell", sell_qty, raw_open, fill_price, fee,
                slippage_cost, cost_details if selected_cost_policy is not None else None,
            )
        )
        if sale_withholding is not None and stock_lots is not None:
            fill = day_fills[-1]
            stock_lots.record(fill, purposes[symbol])
            withheld = sale_withholding(fill, stock_lots.evidence()["acquisition_lots"][symbol])
            fill["dividend_tax_withheld"] = withheld
            current_cash -= withheld
        costs["notional"] += notional
        costs["fees"] += fee
        costs["slippage"] += slippage_cost
        if selected_cost_policy is not None:
            for field in ("commission", "tax", "transfer_fee"):
                costs[field] += float(cost_details[field])
        if _is_late_resume_bar(raw_bars.get((day, symbol))):
            late_resume_sell_symbols.append(symbol)

    available_cash = max(0.0, current_cash)
    total_demand = math.fsum(demand for symbol, demand in buy_demands.items() if symbol not in limit_blocked)
    allocation_scaled = total_demand > available_cash + _CASH_TOLERANCE
    scale = (
        available_cash / total_demand
        if allocation_scaled and total_demand > 0
        else 1.0
    )

    lot_rounding_residual = 0.0
    total_buy_cost = 0.0
    target_lots: dict[str, int] = {}
    for symbol in ordered_symbols:
        demand = buy_demands.get(symbol, 0.0)
        if demand <= _EPSILON:
            continue
        raw_open = float(open_prices[symbol])  # type: ignore[arg-type]
        lot_unit = lots_map[symbol]
        fill_price = _bounded_fill_price(raw_open, slippage_rate, price_limits.get(symbol))
        target_lots[symbol] = _affordable_lots(
            demand, lot_unit, fill_price, fee_rate, selected_cost_policy,
        )
        if symbol in limit_blocked:
            continue
        allocated = demand * scale
        lots = _affordable_lots(
            min(allocated, current_cash), lot_unit, fill_price, fee_rate,
            selected_cost_policy,
        )
        actual_notional = lots * lot_unit * fill_price
        actual_fee = float(
            _fill_costs(actual_notional, "buy", fee_rate, selected_cost_policy)["fee"]
        )
        actual_cost = actual_notional + actual_fee
        lot_rounding_residual += max(0.0, demand - actual_cost)
        if lots <= 0:
            continue
        buy_qty = float(lots * lot_unit)
        notional = buy_qty * raw_open
        cost_details = _fill_costs(
            buy_qty * fill_price, "buy", fee_rate, selected_cost_policy,
        )
        fee = float(cost_details["fee"])
        slippage_cost = buy_qty * (fill_price - raw_open)
        debit = buy_qty * fill_price + fee
        current_cash -= debit
        total_buy_cost += debit
        new_shares[symbol] += buy_qty
        day_fills.append(
            _make_fill(
                day, symbol, "buy", buy_qty, raw_open, fill_price, fee,
                slippage_cost, cost_details if selected_cost_policy is not None else None,
            )
        )
        costs["notional"] += notional
        costs["fees"] += fee
        costs["slippage"] += slippage_cost
        if selected_cost_policy is not None:
            for field in ("commission", "tax", "transfer_fee"):
                costs[field] += float(cost_details[field])
        funded_buy_symbols.append(symbol)

    if -_CASH_TOLERANCE < current_cash < 0.0:
        current_cash = 0.0

    if stock_lots is not None:
        for fill in day_fills:
            if "acquisition_lots" not in fill:
                stock_lots.record(fill, purposes[fill["symbol"]])
        stock_lots.check_balances(new_shares)
    fills_by_symbol = {fill["symbol"]: fill for fill in day_fills}
    traded = set(fills_by_symbol)
    lot_orders: list[dict[str, Any]] = []
    unfilled: list[dict[str, Any]] = []
    for symbol in required:
        lot_unit = lots_map[symbol]
        open_price = open_prices.get(symbol)
        planned_side = target_sides.get(symbol)
        if open_price is None:
            if planned_side == "sell" and symbol not in purpose_orders:
                target_quantity = float(new_shares[symbol])
                executable_lots = target_quantity / lot_unit
            else:
                target_quantity = None
                executable_lots = None
            target_amount = target_amounts.get(symbol)
        elif symbol in target_lots:
            executable_lots = target_lots[symbol]
            target_quantity = float(executable_lots * lot_unit)
            target_amount = target_amounts.get(symbol)
        elif symbol in sell_targets:
            target_quantity = float(sell_targets[symbol])
            executable_lots = target_quantity / lot_unit
            target_amount = target_amounts.get(symbol)
        elif symbol in unfilled_reasons:
            target_quantity = None
            executable_lots = None
            target_amount = target_amounts.get(symbol)
        else:
            target_quantity = 0.0
            executable_lots = 0
            target_amount = 0.0

        fill = fills_by_symbol.get(symbol)
        actual_quantity = float(fill["quantity"]) if fill is not None else 0.0
        actual_lots = actual_quantity / lot_unit
        shortfall_lots = (
            max(0.0, float(executable_lots) - actual_lots)
            if executable_lots is not None
            else None
        )
        reason = unfilled_reasons.get(symbol)
        if symbol not in limit_blocked and shortfall_lots is not None and shortfall_lots > _EPSILON:
            reason = "cash_constrained" if planned_side == "buy" else reason
        if stock_lots is not None and symbol in target_lots and not target_lots[symbol] and reason is None:
            reason = "lot_rounding_residual"
        order_status = (
            "unfilled"
            if reason is not None
            else "filled"
            if actual_quantity > _EPSILON
            else "no_trade_required"
        )
        order = {
            "symbol": symbol,
            "side": planned_side,
            "target_amount": target_amount,
            "allocated_amount": (
                float(buy_demands[symbol] * (0.0 if symbol in limit_blocked else scale))
                if symbol in buy_demands
                else target_amount
            ),
            "target_executable_quantity": target_quantity,
            "target_executable_lots": executable_lots,
            "actual_filled_quantity": actual_quantity,
            "actual_filled_lots": actual_lots,
            "shortfall_lots": shortfall_lots,
            "reason": reason,
            "status": order_status,
        }
        if stock_lots is not None:
            available, locked, unknown = availability[symbol]
            sellable_after, locked_after, unknown_after = stock_lots.sale_availability(symbol, purposes[symbol], day)
            row = raw_bars.get((day, symbol)) or {}
            price_evidence = {
                "raw_open": open_price,
                "price_basis": "unadjusted_open" if open_price is not None else None,
                "trading_status": row.get("trading_status"),
                "availability_evidence": row.get("open_availability_evidence", row.get("availability_evidence")),
                "price_limits": dict(price_limits[symbol]) if symbol in price_limits else None,
            }
            if isinstance(row.get("open_source"), Mapping):
                price_evidence["open_source"] = dict(row["open_source"])
            if row.get("status_evidence_id") is not None:
                price_evidence["status_evidence_id"] = row["status_evidence_id"]
            requested = requested_sells.get(symbol) if planned_side == "sell" else target_quantity
            matched_amount = actual_quantity * (open_price or 0.0)
            if planned_side == "buy" and fill is not None:
                matched_amount = actual_quantity * fill["price"] + fill["fee"]
            remainder = max(0.0, target_amount - matched_amount) if target_amount is not None else None
            has_remainder = remainder is not None and remainder > _CASH_TOLERANCE
            order.update(
                position_purpose=purposes[symbol],
                price_evidence=price_evidence,
                sellable_quantity_before=available,
                t_plus_one_locked_quantity_before=locked,
                sellable_quantity_after=sellable_after,
                t_plus_one_locked_quantity_after=locked_after,
                requested_quantity=requested,
                unfilled_quantity=max(0.0, requested - actual_quantity) if requested is not None else None,
                unfilled_amount=remainder,
                remainder_reason=reason or ("lot_rounding_residual" if has_remainder else None),
            )
            if unknown or unknown_after:
                order.update(
                    unverified_acquisition_quantity_before=unknown,
                    unverified_acquisition_quantity_after=unknown_after,
                )
            if selected_cost_policy is not None:
                order.update(
                    cost_policy_id=selected_cost_policy["policy_id"],
                    cost_policy_effective_from=selected_cost_policy["effective_from"],
                )
            if actual_quantity > _EPSILON and (reason is not None or has_remainder):
                order["status"] = "partially_filled"
        lot_orders.append(order)
        if reason is not None:
            unfilled.append(
                {
                    "symbol": symbol,
                    "reason": reason,
                    "target_executable_lots": executable_lots,
                    "actual_filled_lots": actual_lots,
                    "shortfall_lots": shortfall_lots,
                }
            )

    cash_constrained = any(
        order["reason"] == "cash_constrained" for order in lot_orders
    )
    if order_scope is not None:
        for symbol in signal.get("blocked_target_symbols", []):
            if symbol in ordered_symbols and symbol not in order_scope:
                unfilled.append({"symbol": symbol, "reason": "excluded_at_decision",
                                 "target_executable_lots": None, "actual_filled_lots": 0.0,
                                 "shortfall_lots": None})
    if order_scope is not None:
        for symbol in signal.get("weight_blocked_symbols", []):
            if symbol in ordered_symbols and symbol not in order_scope:
                unfilled.append({"symbol": symbol, "reason": "weight_basis_unknown",
                                 "target_executable_lots": None, "actual_filled_lots": 0.0,
                                 "shortfall_lots": None})
    batch_complete = not unfilled
    amount_order_partial = bool(purpose_orders) and any(
        order["status"] == "partially_filled" for order in lot_orders
    )
    if cash_constrained:
        residual_reason: str | None = "cash_constrained"
    elif lot_rounding_residual > _EPSILON:
        residual_reason = "lot_rounding_residual"
    else:
        residual_reason = None

    sell_funded_buy = bool(
        late_resume_sell_symbols
        and funded_buy_symbols
        and total_buy_cost > max(0.0, starting_cash) + _CASH_TOLERANCE
    )
    assumptions = {
        "late_resume_sell_funds_same_day_buy": True,
        "triggered": sell_funded_buy,
        "late_resume_sell_symbols": late_resume_sell_symbols,
        "funded_buy_symbols": funded_buy_symbols if sell_funded_buy else [],
    }
    attempt = {
        **({"order_scope": list(order_scope), "valuation_only_opening_marks": dict(opening_marks or {})}
           if order_scope is not None else {}),
        "signal_date": signal.get("date", day),
        "date": day,
        "purpose": signal.get("purpose", "rebalance"),
        "cycle": signal.get("cycle", str(signal.get("date", day))[:7]),
        "attempts": 1,
        "status": (
            "filled"
            if batch_complete and not amount_order_partial
            else "partially_filled"
            if day_fills
            else "not_filled"
        ),
        "filled_symbols": [symbol for symbol in ordered_symbols if symbol in traded],
        "unfilled": unfilled,
        "lot_orders": lot_orders,
        "basket_complete": batch_complete,
        "batch_complete": batch_complete,
        "zero_trade_satisfied": bool(batch_complete and not day_fills),
        "cash_constrained": cash_constrained,
        "lot_rounding_residual": float(lot_rounding_residual),
        "residual_reason": residual_reason,
        "daily_simulation_assumptions": assumptions,
    }
    if stock_lots is not None:
        attempt["stock_execution"] = stock_execution_policy()
    return attempt, day_fills, current_cash, new_shares, costs


__all__ = [
    "ACTUAL_OPEN_LOT_RULES",
    "DEFAULT_LOT_SIZE",
    "classify_unfilled_reason",
    "match_open_lot_day",
    "normalize_lot_sizes",
    "normalize_trading_cost_policy",
]
