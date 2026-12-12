"""Optional ML4T Discovery execution adapter."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, time
from math import isclose
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from prajna_core.contracts import DecisionContext
from prajna_core.contracts.schema import JsonValue, freeze_json, json_value, number, session
from prajna_core.market.decision_state import initial_transition_state, reduce_decision_state

from .decision_runtime import (
    AuthorizedHistory,
    DailyHistory,
    Decision,
    DecisionRuntime,
    RuntimeReplay,
)

if TYPE_CHECKING:
    import polars as pl
    from ml4t.backtest.broker import Broker
    from ml4t.backtest.types import Order

_SHANGHAI = ZoneInfo("Asia/Shanghai")


class UnsupportedML4TIntent(ValueError):
    """An intent or policy has no faithful ML4T translation."""


class ML4TBacktestAdapter(DecisionRuntime):
    """Bridge contract decisions to ML4T's daily next-open replay."""

    def decide(
        self, context: DecisionContext, strategy_state: JsonValue, *,
        history: AuthorizedHistory | None = None,
    ) -> Decision:
        if context.deferred_monthly:
            raise UnsupportedML4TIntent("ML4T does not support monthly_deferral")
        intent, state = super().decide(context, strategy_state, history=history)
        if intent.target_amounts is not None:
            raise UnsupportedML4TIntent("ML4T does not support target_amounts")
        if intent.fixed_amounts is not None:
            raise UnsupportedML4TIntent("ML4T does not support fixed_amounts")
        if intent.purpose_orders is not None:
            raise UnsupportedML4TIntent("ML4T does not support purpose_orders")
        return intent, state

    def run(
        self, prices: pl.DataFrame, *, sessions: Sequence[str], strategy_state: JsonValue = None,
        history_by_session: DailyHistory | None = None, initial_cash: float = 100_000.0,
        transaction_cost_bps: float = 0.0, slippage_bps: float = 0.0, lot_size: int | None = None,
        monthly_deferral: bool = False,
    ) -> RuntimeReplay:
        """Size daily weights at the signal close and execute through the next bar's open."""
        if monthly_deferral:
            raise UnsupportedML4TIntent("ML4T does not support monthly_deferral")
        try:
            import polars as pl
            from ml4t.backtest import (
                BacktestConfig,
                CommissionType,
                ContractSpec,
                DataFeed,
                Engine,
                RebalanceConfig,
                Strategy,
                TargetWeightExecutor,
            )
            from ml4t.backtest.config import ExecutionPrice, ShareRounding, ShareType, SlippageType
            from ml4t.backtest.types import ExecutionMode, OrderStatus
        except ModuleNotFoundError as error:
            if error.name not in {"ml4t", "ml4t.backtest", "polars"}:
                raise
            raise ImportError("ML4T replay requires PrajnaTrade's [ml4t] extra") from error

        days = tuple(session(day, "session") for day in sessions)
        if not days or days != tuple(sorted(set(days))):
            raise ValueError("ML4T sessions must be nonempty, ordered and unique")
        if lot_size is not None and (type(lot_size) is not int or lot_size < 1):
            raise ValueError("lot_size must be a positive integer")
        if number(initial_cash, "initial_cash") <= 0 or not all(
            0 <= number(value, name) < 10_000 for name, value in (
                ("transaction_cost_bps", transaction_cost_bps), ("slippage_bps", slippage_bps),
            )
        ):
            raise ValueError("ML4T replay requires positive cash and costs in [0, 10000) bps")

        bars, assets = _daily_prices(prices, days)
        universe = {*assets, "CASH"}
        executor = TargetWeightExecutor(RebalanceConfig(
            round_lots=lot_size is not None, lot_size=lot_size or 1,
            allow_fractional=lot_size is None, share_rounding=ShareRounding.TRUNCATE,
            cancel_before_rebalance=False, account_for_pending=False,
        ))
        config = BacktestConfig(
            initial_cash=initial_cash, calendar=None, mark_price=ExecutionPrice.CLOSE,
            execution_mode=ExecutionMode.NEXT_BAR, execution_price=ExecutionPrice.OPEN,
            next_bar_execution_price=ExecutionPrice.OPEN,
            share_type=ShareType.FRACTIONAL if lot_size is None else ShareType.INTEGER,
            commission_type=CommissionType.PERCENTAGE if transaction_cost_bps else CommissionType.NONE,
            commission_rate=transaction_cost_bps / 10_000,
            slippage_type=SlippageType.PERCENTAGE if slippage_bps else SlippageType.NONE,
            slippage_rate=slippage_bps / 10_000,
        )
        state = json_value(freeze_json(strategy_state))
        platform = initial_transition_state()
        decisions: dict[str, Decision] = {}
        attempts = []
        pending: tuple[str, list[str], dict[str, float]] | None = None
        month_session = 0
        previous: str | None = None

        class CloseStrategy(Strategy):
            def on_data(self, timestamp: datetime, data, context, broker: Broker) -> None:
                nonlocal state, platform, pending, previous, month_session
                day = _day(timestamp)
                if day is None or day not in next_days:
                    raise RuntimeError("ML4T callback is outside the supplied sessions")
                next_day = next_days[day]
                if pending is not None:
                    signal_day, order_ids, target = pending
                    orders = []
                    for order_id in order_ids:
                        order = broker.get_order(order_id)
                        if order is None:
                            raise RuntimeError("ML4T order disappeared before settlement")
                        if order.status == OrderStatus.PENDING:
                            if not broker.cancel_order(order_id):
                                raise RuntimeError("ML4T could not expire an unfilled next-open order")
                            order = broker.get_order(order_id)
                        if order is None or order.filled_at is not None and _day(order.filled_at) != day:
                            raise RuntimeError("ML4T order did not settle on its next session")
                        orders.append(order)
                    complete = all(
                        order.status == OrderStatus.FILLED and order.requested_quantity is not None and isclose(
                            order.filled_quantity, order.requested_quantity, rel_tol=0, abs_tol=1e-9,
                        ) for order in orders
                    )
                    status = (
                        "filled" if complete else "partially_filled"
                        if any(order.filled_quantity for order in orders) else "not_filled"
                    )
                    attempt = {
                        "signal_date": signal_day, "date": day, "status": status,
                        "batch_complete": complete, "zero_trade_satisfied": not orders,
                        "order_ids": order_ids,
                    }
                    platform = reduce_decision_state(platform, {
                        "kind": "settled", "signal_date": signal_day, "attempt": attempt,
                        "purpose": decisions[signal_day][0].purpose, "batch_ok": complete,
                        "target_weights": target,
                    })["state"]
                    attempts.append(attempt)
                    pending = None

                if previous is None or previous[:7] != day[:7]:
                    month_session = 0
                month_session += 1
                week_start = previous is None or _week(previous) != _week(day)
                previous = day
                if next_day is None:
                    return
                shares = {asset: 0.0 for asset in assets}
                shares.update({asset: pos.quantity for asset, pos in broker.get_positions().items()})
                cash, equity = broker.get_cash(), broker.get_account_value()
                prior_weights = None if equity <= 0 else {
                    **{asset: shares[asset] * data[asset]["close"] / equity for asset in assets},
                    "CASH": cash / equity,
                }
                intent, state = decide(
                    DecisionContext(
                        signal_date=day, cash=cash, shares=shares, equity=equity,
                        prior_close_weights=prior_weights, week_start=week_start, month_session=month_session,
                        rebalance_anchor_date=platform["rebalance_anchor_date"],
                        last_filled_target=platform["last_filled_target"],
                        last_monthly_filled_target=platform["last_monthly_filled_target"],
                        previous_order_attempted=platform["previous_order_attempted"],
                    ),
                    state, history=(history_by_session or {}).get(day),
                )
                decisions[day] = (intent, state)
                if intent.weights is None:
                    return
                if intent.weights.keys() - universe:
                    raise ValueError("ML4T allocation contains assets outside the price panel")
                if equity <= 0:
                    raise ValueError("ML4T cannot size an allocation with nonpositive equity")
                target = {asset: intent.weights.get(asset, 0.0) for asset in assets}
                orders = executor.execute(target, data, broker)
                pending = (
                    day, [order.order_id for order in orders],
                    {**target, "CASH": intent.weights.get("CASH", 0.0)},
                )
                if intent.purpose == "monthly":
                    platform = reduce_decision_state(platform, {
                        "kind": "monthly_emitted", "session": day, "execution_date": next_day,
                    })["state"]

        decide = self.decide
        next_days = dict(zip(days, (*days[1:], None), strict=True))
        engine = Engine(
            DataFeed(prices_df=pl.DataFrame(bars), calendar=None), CloseStrategy(), config,
            holdings_sampling="bar",
            contract_specs={asset: ContractSpec(asset, currency="CNY") for asset in assets},
        )
        result = engine.run()
        orders = [_order(order) for order in engine.broker.get_orders()]
        fills = [
            {
                "date": _day(row["timestamp"]), "symbol": row["asset"], "side": row["side"],
                "quantity": row["quantity"], "price": row["price"], "fee": row["commission"],
            }
            for row in result.to_fills_dataframe().to_dicts()
        ]
        ledgers = {
            _day(row["timestamp"]): {
                "date": _day(row["timestamp"]), "nav": row["equity"], "cash": row["cash"],
                "shares": dict.fromkeys(assets, 0.0), "market_values": dict.fromkeys(assets, 0.0),
                "dividend_receivables": row.get("receivables_value", 0.0),
            }
            for row in result.to_portfolio_state_dataframe().to_dicts()
        }
        for row in result.to_holdings_dataframe().to_dicts():
            ledger = ledgers[_day(row["timestamp"])]
            ledger["shares"][row["asset"]] = row["quantity"]
            ledger["market_values"][row["asset"]] = row["liquidation_value"]
        for row in result.to_equity_dataframe().to_dicts():
            ledger = ledgers[_day(row["timestamp"])]
            ledger["return"] = row["return"]
            value = ledger["nav"]
            ledger["weights"] = {
                asset: amount / value for asset, amount in
                {**ledger["market_values"], "CASH": ledger["cash"]}.items()
            } if value else None
        return RuntimeReplay(decisions, state, platform, {
            "execution": {
                "mode": config.execution_mode.value, "price": config.next_bar_execution_price.value,
                "mark": config.mark_price.value, "sizing": "signal_close",
            },
            "fills": fills, "orders": orders, "order_attempts": attempts, "equity_curve": list(ledgers.values()),
        })


def _day(timestamp: datetime | None) -> str | None:
    return timestamp.astimezone(_SHANGHAI).date().isoformat() if timestamp is not None else None


def _week(day: str) -> tuple[int, int]:
    return datetime.fromisoformat(day).isocalendar()[:2]


def _daily_prices(prices: pl.DataFrame, days: tuple[str, ...]) -> tuple[list[dict], tuple[str, ...]]:
    """Check that a next bar always means the next authorized trading session."""
    fields = ("open", "high", "low", "close", "volume")
    if not {"timestamp", "asset", *fields}.issubset(prices.columns):
        raise ValueError("ML4T prices require timestamp, asset and raw OHLCV columns")
    by_day: dict[str, set[str]] = {day: set() for day in days}
    timestamps = {}
    bars = []
    for stamp, asset, *values in prices.select("timestamp", "asset", *fields).iter_rows():
        if not isinstance(stamp, datetime) or stamp.tzinfo is None:
            raise ValueError("ML4T bars require timezone-aware session timestamps")
        day = stamp.astimezone(_SHANGHAI).date()
        iso_day = day.isoformat()
        if iso_day not in by_day or timestamps.setdefault(iso_day, stamp) != stamp:
            raise ValueError("ML4T bars must be daily and inside the supplied sessions")
        if not isinstance(asset, str) or not asset.strip() or asset == "CASH" or asset in by_day[iso_day]:
            raise ValueError("ML4T bars require one row per session and asset")
        values = {field: number(value, field) for field, value in zip(fields, values, strict=True)}
        if values["volume"] < 0 or any(values[field] <= 0 for field in fields[:-1]):
            raise ValueError("ML4T bars require positive OHLC and nonnegative volume")
        by_day[iso_day].add(asset)
        bars.append({"timestamp": datetime.combine(day, time(15, 30), _SHANGHAI), "asset": asset, **values})
    universe = by_day[days[0]]
    if not universe or any(group != universe for group in by_day.values()):
        raise ValueError("ML4T requires a complete daily price panel; gaps must not skip an open")
    return bars, tuple(sorted(universe))


def _order(order: Order) -> dict[str, JsonValue]:
    return {
        "order_id": order.order_id, "symbol": order.asset, "side": order.side.value,
        "submitted": _day(order.created_at), "filled": _day(order.filled_at),
        "requested_quantity": order.requested_quantity, "filled_quantity": order.filled_quantity,
        "status": order.status.value, "reason": order.rejection_reason,
    }
