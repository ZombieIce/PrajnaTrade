"""Nominal return labels, not trade matching, account returns or decision features."""

from dataclasses import dataclass
from datetime import datetime
from math import isfinite, log

from prajna_core.contracts.schema import number, session
from prajna_core.factor.alignment import Cell
from prajna_core.factor.operators import ROLLING
from prajna_core.registry.defaults import PLATFORM

METRICS = ("raw", "log", "net", "risk_adjusted", "total_return", "excess")
OPTIONS = {"transaction_cost_bps", "slippage_bps", "risk_days", "total_return_base", "benchmark"}


def return_policy(request, metrics, assets, first):
    policy = {"metrics": metrics}
    if "net" in metrics:
        for name in ("transaction_cost_bps", "slippage_bps"):
            value = number(request.get(name, PLATFORM[name]), name)
            if not 0 <= value < 10_000:
                raise ValueError(f"Invalid {name}")
            policy[name] = value
    if "risk_adjusted" in metrics:
        days = request.get("risk_days", 20)
        if type(days) is not int or not 2 <= days <= 252:
            raise ValueError("Expected 2..252 prior daily returns")
        policy["risk_days"] = days
    if "total_return" in metrics:
        base = session(request.get("total_return_base"), "total_return_base")
        if base >= first:
            raise ValueError("Expected a common total return base before the sample")
        policy["total_return_base"] = base
    if "excess" in metrics:
        if request.get("benchmark") not in assets or len(assets) < 2:
            raise ValueError("Expected a distinct benchmark series in the sample")
        policy["benchmark"] = request["benchmark"]
    if (request.keys() & OPTIONS) - policy.keys():
        raise ValueError("Option requires its corresponding return metric")
    return policy


def _missing(reason):
    return {"value": None, "reason": reason, "mature_at": None}


def _latest(*times):
    # Compare instants, not local wall times or the order of the two prints.
    return max(times, key=datetime.fromisoformat)


def _outcome(value, stamp):
    if not isfinite(value):
        return _missing("nonfinite_return")
    return {"value": value, "reason": None, "mature_at": stamp}


def _price_reason(cell):
    if not cell or cell.reason:
        return cell.reason if cell else "no_visible_observation"
    if cell.basis == "total_return":
        return "nonpositive_wealth" if cell.value <= -1 else None
    if cell.value <= 0:
        return "nonpositive_price"
    return None


def _volatility(history):
    if not history:
        return None, "risk_warmup"
    if any(_price_reason(c) for c in history):
        return None, "missing_risk_history"
    returns = [b.value / a.value - 1 for a, b in zip(history, history[1:], strict=False)]
    if not all(map(isfinite, returns)):
        return None, "nonfinite_risk"
    sigma = ROLLING["rolling_std"](returns)
    return (sigma, None) if sigma > 0 else (None, "zero_risk")


@dataclass(frozen=True)
class LabelWindow:
    entry: Cell | None
    end: Cell | None
    buy: str
    sell: str
    status_times: tuple[str, ...] = ()

    def reason(self):
        if self.buy not in ("tradable", "sell_blocked"):
            return "entry:" + self.buy
        if reason := _price_reason(self.entry):
            return "entry:" + reason
        if self.sell not in ("tradable", "buy_blocked"):
            return "exit:" + self.sell
        if reason := _price_reason(self.end):
            return "exit:" + reason
        return None

    def mature_at(self):
        return _latest(self.entry.usable_at, self.end.usable_at, *self.status_times)

    def total_return(self):
        if reason := self.reason():
            return _missing(reason)
        # Cumulative decimal returns on a common base. Never add a cash leg.
        return _outcome((1 + self.end.value) / (1 + self.entry.value) - 1, self.mature_at())

    def excess(self, growth, stamp):
        if reason := self.reason():
            return _missing("benchmark:" + reason)
        return _outcome(growth - self.end.value / self.entry.value, _latest(stamp, self.mature_at()))

    def measure(self, policy, history, total, benchmark):
        if reason := self.reason():
            return {key: _missing(reason) for key in policy["metrics"]}
        growth = self.end.value / self.entry.value
        stamp = self.mature_at()
        outcomes = {}
        for key in policy["metrics"]:
            if key == "raw":
                result = _outcome(growth - 1, stamp)
            elif key == "log":
                result = _outcome(log(self.end.value) - log(self.entry.value), stamp)
            elif key == "net":
                fee = policy["transaction_cost_bps"] / 10_000
                slip = policy["slippage_bps"] / 10_000
                multiplier = (1 - fee) * (1 - slip) / ((1 + fee) * (1 + slip))
                result = _outcome(growth * multiplier - 1, stamp)
            elif key == "risk_adjusted":
                sigma, reason = _volatility(history)
                if reason:
                    result = _missing(reason)
                else:
                    ready = _latest(stamp, *(cell.usable_at for cell in history))
                    result = _outcome((growth - 1) / sigma, ready)
            elif key == "excess":
                result = benchmark.excess(growth, stamp)
            elif key == "total_return":
                result = total.total_return()
            else:
                raise ValueError("Unknown label metric")
            outcomes[key] = result
        return outcomes
