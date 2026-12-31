import pytest

from prajna.market.pit import observed_signal_clock, observed_signal_cutoff
from prajna.portfolio import Portfolio


def test_close_availability_before_strategy_and_halted_valuation():
    days = ["2025-01-02", "2025-01-03"]
    stamp = "2025-01-03T15:32:00+08:00"
    rows = [dict(session=days[i], symbol="A", field=field, value=value, available_at=stamp)
            for i, field, value in [(0, "etf_open", "8"), (0, "etf_close", "9"),
                                    (0, "suspended", False), (1, "suspended", True)]]
    grant = dict(symbols=["A"], calendar=days, period=0)
    data = dict(observations=rows, share_events=[], exploration_only=False)
    p = Portfolio(grant, data)
    for i, day in enumerate(days):
        with pytest.raises(PermissionError):
            p.decision_inputs(i, observed_signal_cutoff(day, observed_signal_clock()), 0)
    p = Portfolio(grant, dict(data, exploration_only=True))
    _, current = p.decision_inputs(0, observed_signal_cutoff(days[0], observed_signal_clock()), 0)
    assert current["same_session_bars"]["A"]["available_at"] == stamp
    history, inputs = p.decision_inputs(1, observed_signal_cutoff(days[1], observed_signal_clock()), 1)
    assert history["bars"][0]["rows"][0]["available_at"] == stamp
    assert not inputs["same_session_bars"]


def test_subset_requires_opt_in_and_full_declared_benchmark(tmp_path):
    import json

    from prajna.contracts import MonthlyEqualWeightBenchmark
    from prajna.portfolio import frozen_package

    pool = ["510300", "510500"]
    package = tmp_path / "PrajnaStrategies" / "subset"
    package.mkdir(parents=True)
    (package / "decision.py").write_text("def decide(context, state, params): return None, state")
    req = dict(universe=pool, market="cn_etf", data_kinds=["bars", "status"],
               frequency="1d", price_basis="unadjusted", history_range="auto")
    manifest = dict(strategy_id="subset", market="cn_etf", data_requirements=[req],
                    warmup_sessions=1, history_requirements={"bars": 1},
                    benchmark=MonthlyEqualWeightBenchmark(constituents=pool).to_json(),
                    execution_policy="actual-open-lot-v1", plugin_entrypoint="decision:decide",
                    schedule_policy={}, parameter_schema=dict(type="object", properties={}))

    def load(symbols):
        (package / "manifest.yaml").write_text(json.dumps(manifest))
        return frozen_package(tmp_path, symbols, "subset")

    with pytest.raises(PermissionError):
        load(pool[:1])
    req["allow_subset"] = True
    assert load(pool[:1])[2] == 1
    for invalid in [[], pool + ["510880"], ["510300", "510300"]]:
        with pytest.raises(PermissionError):
            load(invalid)
    manifest["benchmark"] = MonthlyEqualWeightBenchmark(constituents=["510300", "510880"]).to_json()
    with pytest.raises((PermissionError, ValueError)):
        load(pool[:1])
