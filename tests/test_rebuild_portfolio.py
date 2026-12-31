"""Synthetic close windows and feedback, with no external strategy or authorized workspace."""
import json
from decimal import Decimal

import pytest

from prajna.decision import decide, settled
from prajna.engine import initial, step
from prajna.portfolio import Portfolio
from prajna.contracts import TargetAllocationIntent
from prajna.market.pit import observed_signal_clock, observed_signal_cutoff, session_cutoff

DAYS = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]


def panel():
    facts = []
    for i, day in enumerate(DAYS):
        facts.append(dict(session=day, field="suspended", unit="flag", symbol="A", value=i == 2))
        if i == 2:
            continue
        for field in ("etf_open", "etf_close"):
            facts.append(dict(session=day, field=field, symbol="A", value="10" if i < 2 else "5",
                              effective_at=session_cutoff(day, opening=True).isoformat(), grade="L3",
                              reason="daily_price_exploration_assumption", state="observed", unit="CNY/unit",
                              revision=None, replaces=None, source="baostock-public-daily",
                              release=dict(kind="exploratory_assumption", lower=None, upper=None, precision="unknown",
                                           basis="daily_bar_after_close_for_exploration")))
    event = dict(effective_date=DAYS[2], symbol="A", ratio="2", full_day_halt=True)
    return Portfolio(dict(symbols=["A"], calendar=DAYS, period=1), dict(observations=facts, share_events=[event]))


def test_event_is_not_known_before_conversion_and_missing_quote_is_not_a_bar():
    p = panel()
    cutoff = observed_signal_cutoff(DAYS[1], observed_signal_clock())
    _, old = p.decision_inputs(0, cutoff, 1)
    assert old["same_session_valuations"]["A"]["price"] == 10
    assert p.mark("A", 1, None)["price"] == Decimal(5)
    history, new = p.decision_inputs(2, observed_signal_cutoff(DAYS[3], observed_signal_clock()), 2)
    assert history["bars"][-1]["rows"] == []
    assert [m["marks"]["A"]["price"] for m in new["valuation_history"]] == [5, 5]
    with pytest.raises(PermissionError):
        p.decision_inputs(1, cutoff, 1)


def test_decision_and_settled_state_follow_actual_completion():
    def callback(context, state, *, history):
        assert context.signal_date == DAYS[1] and state is None
        assert history["bars"][0]["session"] == DAYS[0]
        return TargetAllocationIntent(weights={"A": 1}), {"chosen": 1}

    p = panel()
    book = step(initial(lot=100), DAYS[1], "close", {})
    cutoff = observed_signal_cutoff(DAYS[1], observed_signal_clock())
    weights, memory = decide(p, 0, cutoff, 1, book, callback)
    assert Decimal(weights["A"]) == 1
    book["pending"] = weights
    book.pop("no_decision")
    opening = step(book, DAYS[2], "open", {}, suspended={"A": 5})
    retry = settled(memory, opening)
    assert retry["transition"]["rebalance_anchor_date"] is None and retry["pending"]
    paused = dict(opening, paused=True, day=DAYS[3])
    paused.pop("remaining")
    assert settled(retry, paused) == retry
    again = step(opening, DAYS[2], "close", {}, retry=True)
    final = settled(retry, step(again, DAYS[3], "open", {"A": 6}))
    assert final["transition"]["rebalance_anchor_date"] == DAYS[1]
    assert final["pending"] is None


def test_strategy_and_lookback_follow_package_declarations(tmp_path):
    from prajna.portfolio import frozen_package
    from prajna.contracts import MonthlyEqualWeightBenchmark

    symbols = ["510300", "510500"]
    for strategy, count in (("short_window", 3), ("long_window", 17)):
        root = tmp_path / "PrajnaStrategies" / strategy
        root.mkdir(parents=True)
        requirement = dict(universe=symbols, market="cn_etf", data_kinds=["bars", "status"],
                           frequency="1d", price_basis="unadjusted", history_range="auto")
        manifest = dict(strategy_id=strategy, market="cn_etf", data_requirements=[requirement],
                        warmup_sessions=count, history_requirements={"bars": count},
                        benchmark=MonthlyEqualWeightBenchmark(constituents=symbols).to_json(),
                        execution_policy="actual-open-lot-v1", plugin_entrypoint="decision:decide",
                        schedule_policy={}, parameter_schema=dict(type="object", properties={
                            "window": dict(type="integer", minimum=2, default=count)}))
        (root / "manifest.yaml").write_text(json.dumps(manifest))
        (root / "decision.py").write_text("def decide(context, state, params): return None, state")
        loaded, params, actual = frozen_package(tmp_path, symbols, strategy)
        assert loaded.manifest.strategy_id == strategy and params["window"] == actual == count
        _, changed, history = frozen_package(tmp_path, symbols, strategy, {"window": 2})
        assert changed["window"] == 2 and history == count
        with pytest.raises(ValueError):
            frozen_package(tmp_path, symbols, strategy, {"window": count + 1})
        with pytest.raises(PermissionError):
            frozen_package(tmp_path, symbols + ["510880"], strategy)
    with pytest.raises(ValueError):
        frozen_package(tmp_path, symbols, "../short_window")
