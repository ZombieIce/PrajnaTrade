"""Editable portfolio example. Only target weights leave this private strategy."""

from fractions import Fraction
from math import fsum, isclose

from prajna_core.contracts import TargetAllocationIntent


def group_targets(symbols, groups, cash_weight):
    """Default to equal weights within each sleeve unless explicit fractions are provided."""
    targets = {"CASH": cash_weight}
    for group in groups:
        members = group["members"]
        within = group.get("within", [1 / len(members)] * len(members))
        if len(members) != len(within) or not isclose(fsum(within), 1, rel_tol=0, abs_tol=1e-10):
            raise ValueError("groups must allocate the full budget within each sleeve")
        for s, fraction in zip(members, within, strict=True):
            if s in targets or s not in symbols:
                raise ValueError("groups must be disjoint subsets of the declared ETFs")
            targets[s] = group["budget"] * fraction
    if set(targets) != {*symbols, "CASH"}:
        raise ValueError("groups must cover the declared ETFs")
    return targets


def _risk_targets(context, symbols, params):
    view = context.calendar_cursors["observed_inputs"]
    history = view["valuation_history"][-params["window"]:]
    prices = [{s: mark["price"] for s, mark in frame["marks"].items()} for frame in history]
    prices.append({s: mark["price"] for s, mark in view["same_session_valuations"].items()})
    if len(history) != params["window"] or any(set(row) != set(symbols) for row in prices):
        raise ValueError("insufficient_history")
    returns = [[after[s] / before[s] - 1 for s in symbols]
               for before, after in zip(prices[:-1], prices[1:], strict=True)]
    weights, rc = risk_allocation(returns, params["template"])
    cash = params["cash_weight"]
    return {**{s: (1 - cash) * w for s, w in zip(symbols, weights, strict=True)}, "CASH": cash}, {
        "window": params["window"], "risk_contribution": dict(zip(symbols, rc, strict=True)),
    }


def decide(context, strategy_state, params):
    """First available close; later, recenter the entire target on a strict crossing or schedule."""
    initial = context.last_filled_target is None
    day = context.signal_date
    frequency = params["frequency"]
    symbols = sorted(context.shares)
    if not initial:
        if frequency == "hold":
            return TargetAllocationIntent(), strategy_state
        if frequency in ("monthly", "quarterly"):
            attempt = context.previous_order_attempted
            if attempt and attempt["date"] == day and attempt["purpose"] == "initial":
                return TargetAllocationIntent(), strategy_state
            if context.month_session != 1 or (frequency == "quarterly" and day[5:7] not in ("01", "04", "07", "10")):
                return TargetAllocationIntent(), strategy_state
        if context.prior_close_weights is None:
            if params["template"] in ("erc", "inverse_volatility"):
                return TargetAllocationIntent(), {"allocation_error": "held_valuation_unavailable"}
            return TargetAllocationIntent(), strategy_state
    note = {"frequency": frequency}
    if params["template"] in ("erc", "inverse_volatility"):
        try:
            weights, diagnostics = _risk_targets(context, symbols, params)
        except ValueError as exc:
            return TargetAllocationIntent(), {"allocation_error": str(exc)}
        note.update(diagnostics)
    elif params["template"] == "all_weather":
        weights = group_targets(symbols, params["groups"], params["cash_weight"])
    else:
        weights = params["weights"]
    if not initial and frequency == "band":
        local = context.calendar_cursors.get("observed_inputs", {}).get("marked_notionals")
        if local is None:
            # Standalone decisions may already be supplied canonical weights.
            notionals = {s: Fraction(str(value)) for s, value in context.prior_close_weights.items()}
            nav = 1
        else:
            notionals = {s: Fraction(value) for s, value in local.items()}
            nav = sum(notionals.values())
        crossed = sorted(s for s, target in weights.items()
                         if abs(notionals.get(s, 0) - Fraction(str(target)) * nav)
                         > Fraction(str(params["band"])) * nav)
        if not crossed:
            return TargetAllocationIntent(), strategy_state
        note["crossed"] = crossed
    return TargetAllocationIntent(weights=weights, purpose="initial" if initial else "rebalance",
                                  cycle=day), {"note": note}


def risk_allocation(returns, method):
    """Long-only risk weights and fractions of ex-ante variance (excludes CASH)."""
    import numpy as np

    samples = np.asarray(returns, dtype=float)
    if samples.ndim != 2 or len(samples) < 2 or not samples.shape[1]:
        raise ValueError("insufficient_history")
    if not np.isfinite(samples).all():
        raise ValueError("nonfinite_returns")
    covariance = np.atleast_2d(np.cov(samples, rowvar=False, ddof=1))
    sigma = np.sqrt(np.diag(covariance))
    if not np.isfinite(covariance).all() or np.any(sigma <= 0):
        raise ValueError("zero_volatility")
    correlation = covariance / np.outer(sigma, sigma)
    if method == "erc":
        from scipy.optimize import minimize

        # Equal risk contributions satisfy x_i (R x)_i = 1 in volatility
        # units. Optimize the convex log-barrier form, then check the RC.
        if np.linalg.eigvalsh(correlation)[0] <= 1e-10:
            raise ValueError("infeasible_covariance")

        def objective(x):
            marginal = correlation @ x
            return 0.5 * x @ marginal - np.log(x).sum(), marginal - 1 / x

        result = minimize(objective, np.ones_like(sigma), method="L-BFGS-B", jac=True,
                          bounds=[(1e-10, None)] * len(sigma),
                          options={"ftol": 1e-14, "gtol": 1e-10, "maxiter": 500})
        if not result.success:
            raise ValueError("erc_failed")
        raw = result.x / sigma
    elif method == "inverse_volatility":
        raw = 1 / sigma
    else:
        raise ValueError("unsupported_risk_model")
    weights = raw / raw.sum()
    components = weights * (covariance @ weights)
    if (not np.isfinite(components).all() or components.sum() <= covariance.max() * 1e-14
            or not np.all(weights > 0)):
        raise ValueError("infeasible_covariance")
    contributions = components / components.sum()
    if method == "erc" and np.max(np.abs(contributions - 1 / len(weights))) > 1e-7:
        raise ValueError("erc_failed")
    return weights.tolist(), contributions.tolist()
