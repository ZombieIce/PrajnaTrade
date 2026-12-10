import json

import pytest

from prajna_core.contracts.decision import (
    DecisionContext,
    TargetAllocationIntent,
    decide_json,
)
from prajnatrade.decision_window import build_strategy_state, parse_strategy_output

POOL = ("600000", "600001")
SESSION = "2026-01-05"


@pytest.mark.parametrize(
    "output",
    [
        None,
        {"weights": None},
        {"600000": "0.5", "CASH": 0.5},
        {"weights": {"CASH": 1}, "purpose": "monthly", "cycle": "2025-12"},
        {"weights": {"600001": 1}, "purpose": "risk_control", "fixed_amounts": {"600001": 500}},
        {"weights": {"600000": 1}, "purpose": "initial"},
        {
            "purpose_orders": {
                "600000": {"purpose": "core", "side": "buy", "amount": 500},
                "600001": {"purpose": "swing", "side": "sell", "amount": 100},
            },
            "plugin_state": {"seen": True},
        },
    ],
)
def test_intent_preserves_v1_decision_after_json_round_trip(output):
    intent = TargetAllocationIntent.from_legacy(output, signal_date=SESSION, symbols=POOL)
    decoded = TargetAllocationIntent.from_legacy(
        json.loads(json.dumps(intent.to_legacy())), signal_date=SESSION, symbols=POOL
    )
    assert parse_strategy_output(decoded.to_legacy(), signal_date=SESSION, symbols=POOL) == (
        parse_strategy_output(output, signal_date=SESSION, symbols=POOL)
    )


@pytest.mark.parametrize(
    "output",
    [
        {"weights": {"CASH": 1}, "quantity": 100},
        {"purpose_orders": {"600000": {"purpose": "core", "side": "buy", "quantity": 100}}},
        {"weights": {"CASH": 0.8}},
        {"weights": {"CASH": 1}, "purpose": "unknown"},
        {"weights": {"CASH": 1}, "fixed_amounts": {"CASH": 10}},
    ],
)
def test_intent_rejects_quantities_and_invalid_allocations(output):
    with pytest.raises(ValueError):
        TargetAllocationIntent.from_legacy(output, signal_date=SESSION, symbols=POOL)


def test_decision_json_keeps_platform_context_read_only_and_state_separate():
    attempt = {"metadata": {"codes": ["partial"]}}
    legacy = build_strategy_state(
        sessions=("2026-01-02", SESSION),
        signal_date=SESSION, cash=-10, equity=1000,
        shares={"600000": 0},
        previous_order_attempted=attempt,
        prior_close_weights={"600000": 1.01, "CASH": -0.01},
        history_windows={"daily": ["2026-01-02"]},
        symbols=("600000",),
    )
    context = DecisionContext(
        **legacy,
        calendar_cursors={"next_session": "2026-01-06"},
    )
    assert {key: context.to_json()[key] for key in legacy} == legacy
    attempt["metadata"]["codes"].clear()
    assert json.loads(json.dumps(context.to_json()))["previous_order_attempted"] == {
        "metadata": {"codes": ["partial"]}
    }

    def decide(context, strategy_state, params):
        with pytest.raises(TypeError):
            context.shares["600000"] = 10
        return TargetAllocationIntent(weights={"CASH": 1}), {
            "count": strategy_state["count"] + params["step"]
        }

    state = {"count": 0}
    result = decide_json(decide, context, state, {"step": 1})
    assert json.loads(json.dumps(result, allow_nan=False)) == [
        {"weights": {"CASH": 1.0}, "purpose": "rebalance"},
        {"count": 1},
    ]
    assert state == {"count": 0}
    with pytest.raises(ValueError, match="finite"):
        decide_json(decide, context, state, {"step": float("nan")})
    with pytest.raises(ValueError, match="string keys"):
        decide_json(lambda *_: (TargetAllocationIntent(), {1: 2}), context, {}, {})
