"""Synthetic batch scheduling and recovery through public Discovery and operator commands."""

import json
from shutil import copytree

import pytest
from test_v2_discovery_scan import scan
from test_v2_observed_discovery import DAYS, MACOS, sync_observed
from test_v2_threshold import A
from test_v2_threshold import threshold as threshold


@pytest.mark.isolation
@MACOS
def test_parallel_and_serial_replay_identical_daily_ledgers_without_cache(threshold):
    workspace, provider = threshold
    code = workspace / "PrajnaStrategies/etf_daily/strategy/decision.py"
    code.write_text(code.read_text() + "\nimport random\nassert random.random() == 0.8444218515250481\n")
    provider.market.closes[A, DAYS[2]] = 10.6
    sync_observed(workspace, provider, "etf_daily")
    independent = workspace / "independent"
    for name in ("PrajnaStrategies", "PrajnaData"):
        copytree(workspace / name, independent / name)
    grid = {"threshold_pct": [5, 10, 15]}
    serial = scan(workspace, "one", grid, "--jobs", "1")
    parallel = scan(independent, "many", grid, "--jobs", "2")
    assert serial["reused"] == parallel["reused"] == 0
    assert serial["schedule"]["workers"] == 1
    schedule = parallel["schedule"]
    assert schedule["workers"] == min(2, schedule["cpu_slots"], schedule["memory_slots"])
    assert schedule["peak_active"] == schedule["workers"]
    assert serial["completed"] == parallel["completed"] == 3
    for a, b in zip(serial["results"], parallel["results"], strict=True):
        assert a["comparison_digest"] == b["comparison_digest"]
        first = (workspace / "PrajnaData/research_runs" / a["ledger"]).read_bytes()
        second = (independent / "PrajnaData/research_runs" / b["ledger"]).read_bytes()
        assert first == second
        assert len(json.loads(first)["candidate"]["equity_curve"]) == 14


@pytest.mark.isolation
@MACOS
def test_resume_only_thirty_after_seventy_durable_results(threshold):
    workspace, provider = threshold
    sync_observed(workspace, provider, "etf_daily")
    grid = {"threshold_pct": {"start": 1, "stop": 100, "step": 1}}
    partial = scan(workspace, "hundred", grid, "--max-variants", "70", code=3, timeout=700)
    assert partial["status"] == "paused" and partial["completed"] == 70
    assert partial["schedule"]["scheduled"] == 70
    receipts = workspace / "PrajnaData/research_receipts"
    original = {p: p.read_bytes() for p in receipts.glob("hundred_*.json")}
    assert len(original) == 70
    drift = scan(workspace, "hundred", grid, "--resume", "--slippage-bps", "5", code=2)
    assert "plan" in drift["error"]
    resumed = scan(workspace, "hundred", grid, "--resume", timeout=360)
    assert resumed["schedule"]["scheduled"] == 30
    assert resumed["completed"] == 100 and not resumed["reused"]
    assert len(list(receipts.glob("hundred_*.json"))) == 100
    assert all(p.read_bytes() == body for p, body in original.items())
    assert resumed["results"][:70] == partial["results"][:70]


@pytest.mark.isolation
@MACOS
def test_query_and_cancel_active_scan_then_resume_with_a_new_cli(threshold):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    from cli_helpers import module_cli
    from test_v2_auto_history_cli import DATA

    workspace, provider = threshold
    synced = sync_observed(workspace, provider, "etf_daily")
    grid = {"threshold_pct": list(range(1, 11))}
    with ThreadPoolExecutor(max_workers=1) as launcher:
        command = launcher.submit(scan, workspace, "daily", grid, "--jobs", "1", code=3)
        deadline = monotonic() + 90
        while monotonic() < deadline and not command.done():
            query = module_cli(DATA, "progress", "--batch", "daily", cwd=workspace)
            if query.returncode == 0:
                active = json.loads(query.stdout)
                if active["completed"] and active["current"]:
                    break
            sleep(0.1)
        else:
            pytest.fail(f"No live batch: {command.result()}")
        assert active["strategy_id"] == "etf_daily" and active["cycle_id"] == synced["cycle_id"]
        assert active["current"][0]["variant"] and active["elapsed_seconds"] > 0
        assert active["session_count"] == 14
        stopped = module_cli(DATA, "cancel", "--batch", "daily", cwd=workspace)
        assert stopped.returncode == 0, (stopped.stderr, stopped.stdout)
        partial = command.result()
    assert partial["status"] == "cancelled" and 1 <= partial["completed"] < 10
    assert not partial["failures"]
    query = module_cli(DATA, "progress", "--batches", cwd=workspace)
    assert query.returncode == 0
    batch, = json.loads(query.stdout)["batches"]
    assert batch["state"] == "cancelled" and batch["completed"] == partial["completed"]
    assert batch["last_decision_date"] in DAYS and batch["elapsed_seconds"] > 0
    assert synced["cycle_id"] not in (workspace / "PrajnaData/research_runs/daily/scan.json").read_text()
    again = scan(workspace, "daily", grid, "--resume")
    assert again["completed"] == 10 and again["schedule"]["scheduled"] == 10 - partial["completed"]


@pytest.mark.isolation
@MACOS
def test_no_capacity_fails_before_reserving_name_and_retry_respects_receipts(threshold):
    workspace, provider = threshold
    sync_observed(workspace, provider, "etf_daily")
    grid = {"threshold_pct": [5, 10]}
    failed = scan(workspace, "small", grid, "--worker-limits", json.dumps({"memory_bytes": 2**60}), code=2)
    assert "memory" in failed["error"]
    runs = workspace / "PrajnaData/research_runs"
    assert not (runs / "small").exists()
    paused = scan(workspace, "small", grid, "--max-variants", "1", code=3)
    committed = runs / paused["results"][0]["ledger"]
    committed.write_text("{}")
    scan(workspace, "small", grid, "--resume", code=2)
    assert committed.read_text() == "{}"
    assert not (runs / "small_00002").exists()


@pytest.mark.isolation
@MACOS
def test_discovery_resumes_existing_strategy_scan_across_commands(threshold):
    from cli_helpers import module_cli

    workspace, provider = threshold
    strategy = "etf_daily"
    synced = sync_observed(workspace, provider, strategy)
    grid = {"threshold_pct": [5, 10]}
    paused = scan(workspace, "prior", grid, "--max-variants", "1", code=3)
    assert paused["status"] == "paused" and paused["completed"] == 1

    def discovery(*args, code=0):
        result = module_cli("prajna_core.discovery", *args, cwd=workspace, timeout=180)
        assert result.returncode == code, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    batch = discovery("progress", "--batch", "prior")
    assert batch["completed"] == 1 and batch["cycle_id"] == synced["cycle_id"]
    args = ("run", "--strategy", strategy, "--cycle", batch["cycle_id"], "--run", "prior",
            "--grid", json.dumps(grid), "--initial-cash", "30000", "--transaction-cost-bps", "0", "--resume")
    drift = discovery(*args, "--slippage-bps", "5", code=2)
    assert "plan" in drift["error"]
    resumed = discovery(*args, "--slippage-bps", "0")
    assert resumed["status"] == "completed" and resumed["completed"] == 2
    assert resumed["schedule"]["scheduled"] == 1
    assert resumed["results"][0] == paused["results"][0]
    results = discovery("runs", "--strategy", strategy, "--cycle", batch["cycle_id"])
    assert results["selection_required"]
    assert {r["comparison_digest"] for r in results["runs"]} == {
        row["comparison_digest"] for row in resumed["results"]
    }
