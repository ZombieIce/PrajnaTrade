"""Thin translation of fixture inputs and public ml4t-backtest observations."""

from datetime import datetime
from zoneinfo import ZoneInfo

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

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _at(day):
    return datetime.fromisoformat(f"{day}T15:00:00").replace(tzinfo=SHANGHAI)


def _day(stamp):
    return stamp.astimezone(SHANGHAI).date().isoformat() if stamp is not None else None


def _order(order):
    return {
        "id": order.order_id, "symbol": order.asset, "side": order.side.value,
        "submitted": _day(order.created_at), "filled": _day(order.filled_at),
        "status": order.status.value, "requested_quantity": order.requested_quantity,
        "filled_quantity": order.filled_quantity, "reason": order.rejection_reason,
    }


class FixtureStrategy(Strategy):
    def __init__(self, case):
        self.case = case
        self.callbacks = {}
        self.executor = TargetWeightExecutor(RebalanceConfig(
            round_lots=case.whole_lots,
            lot_size=100,
            allow_fractional=not case.whole_lots,
            cancel_before_rebalance=False,
            account_for_pending=False,
            share_rounding=ShareRounding.TRUNCATE,
        ))

    def on_data(self, timestamp, data, context, broker):
        day = _day(timestamp)
        intent = self.case.intents.get(day)
        before = broker.get_orders()
        if intent:
            targets = dict(intent.get("weights", {}))
            if "amounts" in intent:
                # Translate signed cash deltas into targets at the observable
                # signal close; do not model execution-day funding or scaling.
                equity = broker.get_account_value()
                for asset in data:
                    pos = broker.get_position(asset)
                    if pos and equity > 0:
                        targets.setdefault(asset, pos.quantity * data[asset]["close"] / equity)
                for asset, delta in intent["amounts"]:
                    pos = broker.get_position(asset)
                    current = pos.quantity * data[asset]["close"] if pos else 0
                    if equity > 0:
                        targets[asset] = max(0, current + delta) / equity
            self.executor.execute(targets, data, broker)
        after = broker.get_orders()
        self.callbacks[day] = {
            "priced_symbols": sorted(data),
            "intent_requested": intent is not None,
            "orders_before_signal": [_order(order) for order in before],
            "orders_submitted": [_order(order) for order in after[len(before):]],
        }


def _corporate_actions(case):
    rows, unsupported = [], []
    for action in case.native_actions:
        identity = {"event_id": action["event_id"], "revision_id": action.get("revision_id", "original")}
        if action.get("record_date") is not None:
            unsupported.append({
                **identity, "field": "record_date", "value": action["record_date"],
                "reason": "entitlement_at sets the effective posting; it is not a separate record close",
            })
        if reason := action.get("unsupported_revision"):
            unsupported.append({**identity, "field": "revision", "value": action, "reason": reason})
            continue
        day = action["ex_date"]
        rows.append({
            **identity, "asset": action["symbol"], "source": "synthetic",
            "action_kind": action["kind"], "currency": "CNY",
            "effective_at": _at(day),
            "available_at": datetime.fromisoformat(action["available_at"]).astimezone(SHANGHAI),
            "payment_at": _at(action["pay_date"]) if action.get("pay_date") else None,
            "cash_per_share": action.get("cash_per_share"),
            "split_ratio": action.get("ratio"), "split_ratio_convention": "new_per_old",
            "share_basis": "post_event" if (action.get("sequence") or 0) > 1 else "pre_event",
        })
    pool = case.data.get("stock_pool", {})
    if "dividend_tax_policy" in pool:
        unsupported.append({
            "field": "dividend_tax_policy", "value": pool["dividend_tax_policy"],
            "reason": "No disposal withholding policy in the native corporate action interface",
        })
    return (pl.DataFrame(rows) if rows else None), unsupported


def run_native(case):
    days = {point["date"] for point in case.baseline["equity_curve"]}
    prices = [
        {
            "timestamp": _at(row["date"]), "asset": row["symbol"],
            **{name: float(row[name]) for name in ("open", "high", "low", "close", "volume")
               if row.get(name) is not None},
        }
        for row in case.data["raw_bars"]
        if row["date"] in days and row.get("close") is not None and row.get("open") is not None
    ]
    flows = [
        {
            "timestamp": _at(row["date"]), "event_id": row["flow_id"], "kind": "delta",
            "value": row["amount"] * (1 if row["direction"] == "inflow" else -1),
        }
        for row in case.data.get("external_cash_flows", []) if row["date"] in days
    ]
    strategy = FixtureStrategy(case)
    config = BacktestConfig(
        initial_cash=case.baseline["initial_cash"],
        commission_type=CommissionType.PERCENTAGE if case.fee_bps else CommissionType.NONE,
        commission_rate=case.fee_bps / 10_000,
        slippage_type=SlippageType.PERCENTAGE if case.slippage_bps else SlippageType.NONE,
        slippage_rate=case.slippage_bps / 10_000,
        mark_price=ExecutionPrice.CLOSE,
        share_type=ShareType.INTEGER if case.whole_lots else ShareType.FRACTIONAL,
        calendar=None,
    )

    def engine(actions):
        return Engine(
            DataFeed(
                prices_df=pl.DataFrame(prices), calendar=None, corporate_actions=actions,
                input_manifest={"price_basis": "raw"} if actions is not None else None,
                capital_flows=pl.DataFrame(flows) if flows else None,
            ),
            strategy, config, holdings_sampling="bar",
            contract_specs={row["asset"]: ContractSpec(row["asset"], currency="CNY") for row in prices},
        )

    actions, unsupported_inputs = _corporate_actions(case)
    rejection = None
    try:
        runner = engine(actions)
    except ValueError as exc:
        if actions is None or not str(exc).startswith("Distribution requires payment_at"):
            raise
        rejection = str(exc)
        runner = engine(None)
    result = runner.run()
    accounts = {
        _day(row["timestamp"]): {
            "nav": row["equity"], "cash": row["cash"], "shares": {},
            "marks": {}, "mark_dates": {},
            **({"weights": {"CASH": row["cash"] / row["equity"]}} if row["equity"] else {}),
            **({"receivables": row["receivables_value"]} if "receivables_value" in row
               else ({"receivables": 0.0} if actions is None else {})),
        }
        for row in result.to_portfolio_state_dataframe().to_dicts()
    }
    for row in result.to_holdings_dataframe().to_dicts():
        ledger = accounts[_day(row["timestamp"])]
        ledger["shares"][row["asset"]] = row["quantity"]
        ledger["marks"][row["asset"]] = row["mark"]
        ledger["mark_dates"][row["asset"]] = _day(row["mark_timestamp"])
        if "weights" in ledger:
            ledger["weights"][row["asset"]] = row["liquidation_value"] / ledger["nav"]
    for day, ledger in accounts.items():
        ledger["stale_marks"] = sorted(
            asset for asset, mark_date in ledger["mark_dates"].items() if mark_date != day
        )
    for row in result.to_equity_dataframe().to_dicts():
        accounts[_day(row["timestamp"])]["return"] = row["return"]

    fills = [
        {
            "date": _day(row["timestamp"]), "symbol": row["asset"], "side": row["side"],
            "quantity": row["quantity"], "price": row["price"], "fee": row["commission"],
        }
        for row in result.to_fills_dataframe().to_dicts()
    ]
    return {
        "account": accounts, "fills": fills, "orders": [_order(order) for order in runner.broker.get_orders()],
        "callbacks": strategy.callbacks, "action_input_rejection": rejection,
        "unsupported_action_inputs": unsupported_inputs,
        "unsupported_action_outputs": (
            {
                "record_entitlements": "No independent record-close eligibility history",
                "acquisition_lots": "No V1 purpose-tagged lots for disposal withholding",
                "pending_tax": "No pending disposal withholding ledger",
                "tax_movements": "No per-lot disposal withholding movements",
            } if case.data.get("dividend_facts") else {}
        ),
        "action_observations": result.corporate_actions,
        "entitlements": result.corporate_entitlements,
        "capital_flows": result.to_capital_flows_dataframe().to_dicts(),
        "reported_metrics": {
            key: result.metrics.get(key) for key in ("total_return", "total_return_pct")
        },
    }
