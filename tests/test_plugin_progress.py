from __future__ import annotations

import json
import shutil
from datetime import date, timedelta
from pathlib import Path

import pytest
from test_actual_open_cli import schema_v3_fixture
from test_shadow_feed_v3_valuation_cli import build_manual_tracking_release

from prajnatrade import experiment, shadow, snapshot
from prajnatrade.data import CASH, ETF_SYMBOLS
from prajnatrade.lot_execution import ACTUAL_OPEN_LOT_RULES
from prajnatrade.plugins import load_plugin_registry
from prajnatrade.snapshot_baseline import run_discovery_strategy
from prajnatrade.strategies import normalize_strategy_spec


@pytest.mark.parametrize("history_policy", [None, {"scoring_start": "2024-01-04"}])
@pytest.mark.parametrize(
    "changed_module",
    ["experiment.py", "snapshot.py", "snapshot_baseline.py", "decision_window.py",
     "shadow.py", "stock_dividends.py", "dividend_facts.py", "stock_income.py", "opening_account.py",
     "stock_validation.py", "research_loop.py"],
)
def test_legacy_etf_campaign_runtime_still_matches(history_policy, changed_module, monkeypatch):
    rules = {"version": "next-open-v1"}
    dependencies = experiment._runtime_components(
        execution_rules=rules, history_policy=history_policy
    )
    dependencies["snapshot.py"] = (
        "ffc302de86c1cc03772329434d8261784f06d1f4300407820cd631ffae7c6034"
    )
    dependencies["snapshot_baseline.py"] = (
        "2fcc21b5feb64285b487e0de3e0d0036062434b777ded86596f2e856e49c4a2f"
    )
    if history_policy is not None:
        dependencies["experiment.py"] = (
            "3d30832c2a4332bfefc67e826a493c2251d8ca16addffea10a6d77d1a4a4e337"
        )
    previous_runtime = experiment._fingerprint(dependencies)
    assert experiment.runtime_matches(
        previous_runtime, execution_rules=rules, history_policy=history_policy
    )
    assert experiment.runtime_identity(
        execution_rules=rules, history_policy=history_policy, compatible_with=previous_runtime
    ) == previous_runtime
    old_read = Path.read_bytes
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda path: old_read(path) + b"\n# changed" if path.name == changed_module
        else old_read(path),
    )
    assert not experiment.runtime_matches(
        previous_runtime, execution_rules=rules, history_policy=history_policy
    )
    assert experiment.runtime_identity(
        execution_rules=rules, history_policy=history_policy, compatible_with=previous_runtime
    ) != previous_runtime


def test_legacy_etf_lot_runtime_rejects_lot_source_drift(monkeypatch):
    rules = {"version": ACTUAL_OPEN_LOT_RULES}
    dependencies = experiment._runtime_components(execution_rules=rules)
    dependencies["lot_execution.py"] = (
        "107b28bcfeef1fe90b7c0b0aee273972e4e297abab5c4947b8e7790ba73d3a90"
    )
    previous_runtime = experiment._fingerprint(dependencies)
    assert experiment.runtime_matches(previous_runtime, execution_rules=rules)
    old_read = Path.read_bytes
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda path: old_read(path) + b"\n# changed" if path.name == "lot_execution.py"
        else old_read(path),
    )
    assert not experiment.runtime_matches(previous_runtime, execution_rules=rules)


def test_old_stateful_runtime_does_not_claim_compatibility():
    rules = {"version": ACTUAL_OPEN_LOT_RULES}
    dependencies = experiment._runtime_components(execution_rules=rules)
    dependencies["snapshot_baseline.py"] = (
        "2fcc21b5feb64285b487e0de3e0d0036062434b777ded86596f2e856e49c4a2f"
    )
    assert not experiment.runtime_matches(experiment._fingerprint(dependencies), execution_rules=rules)


def test_historical_plugin_progress_uses_actual_partial_and_unfilled_orders():
    payload = schema_v3_fixture(6)
    payload["corporate_actions"] = []
    for row in payload["raw_bars"]:
        row.update(open=10.0, high=10.0, low=10.0, close=10.0, volume=10_000.0)

    def strategy(history, state):
        private = state["plugin_state"]
        remaining = private.get("remaining", 4000.0)
        for settlement in state["settlements"]:
            remaining -= sum(fill["quantity"] * fill["price"] for fill in settlement["fills"])
        return {
            "weights": {CASH: 1.0},
            "fixed_amounts": {ETF_SYMBOLS[0]: remaining / 2, ETF_SYMBOLS[1]: remaining / 2},
            "plugin_state": {"remaining": remaining},
        }

    def run():
        return run_discovery_strategy(
            payload, "a" * 64, "b" * 64, strategy,
            signal_window_sessions=1, initial_cash=2500.0,
            transaction_cost_bps=0.0, slippage_bps=0.0,
            execution_rule_version=ACTUAL_OPEN_LOT_RULES,
        )

    result = run()
    assert result == run()
    assert [attempt["status"] for attempt in result["order_attempts"][:2]] == [
        "partially_filled", "not_filled"
    ]
    assert sum(fill["quantity"] for fill in result["fills"]) == 200.0
    assert result["strategy_state"]["plugin_state"] == {"remaining": 2000.0}


def test_unacknowledged_feedback_survives_no_signal_and_context_mutation():
    payload = schema_v3_fixture(5)
    payload["corporate_actions"] = []
    for row in payload["raw_bars"]:
        row.update(open=10.0, high=10.0, low=10.0, close=10.0, volume=10_000.0)
    calls = []

    def strategy(history, state):
        calls.append((state["plugin_state"].copy(), len(state["settlements"])))
        state["shares"][ETF_SYMBOLS[0]] = 99999
        if len(calls) == 1:
            return {
                "weights": {CASH: 1.0},
                "fixed_amounts": {ETF_SYMBOLS[0]: 1000.0},
                "plugin_state": {"count": 1},
            }
        state["plugin_state"]["count"] = 999
        if len(calls) == 2:
            state["settlements"].clear()
            return None
        return {"weights": None, "plugin_state": {"count": len(state["settlements"])}}

    result = run_discovery_strategy(
        payload, "a" * 64, "b" * 64, strategy,
        signal_window_sessions=1, initial_cash=2000.0,
        transaction_cost_bps=0.0, slippage_bps=0.0,
        execution_rule_version=ACTUAL_OPEN_LOT_RULES,
    )
    assert calls[:3] == [({}, 0), ({"count": 1}, 1), ({"count": 1}, 1)]
    assert result["fills"][0]["quantity"] == 100
    assert result["equity_curve"][-1]["cash"] == 1000.0
    assert result["equity_curve"][-1]["nav"] == 2000.0


@pytest.mark.parametrize("private", [{"bad": float("nan")}, {"bad": object()}, {1: "bad"}])
def test_invalid_private_state_fails_closed(private):
    payload = schema_v3_fixture(3)

    def strategy(history, state):
        return {"weights": None, "plugin_state": private}

    with pytest.raises(ValueError):
        run_discovery_strategy(
            payload, "a" * 64, "b" * 64, strategy,
            signal_window_sessions=1, initial_cash=2000.0,
            execution_rule_version=ACTUAL_OPEN_LOT_RULES,
        )


@pytest.mark.parametrize(
    "failpoint", ["shadow_after_compute_before_commit", "shadow_after_commit_before_report"]
)
def test_shadow_progress_uses_actual_fills(tmp_path, monkeypatch, failpoint):
    monkeypatch.setattr(snapshot, "_store_path", lambda path: path.resolve())
    payload = schema_v3_fixture(6)
    dates = [row["date"] for row in payload["calendar"]]
    mapped = {
        old: (date(2099, 1, 1) + timedelta(days=index)).isoformat()
        for index, old in enumerate(dates)
    }
    for row in payload["calendar"]:
        row["date"] = mapped[row["date"]]
    for row in payload["raw_bars"]:
        row["date"] = mapped[row["date"]]
        row.update(open=10.0, high=10.0, low=10.0, close=10.0, volume=10_000.0)
        row["open_available_at"] = f"{row['date']}T09:30:00+08:00"
        row["close_available_at"] = f"{row['date']}T15:00:00+08:00"
        row["available_at"] = row["open_available_at"]
    for row in payload["derived"]:
        row["date"] = mapped[row["date"]]
        row["available_at"] = f"{row['date']}T15:00:00+08:00"
    payload["corporate_actions"] = []
    payload["symbols"] = list(ETF_SYMBOLS)
    payload["data_kind"] = "synthetic"
    sessions = list(mapped.values())
    feed = tmp_path / "feed.json"
    feed.write_text(json.dumps(payload), encoding="utf-8")
    plugin = tmp_path / "strategy.py"
    plugin.write_text(
        """\
from prajnatrade.data import CASH, ETF_SYMBOLS

def make_plugin(parameters):
    def strategy(history, state):
        remaining = state["plugin_state"].get("remaining", 4000.0)
        for settlement in state["settlements"]:
            remaining -= sum(fill["quantity"] * fill["price"] for fill in settlement["fills"])
        return {
            "weights": {CASH: 1.0},
            "fixed_amounts": {ETF_SYMBOLS[0]: remaining / 2, ETF_SYMBOLS[1]: remaining / 2},
            "plugin_state": {"remaining": remaining},
        }
    return strategy
""",
        encoding="utf-8",
    )
    config = tmp_path / "plugins.json"
    config.write_text(json.dumps({
        "plugins": [{"family": "progress", "entrypoint": "strategy.py:make_plugin"}]
    }), encoding="utf-8")
    registry = load_plugin_registry(plugin_config=config)
    strategy = normalize_strategy_spec(
        {"family": "progress", "parameters": {}}, plugin_registry=registry
    )
    store = tmp_path / "store"
    release_id = build_manual_tracking_release(
        store, sessions, execution_rules=ACTUAL_OPEN_LOT_RULES, initial_cash=2500,
        strategy=strategy,
    )["release_id"]
    other_id = build_manual_tracking_release(
        store, sessions, execution_rules=ACTUAL_OPEN_LOT_RULES, initial_cash=1500,
        strategy=strategy,
    )["release_id"]

    ledger = tmp_path / "ledger"
    report, blocked = shadow.update(
        ledger, store, feed, sessions[2], [release_id, other_id], plugin_config=config
    )
    assert not blocked, report
    reference = tmp_path / "reference"
    shutil.copytree(ledger, reference)
    report, blocked = shadow.update(
        reference, store, feed, sessions[3], [release_id], plugin_config=config
    )
    assert not blocked, report
    monkeypatch.setenv("PRAJNATRADE_TEST_FAILPOINT", failpoint)
    with pytest.raises(shadow.ShadowFaultInjection):
        shadow.update(ledger, store, feed, sessions[3], [release_id], plugin_config=config)
    monkeypatch.delenv("PRAJNATRADE_TEST_FAILPOINT")
    report, blocked = shadow.update(
        ledger, store, feed, sessions[3], [release_id], plugin_config=config
    )
    assert not blocked, report
    assert report["versions"][0]["status"] == (
        "committed_with_anomalies"
        if failpoint == "shadow_after_compute_before_commit"
        else "already_committed"
    )
    expected = shadow.Ledger(reference, read_only=True)
    actual = shadow.Ledger(ledger, read_only=True)
    try:
        assert actual.verified_day(release_id, sessions[3])["result"] == (
            expected.verified_day(release_id, sessions[3])["result"]
        )
        assert actual.verified_day(other_id, sessions[2])["result"] == (
            expected.verified_day(other_id, sessions[2])["result"]
        )
    finally:
        actual.close()
        expected.close()
    report, blocked = shadow.update(
        ledger, store, feed, sessions[4], [release_id], plugin_config=config
    )
    assert not blocked, report
    report, blocked = shadow.update(
        ledger, store, feed, sessions[4], [other_id], plugin_config=config
    )
    assert not blocked, report
    database = shadow.Ledger(ledger, read_only=True)
    try:
        filled_day = database.verified_day(release_id, sessions[3])["result"]
        day = database.verified_day(release_id, sessions[4])["result"]
        other_day = database.verified_day(other_id, sessions[4])["result"]
    finally:
        database.close()
    assert day["cash"] == pytest.approx(500.0)
    assert len(filled_day["fills"]) == 2
    assert day["fills"] == []
    assert day["strategy_state"]["plugin_state"] == {"remaining": 2000.0}
    assert other_day["strategy_state"]["plugin_state"] == {"remaining": 4000.0}
    assert other_day["cash"] == pytest.approx(1500.0)
