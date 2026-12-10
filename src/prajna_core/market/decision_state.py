"""Pure platform transitions, independent of plugin state and broker accounting."""

from copy import deepcopy

from prajna_core.contracts import (
    DecisionTransition,
    DecisionTransitionEvent,
    DecisionTransitionState,
)
from prajna_core.contracts.schema import JsonValue


def initial_transition_state() -> DecisionTransitionState:
    return {
        "rebalance_anchor_date": None,
        "last_filled_target": None,
        "last_monthly_filled_target": None,
        "previous_order_attempted": None,
        "monthly_signal_cycle": None,
        "active_deferral": None,
        "monthly_deferrals": [],
    }


def reduce_decision_state(
    state: DecisionTransitionState, event: DecisionTransitionEvent, /
) -> DecisionTransition:
    """Apply one observed scheduling or settlement event to detached state."""
    updated = deepcopy(state)
    active = updated["active_deferral"]
    fields: dict[str, JsonValue] = {}
    match event["kind"]:
        case "settled":
            updated["previous_order_attempted"] = deepcopy(event["attempt"])
            if event["batch_ok"]:
                updated["rebalance_anchor_date"] = event["signal_date"]
                updated["last_filled_target"] = dict(event["target_weights"])
                if updated["last_monthly_filled_target"] is None or event["purpose"] == "monthly":
                    updated["last_monthly_filled_target"] = dict(event["target_weights"])
        case "monthly_paused":
            day = event["session"]
            if (
                event["deferral_enabled"] and event["warmup_ready"] and active is None
                and updated["monthly_signal_cycle"] != day[:7]
                and event["month_session"] == event["scheduled_month_session"]
            ):
                updated["active_deferral"] = {
                    "cycle": day[:7], "scheduled_date": day,
                    "deferral_reason": deepcopy(event["deferral_reason"]),
                }
        case "monthly_emitted":
            day = event["session"]
            updated["monthly_signal_cycle"] = day[:7]
            if active is not None and active["cycle"] == day[:7]:
                fields = {
                    "scheduled_date": active["scheduled_date"], "actual_signal_date": day,
                    "deferral_reason": active["deferral_reason"],
                }
                updated["monthly_deferrals"].append({
                    **deepcopy(fields), "cycle": day[:7], "execution_date": event["execution_date"],
                    "status": "executed",
                })
                updated["active_deferral"] = None
        case "session_opened" | "session_closed" | "replay_ended":
            if active is not None:
                if event["kind"] == "session_opened":
                    expired = active["cycle"] != event["session"][:7]
                elif event["kind"] == "session_closed":
                    cycle = event["session"][:7]
                    next_session = event["next_session"]
                    expired = (
                        active["cycle"] == cycle
                        and next_session is not None and next_session[:7] != cycle
                    )
                else:
                    expired = True
                if expired:
                    updated["monthly_deferrals"].append({
                        **active, "actual_signal_date": None, "status": "not_executed",
                    })
                    updated["active_deferral"] = None
        case _:
            raise ValueError("Unknown decision transition event")
    return {"state": updated, "deferral_fields": fields}
