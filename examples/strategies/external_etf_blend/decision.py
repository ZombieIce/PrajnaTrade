"""External research example, not a registered template. See README.md."""

from math import fsum, isclose, isfinite

from strategy.risk_base import risk_allocation

from prajna_core.contracts import TargetAllocationIntent


def capped(weights, cap):
    """Cap a long-only budget, redistributing excess proportionally until stable."""
    if (not weights or not isfinite(cap) or not 0 < cap <= 1
            or not all(isfinite(w) and w >= 0 for w in weights)
            or not isclose(fsum(weights), 1.0, rel_tol=0, abs_tol=1e-10)
            or sum(w > 0 for w in weights) * cap < 1):
        raise ValueError("infeasible_allocation")
    result = [0.0] * len(weights)
    free = [i for i, w in enumerate(weights) if w > 0]
    eligible = len(free)
    budget = 1.0
    while free:
        total = fsum(weights[i] for i in free)
        proposed = {i: budget * weights[i] / total for i in free}
        bound = {i for i in free if proposed[i] > cap}
        if not bound:
            for i in free:
                result[i] = proposed[i]
            break
        for i in bound:
            result[i] = cap
        free = [i for i in free if i not in bound]
        budget = 1.0 - (eligible - len(free)) * cap
    return result


def decide(context, strategy_state, params):
    """Use only observable closes, emitting weights (never fills or NAVs)."""
    initial = context.last_filled_target is None
    if not initial:
        attempt = context.previous_order_attempted
        if (attempt and attempt["date"] == context.signal_date and attempt["purpose"] == "initial"
                or context.month_session != 1
                or (params["frequency"] == "quarterly" and context.signal_date[5:7] not in ("01", "04", "07", "10"))):
            return TargetAllocationIntent(), strategy_state
        if context.prior_close_weights is None:
            return TargetAllocationIntent(), {"allocation_error": "held_valuation_unavailable"}
    symbols = sorted(context.shares)
    obs = context.calendar_cursors["observed_inputs"]
    window = params["window"]
    marks = [frame["marks"] for frame in obs["valuation_history"][-window:]]
    marks.append(obs["same_session_valuations"])
    if len(marks) != window + 1 or any(set(row) != set(symbols) for row in marks):
        return TargetAllocationIntent(), {"allocation_error": "insufficient_history"}
    returns = [[b[s]["price"] / a[s]["price"] - 1 for s in symbols]
               for a, b in zip(marks[:-1], marks[1:], strict=True)]
    try:
        iv, _ = risk_allocation(returns, "inverse_volatility")
        erc, _ = risk_allocation(returns, "erc")
        combined = [(a + b) / 2 for a, b in zip(iv, erc, strict=True)]
        weights = capped(combined, 0.40)
    except ValueError as exc:
        return TargetAllocationIntent(), {"allocation_error": str(exc)}
    # The host may deliver 120 history sessions while this variant uses only
    # the trailing 20 or 60. Report coverage for the *consumed* price marks.
    observed = {s: sum(row[s]["basis"] == "observed_close" for row in marks) for s in symbols}
    carried = {s: sum(row[s]["basis"] == "carried_forward_prior_close" for row in marks) for s in symbols}
    return TargetAllocationIntent(weights=dict(zip(symbols, weights, strict=True)),
                                  purpose="initial" if initial else "rebalance", cycle=context.signal_date), {
        "note": {"window": window, "frequency": params["frequency"], "method": "external_half_iv_half_erc",
                 "inverse_volatility": iv, "erc": erc, "before_cap": combined,
                 "observed_closes": observed, "halt_marks": carried},
    }
