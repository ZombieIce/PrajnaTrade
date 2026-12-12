"""The pure strategy entrypoint and share-free V1 allocation vocabulary."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal, Protocol, TypedDict

from .schema import (
    FrozenJson,
    JsonContract,
    JsonValue,
    freeze_json,
    frozen_object,
    json_value,
    number,
    session,
    text,
)

type Purpose = Literal["monthly", "risk_control", "rebalance", "initial"]
type Side = Literal["buy", "sell"]
PURPOSES = {"monthly", "risk_control", "rebalance", "initial"}


def _amounts(
    value: Mapping[str, float], name: str, *, allow_cash: bool = True, signed: bool = False
) -> Mapping[str, float]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    amounts = {text(symbol, "symbol"): number(amount, name) for symbol, amount in value.items()}
    if (not allow_cash and "CASH" in amounts) or (
        not signed and any(amount < 0 for amount in amounts.values())
    ):
        raise ValueError(f"{name} has an invalid amount or symbol")
    return MappingProxyType(amounts)


@dataclass(frozen=True, slots=True, kw_only=True)
class DecisionContext(JsonContract):
    signal_date: str
    cash: float
    shares: Mapping[str, float]
    equity: float | None
    month_session: int
    week_start: bool
    rebalance_anchor_date: str | None
    previous_order_attempted: Mapping[str, FrozenJson] | None
    last_filled_target: Mapping[str, float] | None
    last_monthly_filled_target: Mapping[str, float] | None
    prior_close_weights: Mapping[str, float] | None
    history_windows: Mapping[str, Sequence[str]] = field(default_factory=dict)
    warmup_windows: Mapping[str, FrozenJson] = field(default_factory=dict)
    calendar_cursors: Mapping[str, FrozenJson] = field(default_factory=dict)
    deferred_monthly: bool = False
    monthly_deferral: Mapping[str, FrozenJson] | None = None

    def __post_init__(self) -> None:
        session(self.signal_date, "signal_date")
        if self.rebalance_anchor_date is not None and (
            session(self.rebalance_anchor_date, "rebalance_anchor_date") > self.signal_date
        ):
            raise ValueError("rebalance_anchor_date cannot follow signal_date")
        if type(self.week_start) is not bool:
            raise ValueError("week_start must be a boolean")
        if type(self.month_session) is not int or self.month_session < 1:
            raise ValueError("month_session must be a positive integer")
        if type(self.deferred_monthly) is not bool or self.deferred_monthly != (
            self.monthly_deferral is not None
        ):
            raise ValueError("deferred_monthly must agree with monthly_deferral")
        number(self.cash, "cash")
        if self.equity is not None:
            number(self.equity, "equity")
        for name in ("shares", "last_filled_target", "last_monthly_filled_target", "prior_close_weights"):
            value = getattr(self, name)
            if value is not None or name == "shares":
                object.__setattr__(
                    self, name, _amounts(value, name, signed=name == "prior_close_weights")
                )
        for name in ("previous_order_attempted", "monthly_deferral"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, frozen_object(value, name))
        for name in ("warmup_windows", "calendar_cursors"):
            object.__setattr__(self, name, frozen_object(getattr(self, name), name))
        if not isinstance(self.history_windows, Mapping):
            raise ValueError("history_windows must be a mapping")
        windows = {}
        for name, values in self.history_windows.items():
            if isinstance(values, str) or not isinstance(values, Sequence):
                raise ValueError("history windows must contain trading-session sequences")
            dates = tuple(session(value, name) for value in values)
            if dates != tuple(sorted(set(dates))) or any(day > self.signal_date for day in dates):
                raise ValueError("history windows must be ordered and cutoff-bound")
            windows[text(name, "history window")] = dates
        object.__setattr__(self, "history_windows", MappingProxyType(windows))


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetAllocationIntent:
    """Hold, portfolio targets, or amount-based purpose orders (never shares)."""

    weights: Mapping[str, float] | None = None
    purpose: Purpose = "rebalance"
    cycle: str | None = None
    fixed_amounts: Mapping[str, float] | None = None
    purpose_orders: Mapping[str, FrozenJson] | None = None
    target_amounts: Mapping[str, float] | None = None
    clear: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.purpose, str) or self.purpose not in PURPOSES or (
            self.cycle is not None and not isinstance(self.cycle, str)
        ):
            raise ValueError("Invalid allocation purpose or cycle")
        if type(self.clear) is not bool:
            raise ValueError("clear must be a boolean")
        if self.target_amounts is not None or self.clear:
            if any(item is not None for item in (self.weights, self.fixed_amounts, self.purpose_orders)):
                raise ValueError("Amount targets and clear are independent allocation instructions")
            if self.clear:
                if self.target_amounts is not None:
                    raise ValueError("Cannot combine clear with amount targets")
                # A full exit has the existing canonical cash-only representation.
                object.__setattr__(self, "weights", MappingProxyType({"CASH": 1.0}))
                return
            amounts = _amounts(self.target_amounts, "target_amounts", allow_cash=False)
            if not amounts:
                raise ValueError("target_amounts must name at least one asset")
            object.__setattr__(self, "target_amounts", amounts)
            return
        if self.purpose_orders is not None:
            if (
                self.weights is not None or self.fixed_amounts is not None
                or self.purpose != "rebalance" or self.cycle is not None
            ):
                raise ValueError("purpose_orders cannot be combined with allocation fields")
            orders = frozen_object(self.purpose_orders, "purpose_orders")
            if not orders or "CASH" in orders:
                raise ValueError("purpose_orders require at least one asset order")
            for symbol, order in orders.items():
                text(symbol, "symbol")
                if not isinstance(order, Mapping) or set(order) != {"purpose", "side", "amount"}:
                    raise ValueError("A purpose order requires purpose, side and amount")
                if order["purpose"] not in ("core", "swing") or order["side"] not in ("buy", "sell"):
                    raise ValueError("A purpose order requires core or swing and buy or sell")
                if number(order["amount"], "purchase or sale amount") <= 0:
                    raise ValueError("A purpose order amount must be positive")
            object.__setattr__(self, "purpose_orders", orders)
        elif self.weights is not None:
            weights = _amounts(self.weights, "weights")
            if any(weight > 1 for weight in weights.values()) or not math.isclose(
                sum(weights.values()), 1.0, rel_tol=0, abs_tol=1e-8
            ):
                raise ValueError("Asset and CASH weights must sum to 1 and be within [0, 1]")
            object.__setattr__(self, "weights", weights)
            if self.fixed_amounts is not None:
                fixed = _amounts(self.fixed_amounts, "fixed_amounts", allow_cash=False)
                object.__setattr__(
                    self, "fixed_amounts",
                    MappingProxyType({key: value for key, value in fixed.items() if value}) or None,
                )
        elif self.fixed_amounts is not None or self.cycle is not None or self.purpose != "rebalance":
            raise ValueError("A hold has no allocation fields")

    @property
    def assets(self) -> set[str]:
        """Every explicit asset reference, including zero targets and reductions."""
        return (
            (set(self.weights or {}) - {"CASH"}) | set(self.fixed_amounts or {})
            | set(self.target_amounts or {}) | set(self.purpose_orders or {})
        )

    @classmethod
    def from_legacy(
        cls, output: object, *, signal_date: str, symbols: Sequence[str]
    ) -> "TargetAllocationIntent":
        session(signal_date, "signal_date")
        if output is None:
            return cls()
        if not isinstance(output, Mapping):
            raise ValueError("Strategy output must be a mapping or None")
        if "target_amounts" in output:
            amounts = output["target_amounts"]
            if (set(output) - {"target_amounts", "purpose", "cycle", "plugin_state"}
                    or not isinstance(amounts, Mapping) or set(amounts) - set(symbols)):
                raise ValueError("Invalid target_amounts or assets outside the pool")
            return cls(target_amounts=amounts, purpose=output.get("purpose", "rebalance"), cycle=output.get("cycle"))
        if "purpose_orders" in output:
            orders = output["purpose_orders"]
            if set(output) - {"purpose_orders", "plugin_state"} or not isinstance(orders, Mapping):
                raise ValueError("Invalid purpose_orders output")
            if set(orders) - set(symbols):
                raise ValueError("purpose_orders contains assets outside the pool")
            return cls(purpose_orders=orders)
        if "weights" in output:
            if set(output) - {"weights", "purpose", "cycle", "fixed_amounts", "plugin_state"}:
                raise ValueError("Unknown allocation field")
            weights = output["weights"]
            if weights is None:
                return cls()
            purpose = output.get("purpose", "rebalance")
            cycle = output.get("cycle")
            fixed = output.get("fixed_amounts")
        else:
            weights, purpose, cycle, fixed = output, "rebalance", None, None
        if not isinstance(weights, Mapping) or set(weights) - {*symbols, "CASH"}:
            raise ValueError("Invalid weights or assets outside the pool")
        if fixed is not None and (not isinstance(fixed, Mapping) or set(fixed) - set(symbols)):
            raise ValueError("Invalid fixed_amounts or assets outside the pool")
        return cls(
            weights={symbol: _legacy_number(weights.get(symbol, 0.0)) for symbol in (*symbols, "CASH")},
            purpose=purpose,
            cycle=signal_date[:7] if cycle is None else cycle,
            fixed_amounts=None if fixed is None else {key: _legacy_number(value) for key, value in fixed.items()},
        )

    def to_legacy(self) -> dict[str, JsonValue] | None:
        if self.purpose_orders is not None:
            return {"purpose_orders": json_value(self.purpose_orders)}
        if self.target_amounts is not None:
            return {"target_amounts": dict(self.target_amounts), "purpose": self.purpose, "cycle": self.cycle}
        if self.weights is None:
            return None
        result: dict[str, JsonValue] = {"weights": dict(self.weights), "purpose": self.purpose}
        if self.cycle is not None:
            result["cycle"] = self.cycle
        if self.fixed_amounts is not None:
            result["fixed_amounts"] = dict(self.fixed_amounts)
        return result


def _legacy_number(value: object) -> float:
    if not isinstance(value, (int, float, str)):
        raise ValueError("Legacy allocation amounts must be numeric")
    return float(value)


type DecisionIntent = TargetAllocationIntent


class StrategyDecisionContract(Protocol):
    """Pure function: no instance state, I/O, wall clock or unseeded randomness."""

    def __call__(
        self, context: DecisionContext, strategy_state: JsonValue, params: dict[str, JsonValue], /
    ) -> tuple[DecisionIntent, JsonValue]: ...


def decide_json(
    decide: StrategyDecisionContract,
    context: DecisionContext,
    strategy_state: JsonValue,
    params: dict[str, JsonValue],
) -> tuple[JsonValue, JsonValue]:
    """Validate/copy JSON at the decision seam inside the restricted runner, not a sandbox."""
    if not isinstance(context, DecisionContext):
        raise ValueError("context must be a DecisionContext")
    clean_params = {name: json_value(value) for name, value in frozen_object(params, "params").items()}
    intent, next_state = decide(context, json_value(freeze_json(strategy_state)), clean_params)
    if not isinstance(intent, TargetAllocationIntent):
        raise ValueError("decide must return a DecisionIntent")
    return intent.to_legacy(), json_value(freeze_json(next_state))


class DecisionTransitionState(TypedDict):
    rebalance_anchor_date: str | None
    last_filled_target: dict[str, float] | None
    last_monthly_filled_target: dict[str, float] | None
    previous_order_attempted: dict[str, JsonValue] | None
    monthly_signal_cycle: str | None
    active_deferral: dict[str, JsonValue] | None
    monthly_deferrals: list[dict[str, JsonValue]]


class SettlementEvent(TypedDict):
    kind: Literal["settled"]
    attempt: dict[str, JsonValue]
    batch_ok: bool
    signal_date: str
    target_weights: dict[str, float]
    purpose: Purpose


class SessionOpenedEvent(TypedDict):
    kind: Literal["session_opened"]
    session: str


class SessionClosedEvent(TypedDict):
    kind: Literal["session_closed"]
    session: str
    next_session: str | None


class ReplayEndedEvent(TypedDict):
    kind: Literal["replay_ended"]


class MonthlyPausedEvent(TypedDict):
    kind: Literal["monthly_paused"]
    session: str
    month_session: int
    scheduled_month_session: int
    deferral_enabled: bool
    warmup_ready: bool
    deferral_reason: JsonValue


class MonthlyEmittedEvent(TypedDict):
    kind: Literal["monthly_emitted"]
    session: str
    execution_date: str


type DecisionTransitionEvent = (
    SettlementEvent | SessionOpenedEvent | SessionClosedEvent | MonthlyPausedEvent | MonthlyEmittedEvent
    | ReplayEndedEvent
)


class DecisionTransition(TypedDict):
    state: DecisionTransitionState
    deferral_fields: dict[str, JsonValue]


class DecisionStateReducer(Protocol):
    """Adapter seam for platform transitions; no in-place changes or strategy state."""

    def __call__(
        self, state: DecisionTransitionState, event: DecisionTransitionEvent, /
    ) -> DecisionTransition: ...
