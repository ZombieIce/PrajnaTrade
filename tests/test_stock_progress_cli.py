"""Verify private strategy progress against the trusted stock account offline."""

import json
import shutil
from pathlib import Path

import pytest
from cli_helpers import cli, cli_env, ok, write_json
from test_shadow_cli import report_days
from test_shadow_feed_v3_valuation_cli import build_manual_tracking_release
from test_stock_discovery_cli import stock_snapshot

from prajnatrade.plugins import load_plugin_registry
from prajnatrade.strategies import normalize_strategy_spec

SYMBOL = "600001"
PLUGIN = """\
def make(parameters):
    def strategy(history, state):
        symbol = "600001"
        day = int(state["signal_date"][-2:])
        if day == 6:
            state["plugin_state"]["remaining"] = 0
        if day > 5:
            return None

        private = state["plugin_state"]
        remaining = private.get("remaining")
        observed = private.get("settled", [])
        if day in (4, 5):
            settlement, = state["settlements"]
            fills = settlement["fills"]
            remaining -= sum(fill["quantity"] * fill["price"] for fill in fills)
            observed.append(settlement["attempt"]["status"])
            assert state["shares"][symbol] == 900
            assert state["purpose_positions"][symbol] == {"core": 900, "swing": 0}
            # Plugin input is disposable; only its returned intent and private state may take effect.
            state["previous_order_attempted"]["lot_orders"][0]["unfilled_quantity"] = 0
            state["previous_order_attempted"]["unfilled"].clear()
            state["settlements"].clear()
            state["cash"] = 0
            state["shares"][symbol] = 0
            state["purpose_positions"][symbol]["core"] = 0
            state["acquisition_lots"][symbol][0]["quantity"] = 0

        if day == 3:
            remaining = parameters["budget"]
        progress = {"remaining": remaining, "settled": observed}
        if day == 5:
            return {"weights": None, "plugin_state": progress}
        purpose, side, amount = {
            1: ("core", "buy", 9005),
            2: ("swing", "buy", 1001),
            3: ("swing", "sell", remaining),
            4: ("swing", "sell", remaining),
        }[day]
        return {
            "purpose_orders": {symbol: {"purpose": purpose, "side": side, "amount": amount}},
            "plugin_state": progress,
        }
    return strategy
"""


@pytest.fixture
def stock_progress(tmp_path: Path) -> dict:
    payload = stock_snapshot()
    payload["stock_pool"]["securities"][0]["lot_size"] = 100
    for kind in ("calendar", "raw_bars", "derived"):
        for row in payload[kind]:
            row["date"] = row["date"].replace("2024", "2099")
            if kind == "raw_bars":
                row.update(open=10.0, high=10.0, low=10.0, close=10.0)
            elif kind == "derived":
                row["value"] = 10.0
    for metadata in (*payload["sources"].values(), *payload["symbol_coverage"].values()):
        for field in ("coverage_start", "coverage_end", "start", "end"):
            if field in metadata:
                metadata[field] = metadata[field].replace("2024", "2099")
    snapshots = tmp_path / "snapshots"
    snapshot_id = ok(cli(
        "snapshot", "seal", "--store", str(snapshots),
        "--input", str(write_json(tmp_path / "snapshot.json", payload)),
    ))["snapshot_id"]
    project = ("--project", str(tmp_path / "project"))
    ok(cli("project", "init", *project))
    (tmp_path / "progress.py").write_text(PLUGIN, encoding="utf-8")
    config = write_json(tmp_path / "plugins.json", {
        "plugins": [{"family": "stock_progress", "entrypoint": "progress.py:make"}],
    })
    ok(cli("plugin", "register", *project, "--plugin-config", str(config)))
    campaign = ok(cli(
        "campaign", "create", *project, "--store", str(snapshots), "--snapshot-id", snapshot_id,
        "--attempts", "2", "--max-seconds", "30", "--initial-cash", "20000",
        "--transaction-cost-bps", "5",
    ))
    return {
        "sessions": [row["date"] for row in payload["calendar"]],
        "project": project,
        "config": config,
        "campaign": campaign,
        "snapshot_id": snapshot_id,
        "snapshots": snapshots,
    }


def _assert_settlements(attempts: list[dict], *, budget: int = 3000) -> None:
    assert [attempt["status"] for attempt in attempts] == [
        "partially_filled", "not_filled",
    ]
    for attempt, requested, filled in zip(attempts, (budget, budget - 1000), (100, 0), strict=True):
        order, = attempt["lot_orders"]
        assert order["position_purpose"] == "swing"
        assert order["target_executable_quantity"] == requested / 10
        assert order["actual_filled_quantity"] == filled
        assert order["unfilled_quantity"] == requested / 10 - filled
        assert order["unfilled_amount"] == requested - filled * 10
        assert attempt["unfilled"] == [{
            "symbol": SYMBOL, "reason": "purpose_quantity_limit",
            "target_executable_lots": requested / 1000, "actual_filled_lots": filled / 100,
            "shortfall_lots": (requested / 10 - filled) / 100,
        }]


def test_stock_private_progress_replays_in_discovery(tmp_path: Path, stock_progress: dict) -> None:
    campaign_id = stock_progress["campaign"]["campaign_id"]
    project = stock_progress["project"]

    def submit(submission: str) -> dict:
        request = write_json(tmp_path / f"{submission}.json", {
            "schema_version": 1, "campaign_id": campaign_id, "submission_id": submission,
            "hypothesis": "Retry the unfilled part of a staged swing sale",
            "strategy": {"family": "stock_progress"}, "parameters": {"budget": 3000},
        })
        receipt = ok(cli("experiment", "submit", *project, "--input", str(request), agent=True))
        assert receipt["status"] == "succeeded", receipt.get("error")
        return receipt

    first, repeat = submit("first"), submit("repeat")
    assert first["fingerprints"] == repeat["fingerprints"]
    historical = first["discovery"]
    assert historical == repeat["discovery"]
    _assert_settlements(historical["order_attempts"][2:])
    sessions = stock_progress["sessions"]
    assert [(fill["date"], fill["side"], fill["quantity"]) for fill in historical["fills"]] == [
        (sessions[1], "buy", 900), (sessions[2], "buy", 100), (sessions[3], "sell", 100),
    ]
    assert historical["strategy_state"]["plugin_state"] == {
        "remaining": 2000, "settled": ["partially_filled", "not_filled"],
    }
    assert historical["strategy_state"]["plugin_settlements"] == []
    assert historical["equity_curve"][-1]["cash"] == 10994.5
    assert historical["equity_curve"][-1]["purpose_positions"][SYMBOL] == {"core": 900, "swing": 0}
    print(json.dumps({
        "discovery_experiments": [first["experiment_id"], repeat["experiment_id"]],
        "snapshot_id": stock_progress["snapshot_id"],
        "terminal_private_state": historical["strategy_state"]["plugin_state"],
    }))


def test_stock_private_progress_recovers_with_shadow_ledger(tmp_path: Path, stock_progress: dict) -> None:
    config = stock_progress["config"]
    snapshot_id = stock_progress["snapshot_id"]
    snapshots = stock_progress["snapshots"]
    sessions = stock_progress["sessions"][:6]
    store = tmp_path / "releases"
    registry = load_plugin_registry(plugin_config=config)

    def tracking_version(budget: int) -> str:
        strategy = normalize_strategy_spec(
            {"family": "stock_progress", "parameters": {"budget": budget}},
            plugin_registry=registry,
        )
        return build_manual_tracking_release(
            store, sessions, strategy=strategy, rules=stock_progress["campaign"]["execution_rules"],
            initial_cash=20000, transaction_cost_bps=5, signal_window_sessions=1,
            snapshot_id=snapshot_id,
        )["release_id"]

    first, other = tracking_version(3000), tracking_version(2000)
    assert first != other
    feed = tmp_path / "feed.json"
    ok(cli("shadow", "export-feed", "--store", str(snapshots), "--snapshot-id", snapshot_id,
           "--through-date", sessions[-1], "--output", str(feed)))

    def update_args(ledger: Path, day: str, *versions: str) -> list[str]:
        return [
            "shadow", "update", "--store", str(store), "--ledger", str(ledger),
            "--corrections-store", str(snapshots), "--plugin-config", str(config),
            "--data", str(feed), "--date", day,
            *(arg for version in versions for arg in ("--release-id", version)),
        ]

    def update(ledger: Path, day: str, *versions: str) -> list[dict]:
        updated = ok(cli(*update_args(ledger, day, *versions)))["versions"]
        assert len(updated) == len(versions)
        assert all(entry["committed_date"] == day for entry in updated), updated
        return updated

    def audit(ledger: Path, version: str) -> list[dict]:
        return report_days(ledger, version, tmp_path / f"{ledger.name}-{version[:8]}.json")

    def evidence(days: list[dict]) -> list[dict]:
        # Fresh commits have new persistence times, which also change downstream input hashes.
        results = []
        for entry in days:
            result = {key: value for key, value in entry["result"].items() if key != "input_hash"}
            result["orders"] = [
                {key: value for key, value in order.items() if key != "persisted_at"}
                for order in result["orders"]
            ]
            results.append(result)
        return results

    prefix = tmp_path / "prefix"
    update(prefix, sessions[2], first, other)
    prior = audit(prefix, first)
    other_prior = audit(prefix, other)
    assert prior[-1]["result"]["strategy_state"]["plugin_state"] == {
        "remaining": 3000, "settled": [],
    }
    assert other_prior[-1]["result"]["strategy_state"]["plugin_state"] == {
        "remaining": 2000, "settled": [],
    }
    reference = tmp_path / "reference"
    shutil.copytree(prefix, reference)
    uninterrupted, = update(reference, sessions[3], first)
    update(reference, sessions[5], first, other)
    expected = audit(reference, first)
    expected_other = audit(reference, other)
    assert [entry["date"] for entry in expected] == sessions

    recoveries = {}
    for boundary, committed in (
        ("shadow_after_compute_before_commit", False),
        ("shadow_after_commit_before_report", True),
    ):
        ledger = tmp_path / boundary
        shutil.copytree(prefix, ledger)
        interrupted = cli(
            *update_args(ledger, sessions[3], first),
            env=cli_env(PRAJNATRADE_TEST_FAILPOINT=boundary),
        )
        assert interrupted.returncode == 1
        assert f"shadow test failpoint reached: {boundary}" in interrupted.stderr
        after_failure = audit(ledger, first)
        if committed:
            assert after_failure[:-1] == prior
            assert after_failure[-1]["result"] == expected[3]["result"]
        else:
            assert after_failure == prior
        assert audit(ledger, other) == other_prior

        recovered, = update(ledger, sessions[3], first)
        assert recovered["status"] == ("already_committed" if committed else uninterrupted["status"])
        assert recovered["result_hash"] == uninterrupted["result_hash"]
        after_retry = audit(ledger, first)
        assert after_retry[:-1] == prior
        assert after_retry[-1]["result"] == expected[3]["result"]
        reread, = update(ledger, sessions[3], first)
        assert reread["status"] == "already_committed"
        assert audit(ledger, first) == after_retry
        assert audit(ledger, other) == other_prior

        update(ledger, sessions[5], first)
        assert evidence(audit(ledger, first)) == evidence(expected)
        assert audit(ledger, other) == other_prior
        update(ledger, sessions[5], other)
        assert evidence(audit(ledger, other)) == evidence(expected_other)
        recoveries[boundary] = recovered["status"]

    for days, budget in ((expected, 3000), (expected_other, 2000)):
        partial, nil = (entry["result"] for entry in days[3:5])
        _assert_settlements([day["settlement_attempt"] for day in (partial, nil)], budget=budget)
        sale, = partial["fills"]
        assert sale["quantity"] == 100
        assert sale["acquisition_lots"] == [{
            "lot_id": f"{SYMBOL}:{sessions[2]}:swing", "acquired_on": sessions[2], "quantity": 100,
        }]
        assert nil["fills"] == []
        assert [order["status"] for day in (partial, nil) for order in day["orders"]] == [
            "partially_filled", "unfilled",
        ]
        assert partial["strategy_state"]["plugin_state"] == {
            "remaining": budget - 1000, "settled": ["partially_filled"],
        }
        assert nil["strategy_state"]["plugin_state"] == {
            "remaining": budget - 1000, "settled": ["partially_filled", "not_filled"],
        }
        assert nil["strategy_state"]["plugin_settlements"] == []
        assert days[-1]["result"]["strategy_state"] == nil["strategy_state"]
        assert sum(len(entry["result"]["orders"]) for entry in days) == 4
        assert sum(len(entry["result"]["fills"]) for entry in days) == 3
        for day in (partial, nil):
            assert day["cash"] == 10994.5
            assert day["positions"][SYMBOL]["quantity"] == 900
            assert day["purpose_positions"][SYMBOL] == {"core": 900, "swing": 0}
            assert day["acquisition_lots"][SYMBOL] == [{
                "lot_id": f"{SYMBOL}:{sessions[1]}:core", "acquired_on": sessions[1],
                "position_purpose": "core", "quantity": 900,
            }]
            assert day["fees"]["total"] == 5.5
    print(json.dumps({
        "shadow_versions": [first, other], "partial_day_hash": uninterrupted["result_hash"],
        "recovery_statuses": recoveries, "retained_private_budgets": [2000, 1000],
    }))
