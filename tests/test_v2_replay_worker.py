"""Public synthetic Discovery and restricted decision acceptance for replay workers."""

import json

import pytest
from test_v2_observed_discovery import (
    DAYS,
    MACOS,
    discover_observed,
    observed_discovery,
    sync_observed,
)
from test_v2_strategy_registry import workspace

pytestmark = [pytest.mark.isolation, MACOS]


def test_one_worker_per_discovery_consistent_fills_and_fresh_replay(observed_discovery):
    root, provider = observed_discovery
    snapshot = sync_observed(root, provider, "single")["dev_snapshot_id"]
    source = root / "PrajnaStrategies/single/strategy/decision.py"
    source.write_text("""
from prajna_core.contracts import TargetAllocationIntent

calls = 0
def decide(context, state, params):
    global calls
    calls += 1
    days = [] if state is None else state
    assert calls == len(days) + 1
    weights = {"513300": .5, "CASH": .5} if not days else None
    return TargetAllocationIntent(weights=weights), days + [context.signal_date]
""")
    first, results = discover_observed(root, "single", snapshot, "first")
    second, repeated = discover_observed(root, "single", snapshot, "second")
    assert results == repeated
    assert results["candidate_state"] == DAYS[:13]
    assert results["candidate"]["fills"][0]["quantity"] == 200
    for receipt in first, second:
        worker = receipt["worker"]
        assert worker["starts"] == 1 and worker["decisions"] == 13
        assert worker["total_seconds"] >= worker["init_seconds"] > 0
        assert worker["decision_seconds"] >= worker["max_day_seconds"] > 0
        stored = root / "PrajnaData/research_receipts" / (receipt["research_run"] + ".json")
        assert json.loads(stored.read_bytes())["worker"] == worker


def test_budget_failure_names_stage_releases_run_and_retries_without_stale_state(observed_discovery):
    from cli_helpers import module_cli
    from test_v2_auto_history_cli import DATA

    root, provider = observed_discovery
    snapshot = sync_observed(root, provider, "single")["dev_snapshot_id"]
    source = root / "PrajnaStrategies/single/strategy/decision.py"
    source.write_text("""
from prajna_core.contracts import TargetAllocationIntent
from time import sleep

sleep(.05)
def decide(context, state, params):
    sleep(.02)
    return TargetAllocationIntent(), (state or []) + [context.signal_date]
""")
    command = (DATA, "discover", "--strategy", "single", "--dev-snapshot", snapshot, "--run", "budget")
    for field, limit, stage in (
        ("init_seconds", .02, "initialization"),
        ("wall_seconds", .01, "decision"),
        ("total_seconds", .04, "replay"),
    ):
        failed = module_cli(*command, "--worker-limits", json.dumps({field: limit}), cwd=root)
        assert failed.returncode == 2 and failed.stdout, failed.stderr
        result = json.loads(failed.stdout)
        assert not result["backtest_completed"] and result["next_action"]
        budget = result["worker_limit"]
        assert (budget["stage"], budget["resource"], budget["limit"]) == (stage, field, limit)
        assert budget["used"] >= limit
        assert result["worker"]["limits"][field] == limit
        assert not (root / "PrajnaData/research_runs/budget").exists()
        assert not (root / "PrajnaData/research_receipts/budget.json").exists()
    receipt, replayed = discover_observed(root, "single", snapshot, "budget")
    assert receipt["worker"]["starts"] == 1
    assert replayed["candidate_state"] == DAYS[:13]


@pytest.mark.parametrize("field,limit,stage", [
    ("state_bytes", 8, "decision"),
    ("memory_bytes", 1024, "initialization"),
    ("cpu_seconds", .01, "decision"),
])
def test_replay_limits_are_measured_by_host(workspace, field, limit, stage):
    from test_v2_strategy_registry import context

    from prajna_core.adapters.decision_runtime import PackageDecision
    from prajna_core.registry import (
        PluginExecutionError,
        RestrictedRunner,
        RunnerLimits,
        load_package,
    )

    source = workspace / "demo_template/strategy/decision.py"
    source.write_text("""
from prajna_core.contracts import TargetAllocationIntent

def decide(context, state, params):
    return TargetAllocationIntent(), {"synthetic": sum(i*i for i in range(2_000_000))}
""")
    decision = PackageDecision(load_package(source.parent.parent),
                               runner=RestrictedRunner(RunnerLimits(**{field: limit})))
    with pytest.raises(PluginExecutionError, match=field) as caught:
        with decision.replay() as step:
            step(context(), None, history={"bars": [{"session": "2020-01-02"}, {"session": "2020-01-03"}]})
    detail = caught.value.detail
    assert detail["stage"] == stage and detail["used"] > detail["limit"] == limit


def test_failed_worker_reaped_and_replay_matches_daily_reference_across_parameters(workspace):
    import os

    from test_v2_decision_runtime import context

    from prajna_core.adapters.decision_runtime import PackageDecision
    from prajna_core.registry import PluginExecutionError, RestrictedRunner, load_package

    source = workspace / "demo_template/strategy/decision.py"
    source.write_text("""
from os import getpid
from prajna_core.contracts import TargetAllocationIntent

def decide(context, state, params):
    if state == "fail":
        raise RuntimeError("synthetic private message")
    if state == "identify":
        return TargetAllocationIntent(), getpid()
    weight = params.pop("cash_weight")
    state.append(context.signal_date)
    return TargetAllocationIntent(weights={"CASH": weight, "SYNTHETIC_ETF": 1-weight}), state
""")
    package = load_package(source.parent.parent)
    runner = RestrictedRunner()
    history = {"bars": [{"session": "2020-01-02"}, {"session": "2020-01-03"}]}
    first = PackageDecision(package, {"cash_weight": .25}, runner=runner)
    second = PackageDecision(package, {"cash_weight": .75}, runner=runner)
    dates = ["2020-01-06", "2020-01-07", "2020-01-08"]
    with pytest.raises(PluginExecutionError) as caught:
        with first.replay() as step:
            _, pid = step(context(dates[0]), "identify", history=history)
            step(context(dates[1]), "fail", history=history)
    assert "synthetic private message" not in str(caught.value)
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)

    for decision, expected in ((first, .25), (second, .75), (first, .25)):
        states = []
        with decision.replay() as step:
            for day in dates:
                intent, next_state = step(context(day), states, history=history)
                assert (intent, next_state) == decision(context(day), states, history=history)
                assert intent.weights["CASH"] == expected
                assert states == dates[:dates.index(day)]
                states = next_state
        assert states == dates
        assert runner.stats["starts"] == 1 and runner.stats["decisions"] == 3


def test_state_limit_binds_whole_worker_not_individual_decision_groups(observed_discovery):
    from cli_helpers import module_cli
    from test_v2_auto_history_cli import DATA
    from test_v2_observed_discovery import declare_observed_groups

    root, provider = observed_discovery
    package = root / "PrajnaStrategies/single"
    declare_observed_groups(package)
    (package / "strategy/decision.py").write_text("""
from prajna_core.contracts import TargetAllocationIntent

def decide(context, state, params):
    return TargetAllocationIntent(), "12345678"
""")
    snapshot = sync_observed(root, provider, "single")["dev_snapshot_id"]
    failed = module_cli(DATA, "discover", "--strategy", "single", "--dev-snapshot", snapshot,
                        "--run", "groups", "--worker-limits", '{"state_bytes":30}', cwd=root)
    assert failed.returncode == 2
    assert json.loads(failed.stdout)["worker_limit"] == {
        "stage": "decision", "resource": "state_bytes", "limit": 30, "used": 44,
    }


def test_observed_validation_budget_failure_retries_with_same_authorization(tmp_path):
    from test_v2_observed_validation import operator, research

    research(tmp_path)
    frozen = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "first")
    args = ("run", "--candidate", frozen["candidate_digest"], "--authorization-id", "synthetic-budget")
    failed = operator(tmp_path, *args, "--worker-limits", '{"state_bytes":8}', code=2)
    assert failed["stage"] == "validation_execution" and failed["use_retained"]
    assert (failed["scope"], failed["data_kind"]) == ("validation", "synthetic")
    assert failed["worker_limit"] == {"stage": "decision", "resource": "state_bytes", "limit": 8, "used": 12}
    assert "validation_receipt_id" not in failed
    completed = operator(tmp_path, *args)
    assert completed["status"] == "completed"
    assert operator(tmp_path, *args) == completed
