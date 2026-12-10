"""Operator-only Shadow accounting projections; no ledger or broker dependencies."""

from collections.abc import Mapping, Sequence
from dataclasses import InitVar, dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Literal

from .decision import Side
from .release import ReleaseLifecycleStatus
from .schema import FrozenJson, JsonContract, frozen_object, number, session, text

type Provenance = Literal["synthetic", "replay", "real"]
type CommittedStatus = Literal["committed", "committed_with_anomalies"]
type RunStatus = Literal[
    "ended", "retired", "paused", "blocked", "not_started", "committed", "committed_with_anomalies",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class ShadowStatusEvidence:
    """Facts resolved by a trusted producer at the operator cutoff."""

    ended: bool = False
    lifecycle: ReleaseLifecycleStatus | None = None
    blocked: bool = False
    committed_status: CommittedStatus | None = None

    def __post_init__(self) -> None:
        if type(self.ended) is not bool or type(self.blocked) is not bool:
            raise ValueError("ended and blocked must be booleans")
        if self.lifecycle not in (None, "approved_tracking", "paused", "retired"):
            raise ValueError("Unsupported release lifecycle status")
        if self.committed_status not in (None, "committed", "committed_with_anomalies"):
            raise ValueError("Unsupported committed_status")

    def resolve(self) -> RunStatus:
        if self.ended:
            return "ended"
        if self.lifecycle == "retired":
            return "retired"
        if self.lifecycle == "paused":
            return "paused"
        if self.blocked:
            return "blocked"
        return self.committed_status or "not_started"


def _timestamp(value: str, name: str) -> datetime:
    stamp = datetime.fromisoformat(text(value, name))
    if stamp.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return stamp


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingOrder(JsonContract):
    order_id: str
    symbol: str
    signal_date: str
    execution_date: str
    submitted_at: str
    deadline: str
    side: Side | None = None
    quantity: float | None = None
    target_weight: float | None = None
    order_sizing_mode: str | None = None
    fixed_amount: float | None = None
    purpose_order: Mapping[str, FrozenJson] | None = None

    def __post_init__(self) -> None:
        text(self.order_id, "order_id")
        text(self.symbol, "symbol")
        if session(self.signal_date, "signal_date") >= session(self.execution_date, "execution_date"):
            raise ValueError("execution_date must follow signal_date")
        if _timestamp(self.submitted_at, "submitted_at") >= _timestamp(self.deadline, "deadline"):
            raise ValueError("submitted_at must precede the deadline")
        if self.side not in (None, "buy", "sell"):
            raise ValueError("Pending order side must be buy, sell, or null")
        if self.quantity is not None and number(self.quantity, "quantity") <= 0:
            raise ValueError("Pending quantity must be positive")
        if self.target_weight is not None and not 0 <= number(self.target_weight, "target_weight") <= 1:
            raise ValueError("target_weight must be within [0, 1]")
        if self.fixed_amount is not None and number(self.fixed_amount, "fixed_amount") < 0:
            raise ValueError("fixed_amount must be nonnegative")
        if self.order_sizing_mode is not None:
            text(self.order_sizing_mode, "order_sizing_mode")
        if self.purpose_order is not None:
            object.__setattr__(self, "purpose_order", frozen_object(self.purpose_order, "purpose_order"))


@dataclass(frozen=True, slots=True, kw_only=True)
class ShadowPosition(JsonContract):
    quantity: float
    close: float | None
    market_value: float | None
    valuation_price: float | None = None
    valuation_basis: str | None = None

    def __post_init__(self) -> None:
        if number(self.quantity, "quantity") < 0:
            raise ValueError("Position quantity must be nonnegative")
        for name in ("close", "valuation_price"):
            value = getattr(self, name)
            if value is not None and number(value, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.market_value is not None and number(self.market_value, "market_value") < 0:
            raise ValueError("market_value must be nonnegative")
        if self.valuation_basis is not None:
            text(self.valuation_basis, "valuation_basis")


@dataclass(frozen=True, slots=True, kw_only=True)
class ShadowFill(JsonContract):
    date: str
    order_id: str
    symbol: str
    side: Side
    quantity: float
    raw_open: float
    price: float
    fee: float
    slippage: float
    price_basis: str | None = None
    open_evidence: Mapping[str, FrozenJson] | None = None
    audit_details: Mapping[str, FrozenJson] = field(default_factory=dict)

    def __post_init__(self) -> None:
        session(self.date, "date")
        text(self.order_id, "order_id")
        text(self.symbol, "symbol")
        if self.side not in ("buy", "sell"):
            raise ValueError("Fill side must be buy or sell")
        for name in ("quantity", "raw_open", "price"):
            if number(getattr(self, name), name) <= 0:
                raise ValueError(f"{name} must be positive")
        number(self.fee, "fee")
        number(self.slippage, "slippage")
        if self.price_basis is not None:
            text(self.price_basis, "price_basis")
        if self.open_evidence is not None:
            object.__setattr__(self, "open_evidence", frozen_object(self.open_evidence, "open_evidence"))
        object.__setattr__(self, "audit_details", frozen_object(self.audit_details, "audit_details"))


@dataclass(frozen=True, slots=True, kw_only=True)
class ShadowAlert(JsonContract):
    source: str
    session: str | None
    code: str
    category: str
    message: str | None = None
    observed_at: str | None = None
    next_action: str | None = None
    order_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("source", "code", "category"):
            text(getattr(self, name), name)
        for name in ("message", "next_action", "order_id"):
            value = getattr(self, name)
            if value is not None:
                text(value, name)
        if self.session is not None:
            session(self.session, "session")
        if self.observed_at is not None:
            _timestamp(self.observed_at, "observed_at")


def _records[T](rows: Sequence[T], model: type[T], name: str) -> tuple[T, ...]:
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise ValueError(f"{name} must be a sequence of {model.__name__}")
    items = tuple(rows)
    if not all(isinstance(item, model) for item in items):
        raise ValueError(f"{name} must be a sequence of {model.__name__}")
    return items


@dataclass(frozen=True, slots=True, kw_only=True)
class ShadowResult(JsonContract):
    """Only verified committed accounting belongs here; missing values remain null."""

    strategy_id: str
    release_id: str
    scope: Provenance
    data_kind: Provenance
    as_of_session: str | None
    status_evidence: InitVar[ShadowStatusEvidence]
    cash: float | None = None
    positions: Mapping[str, ShadowPosition] | None = None
    pending_orders: Sequence[PendingOrder] | None = None
    fills: Sequence[ShadowFill] | None = None
    nav: float | None = None
    flow_adjusted_return: float | None = None
    drawdown: float | None = None
    run_status: RunStatus = field(init=False)
    alerts: Sequence[ShadowAlert] = ()

    def __post_init__(self, status_evidence: ShadowStatusEvidence) -> None:
        text(self.strategy_id, "strategy_id")
        text(self.release_id, "release_id")
        for name in ("scope", "data_kind"):
            if getattr(self, name) not in ("synthetic", "replay", "real"):
                raise ValueError(f"{name} must be synthetic, replay, or real")
        if not isinstance(status_evidence, ShadowStatusEvidence):
            raise ValueError("status_evidence must be ShadowStatusEvidence")
        if (self.as_of_session is None) != (status_evidence.committed_status is None):
            raise ValueError("as_of_session and committed_status must be present or absent together")
        fields = ("cash", "positions", "pending_orders", "fills", "nav", "flow_adjusted_return", "drawdown")
        if self.as_of_session is None:
            if any(getattr(self, name) is not None for name in fields):
                raise ValueError("Accounting requires a committed session")
        else:
            session(self.as_of_session, "as_of_session")
        for name in ("cash", "nav", "flow_adjusted_return", "drawdown"):
            value = getattr(self, name)
            if value is not None:
                number(value, name)
        if self.drawdown is not None and self.drawdown > 0:
            raise ValueError("drawdown must be nonpositive")
        if self.positions is not None:
            if not isinstance(self.positions, Mapping) or not all(
                isinstance(value, ShadowPosition) for value in self.positions.values()
            ):
                raise ValueError("positions must map symbols to ShadowPosition")
            object.__setattr__(self, "positions", MappingProxyType({
                text(symbol, "position symbol"): value for symbol, value in self.positions.items()
            }))
        if self.pending_orders is not None:
            orders = _records(self.pending_orders, PendingOrder, "pending_orders")
            if any(order.signal_date != self.as_of_session for order in orders):
                raise ValueError("Pending orders must be from the committed session")
            object.__setattr__(self, "pending_orders", orders)
        if self.fills is not None:
            fills = _records(self.fills, ShadowFill, "fills")
            if any(fill.date != self.as_of_session for fill in fills):
                raise ValueError("Fills must be from the committed session")
            object.__setattr__(self, "fills", fills)
        object.__setattr__(self, "alerts", _records(self.alerts, ShadowAlert, "alerts"))
        object.__setattr__(self, "run_status", status_evidence.resolve())
