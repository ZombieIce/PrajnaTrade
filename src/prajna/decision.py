"""Decision boundary for an already authorized panel and restricted strategy callback."""

from datetime import date
from decimal import Decimal
from fractions import Fraction

from prajna.contracts import DecisionContext, TargetAllocationIntent
from prajna.contracts.schema import digest, freeze_json, json_value
from prajna.market.decision_state import initial_transition_state, reduce_decision_state
from prajna.market.pit import observed_signal_cutoff, session_cutoff


def settled(memory, opening):
    """Feed a committed opening back once. A partial attempt keeps its original signal."""
    if opening.get("paused") or not memory or memory.get("pending") is None:
        return memory
    signal = memory["pending"]
    day = opening["day"]
    previous = memory["transition"]["previous_order_attempted"]
    if (opening["phase"] != "open" or day <= signal["date"]
            or previous and day <= previous["date"]):
        raise ValueError("Expected the next opening attempt")
    remaining = opening.get("remaining", {})
    attempt = dict(date=day, signal_date=signal["date"], purpose=signal["purpose"],
                   batch_complete=not remaining, zero_trade_satisfied=not remaining and not opening["fills"],
                   remaining=remaining, fills=opening["fills"], shares=opening["positions"], cash=opening["cash"])
    transition = reduce_decision_state(memory["transition"], dict(
        kind="settled", attempt=attempt, signal_date=signal["date"], target_weights=signal["target_weights"],
        purpose=signal["purpose"], batch_ok=not remaining,
    ))["state"]
    return dict(memory, transition=transition, pending=signal if remaining else None)


def _marks(panel, index, cutoff, book):
    values = {"CASH": Fraction(book["cash"])}
    for symbol, units in book["positions"].items():
        if symbol in book.get("carried", {}):
            values[symbol] = Fraction(book["carried"][symbol])
            continue
        price = panel.mark(symbol, index, cutoff)["price"]
        if price is None:
            return None
        unit = (panel.unit_value(book["day"], symbol, price) if hasattr(panel, "unit_value")
                else Fraction(str(price)))
        values[symbol] = units * unit
    for claim in book["receivables"]:
        symbol = claim["symbol"]
        values[symbol] = values.get(symbol, 0) + Fraction(claim["amount"])
    return values


def _context(panel, index, cutoff, book, inputs, transition):
    dates, day = panel.dates, book["day"]
    month_session = 1
    while index >= month_session and dates[index - month_session][:7] == day[:7]:
        month_session += 1
    week_start = not index or (date.fromisoformat(day).isocalendar()[:2]
                               != date.fromisoformat(dates[index - 1]).isocalendar()[:2])
    values = _marks(panel, index, cutoff, book)
    equity = sum(values.values()) if values is not None else None
    if equity:
        inputs = dict(inputs, marked_notionals={s: str(v) for s, v in values.items()})
    return DecisionContext(
        signal_date=day, cash=float(book["cash"]),
        shares={s: book["positions"].get(s, 0) for s in panel.symbols},
        equity=float(equity) if equity is not None else None,
        month_session=month_session, week_start=week_start,
        rebalance_anchor_date=transition["rebalance_anchor_date"],
        previous_order_attempted=transition["previous_order_attempted"],
        last_filled_target=transition["last_filled_target"],
        last_monthly_filled_target=transition["last_monthly_filled_target"],
        prior_close_weights={s: float(v / equity) for s, v in values.items()} if equity else None,
        calendar_cursors={"observed_inputs": inputs},
    )


def decide(panel, index, cutoff, count, book, callback, memory=None, *, factor=None):
    """Return (decimal-string asset weights, memory). None holds, {} exits to cash.

    App owns retry scheduling and passes a settled close at the approved signal cutoff.
    Only the context, prior strategy state and declared history cross the decision seam.
    """
    day = book["day"]
    if (book["phase"] != "close" or index < 0 or day != panel.dates[index]
            or cutoff.utcoffset() is None
            or not observed_signal_cutoff(day, {"signal_cutoff": "15:00"}) <= cutoff <= session_cutoff(day)):
        raise ValueError("Expected a cutoff-bound closing account")
    if memory is None:
        memory = dict(transition=initial_transition_state(), strategy_state=None, pending=None)
    if memory["pending"] is not None:
        raise ValueError("Resolve outstanding opening before a new decision")
    history, inputs = panel.decision_inputs(index, cutoff, count)
    if factor is not None:
        from .factor import fixed_scores
        from .features import required_history
        from .features.expression import _close_panel

        panels = {}
        for symbol in panel.symbols:
            days, panels[symbol] = _close_panel(history.get("bars", ()), inputs["same_session_bars"], day, symbol)
        scores = fixed_scores(factor, days, panels)
        inputs = dict(inputs, factor=dict(id=digest(factor), fields=["etf_close"], values=scores,
                                          history=required_history(factor["formula"], factor["parameters"])))
    context = _context(panel, index, cutoff, book, inputs, memory["transition"])
    state = json_value(freeze_json(memory["strategy_state"]))
    intent, state = callback(context, state, history=history)
    if (not isinstance(intent, TargetAllocationIntent) or intent.assets - set(panel.symbols)
            or intent.fixed_amounts or intent.target_amounts or intent.purpose_orders or intent.clear):
        raise ValueError("Expected only authorized portfolio weights or hold")
    if isinstance(state, dict) and "allocation_error" in state:
        code = state["allocation_error"]
        if code not in ("held_valuation_unavailable", "insufficient_history", "nonfinite_returns",
                        "infeasible_covariance", "zero_volatility", "erc_failed"):
            code = "invalid_model"
        return None, dict(memory, allocation_error=code)
    updated = dict(transition=memory["transition"], strategy_state=json_value(freeze_json(state)), pending=None)
    if "allocation_error" in memory:
        updated["allocation_error"] = memory["allocation_error"]
    if intent.weights is None:
        return None, updated
    # CASH is the residual. Remove only float summation noise allowed by the contract.
    weights = {s: Decimal(str(w)) for s, w in intent.weights.items() if s != "CASH" and w}
    excess = sum(weights.values()) - 1
    if excess > 0:
        if excess > Decimal("1e-14"):
            raise ValueError("Allocation exceeds available equity")
        weights[max(weights, key=weights.get)] -= excess
    updated["pending"] = dict(date=day, purpose=intent.purpose, cycle=intent.cycle,
                              target_weights=dict(intent.weights))
    return {s: str(w) for s, w in weights.items()}, updated


def stock_target(scores, target):
    return {target: "1"} if scores[target] > 0 else {}
