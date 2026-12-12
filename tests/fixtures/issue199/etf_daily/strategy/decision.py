"""Cash-only starting point; replace during Development-only Discovery."""

from prajna_core.contracts import TargetAllocationIntent


def decide(context, strategy_state, params):
    return TargetAllocationIntent(weights={"CASH": 1}), strategy_state
