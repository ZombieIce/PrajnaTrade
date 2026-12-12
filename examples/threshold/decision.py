"""Synthetic example: rebalance three observed ETFs, independent of the benchmark."""

from decimal import Decimal

from prajna_core.contracts import TargetAllocationIntent


def crossing(current, references, threshold_pct):
    # Compare the decimal prices without dividing: equality is never a trigger.
    for symbol in sorted(current):
        close = current[symbol]["close"]
        price = Decimal(str(close))
        anchor = Decimal(str(references[symbol]))
        if abs(price - anchor) * 100 > Decimal(str(threshold_pct)) * anchor:
            return {"symbol": symbol, "close": close, "reference": references[symbol]}
    return None


def decide(context, strategy_state, params):
    symbols = sorted(context.shares)
    if len(symbols) != 3:
        raise ValueError("This example needs three assets")
    day = context.signal_date
    state = dict(strategy_state) if strategy_state is not None else {
        "phase": "initial", "cycle": day, "attempts": 0, "retry_count": 0,
        "last_attempt_date": None, "warning": None,
        "reference_prices": {}, "reference_date": None, "last_trigger": None,
    }
    if state["phase"] == "paused":
        return TargetAllocationIntent(), state
    attempt = context.previous_order_attempted
    if attempt and attempt["date"] > (state["last_attempt_date"] or ""):
        state["last_attempt_date"] = attempt["date"]
        opens = attempt["opening_prices"]
        missing = [s for s in symbols if not opens.get(s) or opens[s] <= 0]
        if attempt["batch_complete"] and not missing:
            state.update(phase="monitoring", reference_prices=dict(opens),
                         reference_date=attempt["date"], attempts=0, retry_count=0)
        else:
            state["retry_count"] = state["attempts"]
            state["attempts"] += 1
            if state["retry_count"] >= params["max_retries"]:
                state["warning"] = {
                    "code": "retry_limit_exhausted", "date": attempt["date"], "purpose": state["phase"],
                    "missing_openings": missing, "expired": dict(attempt["expired"]),
                }
                state["phase"] = "paused"
                return TargetAllocationIntent(), state

    if state["phase"] == "monitoring":
        current = context.calendar_cursors["observed_inputs"]["same_session_bars"]
        trigger = crossing(current, state["reference_prices"], params["threshold_pct"])
        if trigger is None:
            return TargetAllocationIntent(), state
        state.update(phase="rebalance", cycle=day, last_trigger={"date": day, **trigger})

    # Re-submit weights, not yesterday's unfilled amounts. The engine prices
    # the next executable lots from the actual remaining cash and holdings.
    return TargetAllocationIntent(
        weights=dict.fromkeys(symbols, 1 / 3), purpose=state["phase"], cycle=state["cycle"],
    ), state
