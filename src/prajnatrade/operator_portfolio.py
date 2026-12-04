"""Operational projections of verified, committed Shadow records, never execution."""

import math


def frozen_pool(execution: dict) -> dict:
    """Read the pool from a release's rules or its normalized frozen execution."""
    return execution.get("stock_pool") or (
        execution.get("execution_rules", {}).get("stock_universe", {}).get("stock_pool")
    ) or {}


def frozen_symbols(execution: dict, days: list[dict]) -> list[str]:
    """Use the frozen security order, with committed positions for legacy releases."""
    pool = frozen_pool(execution)
    if pool:
        return [security["symbol"] for security in pool["securities"]]
    return list(execution.get("symbol_order") or (
        execution.get("execution_rules", {}).get("execution", {}).get("symbol_order")
    ) or (
        days[-1]["result"]["positions"] if days else execution.get("initial_positions", {})
    ))


def _pending(day: dict | None, execution: dict, symbols: list[str]) -> dict:
    pending = {
        "status": "insufficient_evidence", "signal_date": None,
        "execution_date": None, "reason": "NO_COMMITTED_SIGNAL", "targets": [],
    }
    if day is None:
        return pending
    result = day["result"]
    signal = result.get("signal")
    pending["signal_date"] = day["date"]
    pending["execution_date"] = day["frozen"]["session"].get("next_session")
    if (result.get("signal_status") == "paused" or result.get("signal_pause")
            or result.get("release_state_at_signal_point") == "paused"):
        pending["reason"] = "SIGNAL_PAUSED"
        return pending
    decision = day["frozen"]["session"].get("decision_window") or {}
    if (result.get("signal_status") == "no_target"
            and decision.get("signal_status") == "ready"
            and result.get("release_state_at_signal_point") == "enabled"
            and result.get("next_orders") == []):
        pending.update(status="none", reason="CLEAN_SIGNAL_NO_ORDERS")
        return pending
    if not isinstance(signal, dict):
        pending["reason"] = result.get("signal_status") or "SIGNAL_EVIDENCE_MISSING"
        return pending
    orders = result.get("next_orders")
    if not isinstance(orders, list):
        return pending
    pending.update(
        status="scheduled" if orders else "none",
        reason="AWAITING_NEXT_SESSION_OPEN" if orders else "CLEAN_SIGNAL_NO_ORDERS",
        execution_date=signal.get("execution_date"),
    )
    lots = {
        **execution.get("execution_rules", {}).get("execution", {}).get("lot_sizes", {}),
        **{
            security["symbol"]: security["lot_size"]
            for security in frozen_pool(execution).get("securities", [])
        },
    }
    for order in orders:
        symbol = order["symbol"]
        if symbol not in symbols:
            raise ValueError(f"Pending order {symbol} is outside the frozen pool.")
        close = result["positions"][symbol].get("close")
        weight = order.get("target_weight")
        lot_size = lots.get(symbol)
        shares = None
        if (result["nav"] > 0 and lot_size and isinstance(close, (int, float)) and close > 0
                and isinstance(weight, (int, float))):
            shares = math.floor(result["nav"] * weight / close / lot_size) * lot_size
        pending["targets"].append({
            "order_id": order["order_id"], "symbol": symbol, "target_weight": weight,
            "estimated": True, "estimate_basis": "prior_close",
            "estimate_kind": "target_holdings_not_execution",
            "estimated_shares": shares,
            "estimated_lots": shares // lot_size if shares is not None else None,
        })
    return pending


def portfolio_projection(days: list[dict], execution: dict) -> dict:
    """Copy balances and fills bit-for-bit from committed ledger evidence."""
    symbols = frozen_symbols(execution, days)
    latest = days[-1] if days else None
    portfolio = None
    if latest is not None:
        result = latest["result"]
        nav = result["nav"]
        portfolio = {
            "date": latest["date"], "nav": nav, "cash": result["cash"],
            "cash_weight": result["cash"] / nav if nav else None,
            "market_value": result["market_value"],
            "dividend_receivables": result["dividend_receivables"],
            "positions": [
                {
                    "symbol": symbol, "shares": result["positions"][symbol]["quantity"],
                    "market_value": result["positions"][symbol]["market_value"],
                    "weight": result["positions"][symbol]["market_value"] / nav if nav else None,
                }
                for symbol in symbols
            ],
        }
    history = []
    for day in days:
        result = day["result"]
        if not result["orders"]:
            continue
        history.append({
            "signal_date": result["orders"][0]["signal_date"],
            "execution_date": day["date"],
            "fill_date": day["date"] if result["fills"] else None,
            "orders": result["orders"], "fills": result["fills"],
            "unfilled": [
                order for order in result["orders"]
                if order["status"] not in ("filled", "no_trade_required")
            ],
            "total_fees": result["fees"]["day"],
        })
    return {
        "symbols": symbols,
        "cost_policy": {
            key: execution[key] for key in ("transaction_cost_bps", "slippage_bps")
        },
        "latest_portfolio": portfolio, "rebalance_history": history,
        "pending_orders": _pending(latest, execution, symbols),
    }
