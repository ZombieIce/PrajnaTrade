"""Synthetic acceptance tests for the V2 decision runtime seam."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from prajna_core.contracts import DecisionContext, TargetAllocationIntent
from prajna_core.contracts.schema import digest
from prajna_core.market.decision_state import initial_transition_state, reduce_decision_state
from prajna_core.registry import RestrictedRunner, load_package
from prajnatrade import decision_window as v1
from prajnatrade.trading_status import ETF_SYMBOLS
from test_stateful_rebalance_cli import make_bars_and_derived

A, B, *_ = ETF_SYMBOLS


def test_transition_replays_v1_deferral_and_settlement_without_mutation():
    days = ["2024-02-01", "2024-02-02", "2024-02-05", "2024-03-01", "2024-04-01"]
    reason = [{"symbol": "511260", "reason": "derived_after_cutoff"}]
    expected = v1.initial_strategy_state()
    actual = initial_transition_state()
    assert actual == expected

    def apply(event):
        nonlocal actual
        before = deepcopy(actual)
        result = reduce_decision_state(actual, event)
        assert actual == before
        actual = result["state"]
        assert actual == expected
        return result["deferral_fields"]

    def pause(day, month_session):
        expected["active_deferral"] = v1.maybe_trigger_monthly_deferral(
            enabled=True, active_deferral=expected["active_deferral"],
            monthly_signal_cycle=expected["monthly_signal_cycle"], signal_date=day,
            sessions=days, pause_info={"reasons": reason},
        )
        apply({
            "kind": "monthly_paused", "session": day, "month_session": month_session,
            "scheduled_month_session": 1, "warmup_ready": True, "deferral_enabled": True,
            "deferral_reason": reason,
        })

    pause(days[0], 1)
    expected["monthly_signal_cycle"] = "2024-02"
    fields, expected["active_deferral"], expected["monthly_deferrals"] = v1.consume_monthly_deferral(
        active_deferral=expected["active_deferral"], monthly_deferrals=expected["monthly_deferrals"],
        purpose="monthly", signal_date=days[1], execution_date=days[2],
    )
    assert apply({"kind": "monthly_emitted", "session": days[1], "execution_date": days[2]}) == fields

    for ok, purpose, target, day in (
        (True, "monthly", {"511260": 0.2}, days[1]),
        (False, "rebalance", {"511260": 0.3}, days[2]),
        (True, "rebalance", {"511260": 0.2}, days[2]),  # Genuine zero-trade completion.
    ):
        attempt = {"status": "filled" if ok else "partial", "batch_complete": ok}
        (
            expected["rebalance_anchor_date"], expected["last_filled_target"],
            expected["last_monthly_filled_target"], expected["previous_order_attempted"],
        ) = v1.advance_rebalance_anchor(
            rebalance_anchor_date=expected["rebalance_anchor_date"],
            last_filled_target=expected["last_filled_target"],
            last_monthly_filled_target=expected["last_monthly_filled_target"], attempt=attempt,
            batch_ok=ok, signal_date=day, target_weights=target, purpose=purpose,
        )
        apply({
            "kind": "settled", "attempt": attempt, "batch_ok": ok, "signal_date": day,
            "target_weights": target, "purpose": purpose,
        })

    pause(days[2], 3)
    pause(days[3], 1)
    expected["active_deferral"], expected["monthly_deferrals"] = v1.close_month_end_deferral(
        expected["active_deferral"], expected["monthly_deferrals"],
        session=days[3], next_session=days[4],
    )
    apply({"kind": "session_closed", "session": days[3], "next_session": days[4]})
    assert [entry["status"] for entry in actual["monthly_deferrals"]] == ["executed", "not_executed"]


def context(day):
    return DecisionContext(
        signal_date=day, cash=10_000, shares={}, equity=10_000, month_session=1, week_start=False,
        rebalance_anchor_date=None, previous_order_attempted=None, last_filled_target=None,
        last_monthly_filled_target=None, prior_close_weights={"CASH": 1},
    )


@pytest.mark.isolation
def test_restricted_demo_produces_identical_daily_decisions():
    from prajna_core.adapters.a_share import PrajnaTradeAShareAdapter
    from prajna_core.adapters.decision_runtime import PackageDecision
    from prajna_core.adapters.ml4t_backtest import ML4TBacktestAdapter

    root = Path(__file__).resolve().parents[1] / "examples/strategies/demo_template"
    package = load_package(root)
    params = {"cash_weight": 0.75}
    runner = RestrictedRunner()
    runner.check_available()
    decision = PackageDecision(package, params, expected_identity=package.identity(params), runner=runner)
    ashare, ml4t = PrajnaTradeAShareAdapter(decision), ML4TBacktestAdapter(decision)
    state = {"example": ["unchanged"]}
    history = {"bars": [{"session": "2020-01-02", "close": 1}, {"session": "2020-01-03", "close": 2}]}

    a_state = m_state = state
    for month_session, day in enumerate(["2020-01-06", "2020-01-07", "2020-01-08"], start=1):
        daily_context = replace(context(day), month_session=month_session)
        a_intent, a_state = ashare.decide(daily_context, a_state, history=history)
        m_intent, m_state = ml4t.decide(daily_context, m_state, history=history)
        assert a_intent == m_intent
        assert digest([a_intent.to_legacy(), a_state]) == digest([m_intent.to_legacy(), m_state])
        assert a_intent.weights == {"CASH": 0.75, "SYNTHETIC_ETF": 0.25}
        assert a_state == m_state == state


def test_a_share_defers_only_the_signal_and_executes_recovery_at_the_next_open():
    from prajna_core.adapters.a_share import PrajnaTradeAShareAdapter

    days = ["2024-02-01", "2024-02-02", "2024-02-05", "2024-02-06"]
    data = make_bars_and_derived(days, late_close_days={days[0]})
    for bar in data["raw_bars"]:
        if bar["date"] == days[2] and bar["symbol"] == A:
            bar.update(open=12.0, high=14.0, close=14.0)

    def decide(context, state, *, history):
        if context.deferred_monthly:
            return TargetAllocationIntent(weights={A: 0.24, "CASH": 0.76}, purpose="monthly"), state + 1
        return TargetAllocationIntent(), state + 1

    replay = PrajnaTradeAShareAdapter(decide).run(
        data, "synthetic", "synthetic", partition_name="discovery", initial_cash=10_000,
        transaction_cost_bps=0, decision_policy={"version": "after-close-common-v1", "monthly_deferral": True},
        strategy_state=0,
    )
    assert list(replay.decisions) == days[1:3]
    assert replay.strategy_state == 2
    (fill,) = replay.receipt["fills"]
    assert (fill["date"], fill["raw_open"], fill["quantity"]) == (days[2], 12.0, 200.0)
    assert replay.platform_state["rebalance_anchor_date"] == days[1]
    (deferral,) = replay.platform_state["monthly_deferrals"]
    assert (deferral["scheduled_date"], deferral["actual_signal_date"], deferral["execution_date"]) == tuple(days[:3])
    assert replay.platform_state["monthly_deferrals"] == replay.receipt["monthly_deferrals"]


@pytest.mark.parametrize("unsupported", ["fixed_amounts", "purpose_orders", "monthly_deferral"])
def test_ml4t_rejects_unsupported_intents_without_rewriting_them(unsupported):
    from prajna_core.adapters.ml4t_backtest import ML4TBacktestAdapter

    daily_context = context("2024-02-02")
    if unsupported == "monthly_deferral":
        daily_context = replace(
            daily_context, deferred_monthly=True, monthly_deferral={"scheduled_date": "2024-02-01"},
        )
        intent = TargetAllocationIntent()
    elif unsupported == "fixed_amounts":
        intent = TargetAllocationIntent(weights={"CASH": 1}, fixed_amounts={A: 1000})
    else:
        intent = TargetAllocationIntent(purpose_orders={A: {"purpose": "core", "side": "buy", "amount": 1000}})

    def decide(context, state, *, history):
        return intent, state

    with pytest.raises(ValueError, match=unsupported):
        ML4TBacktestAdapter(decide).decide(daily_context, None)
