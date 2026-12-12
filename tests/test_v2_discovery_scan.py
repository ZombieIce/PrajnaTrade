"""One private, synthetic research cycle. All inputs and reports cross the public CLI."""

import json

import pytest
import yaml
from cli_helpers import module_cli
from test_v2_auto_history_cli import DATA
from test_v2_observed_discovery import DAYS, MACOS, sync_observed
from test_v2_threshold import A
from test_v2_threshold import threshold as threshold


def scan(workspace, batch, grid, *options, code=0):
    result = module_cli(
        DATA, "discover", "--strategy", "etf_daily", "--run", batch, "--grid", json.dumps(grid),
        "--initial-cash", "30000", "--transaction-cost-bps", "0", "--slippage-bps", "0",
        *options, cwd=workspace, timeout=240,
    )
    assert result.returncode == code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


RANGE = {"threshold_pct": {"start": 2, "stop": 20, "step": 2}}


def test_preview_validates_explicit_names_and_cartesian_parameters_before_execution(threshold):
    workspace, provider = threshold
    manifest = workspace / "PrajnaStrategies/etf_daily/manifest.yaml"
    contents = yaml.safe_load(manifest.read_bytes())
    contents["parameter_schema"]["properties"]["window"] = {"type": "integer"}
    manifest.write_text(yaml.safe_dump(contents))
    sync_observed(workspace, provider, "etf_daily")
    names = [f"pct{i}_rebalance" for i in range(2, 21, 2)]
    result = scan(workspace, "sweep", RANGE, "--preview", "--names", *names)
    assert result["status"] == "planned" and result["count"] == 10
    assert [v["variant"] for v in result["variants"]] == names
    assert result["variants"][-1]["parameters"] == {"threshold_pct": 20, "max_retries": 3}
    grid = {"threshold_pct": [5, 10, 15], "max_retries": [0, 1, 2], "window": [1, 3, 7]}
    preview = scan(workspace, "grid", grid, "--preview")
    assert preview["count"] == len({v["variant"] for v in preview["variants"]}) == 27
    assert [v["parameters"] for v in preview["variants"]] == [
        {"threshold_pct": p, "max_retries": r, "window": w}
        for p in (5, 10, 15) for r in (0, 1, 2) for w in (1, 3, 7)
    ]
    bad = scan(workspace, "bad", RANGE, "--names", *["dup"] * 10, code=2)
    assert "names" in bad["error"]
    invalid = scan(workspace, "invalid", {"threshold_pct": [5, -1]}, code=2)
    assert "parameter_schema" in invalid["error"]
    assert not list((workspace / "PrajnaData/research_runs").glob("*"))


@pytest.mark.isolation
@MACOS
def test_selected_threshold_runs_compare_actual_ledgers_and_freeze_exact_parameters(threshold):
    from test_v2_observed_validation import operator

    workspace, provider = threshold
    for i, close in [(2, 10.6), (4, 11.1), (6, 11.6), (8, 12.1)]:
        provider.market.closes[A, DAYS[i]] = close
    synced = sync_observed(workspace, provider, "etf_daily")
    levels = [5, 10, 15, 20]
    names = [f"pct{p}_rebalance" for p in levels]
    report = scan(workspace, "sweep", {"threshold_pct": levels}, "--names", *names)
    runs = workspace / "PrajnaData/research_runs"
    assert report["status"] == "completed" and report["completed"] == 4 and not report["failures"]
    assert report["data_kind"] == "synthetic" and report["scope"] == "development"
    assert report["cycle_id"] == synced["cycle_id"]
    assert synced["cycle_id"] not in (runs / "sweep/scan.json").read_text()
    assert json.loads((runs / "sweep/plan.json").read_bytes())["count"] == 4
    assert [row["trigger_count"] for row in report["sensitivity"]["threshold_pct"]] == [4, 3, 2, 1]
    assert len({row["research_identity"] for row in report["results"]}) == 4
    for n, item in enumerate(report["results"]):
        assert item["variant"] == names[n]
        assert item["candidate"]["trigger_count"] == 4 - n
        for side in ("candidate", "benchmark"):
            metrics = item[side]
            assert metrics["net_value"] == 30000 and metrics["total_return"] == 0
            assert metrics["max_drawdown"] == pytest.approx(30000 / 32100 - 1)
            assert metrics["turnover"] == 1 and metrics["fill_count"] == 3
        comparison = json.loads((runs / item["ledger"]).read_bytes())
        assert synced["cycle_id"] not in str(comparison)
        assert comparison["freeze_inputs"]["parameters"] == {"threshold_pct": levels[n], "max_retries": 3}
        assert comparison["candidate"]["fills"][0]["quantity"] == 1000
        assert comparison["candidate"]["signals"][1]["strategy_note"]["date"] == DAYS[2 + 2 * n]
    selected = report["results"][2]
    frozen = operator(workspace, "freeze", "--strategy", "etf_daily", "--run", selected["research_run"])
    assert frozen["parameters"] == {"threshold_pct": 15, "max_retries": 3}
    assert frozen["variant"] == "pct15_rebalance"
    assert not (workspace / "PrajnaStrategies/etf_daily/config/parameters.json").exists() or (
        json.loads((workspace / "PrajnaStrategies/etf_daily/config/parameters.json").read_bytes()) == {}
    )


@pytest.mark.isolation
@MACOS
def test_record_independent_failure_without_losing_later_results(threshold):
    workspace, provider = threshold
    code = workspace / "PrajnaStrategies/etf_daily/strategy/decision.py"
    code.write_text(code.read_text().replace(
        "    symbols = sorted(context.shares)",
        "    if params['threshold_pct'] == 10: raise ValueError('synthetic failure')\n"
        "    symbols = sorted(context.shares)",
    ))
    sync_observed(workspace, provider, "etf_daily")
    result = scan(workspace, "fault", {"threshold_pct": [5, 10, 15]}, code=3)
    assert result["status"] == "partial" and result["completed"] == 2
    assert [row["status"] for row in result["results"]] == ["completed", "failed", "completed"]
    assert result["failures"][0]["parameters"]["threshold_pct"] == 10
    assert result["sensitivity"]["threshold_pct"][1]["total_return"] is None
    receipts = workspace / "PrajnaData/research_receipts"
    assert not (receipts / "fault_00002.json").exists()
    for index in (1, 3):
        record = json.loads((receipts / f"fault_{index:05}.json").read_bytes())
        assert record["worker"]["starts"] == 1 and record["worker"]["decisions"] == 13
    assert "synthetic failure" not in str(result)


@pytest.mark.isolation
@MACOS
def test_reuse_exact_complete_runs_and_never_a_damaged_ledger_or_changed_fee(threshold):
    workspace, provider = threshold
    sync_observed(workspace, provider, "etf_daily")
    baseline = scan(workspace, "first", RANGE)
    assert baseline["completed"] == len({r["research_identity"] for r in baseline["results"]}) == 10
    data = workspace / "PrajnaData"
    runs = data / "research_runs"
    damaged, valid = baseline["results"][:2]
    (runs / damaged["ledger"]).write_text("{}")
    original = (runs / valid["ledger"]).read_bytes()
    again = scan(workspace, "again", {"threshold_pct": [2, 4]}, "--names", "two", "four")
    first, second = again["results"]
    assert first["reused_from"] is None
    assert second["reused_from"] == {
        "research_run": valid["research_run"], "comparison_digest": valid["comparison_digest"],
    }
    assert second["research_identity"] == valid["research_identity"]
    assert (runs / valid["ledger"]).read_bytes() == original
    assert json.loads((runs / second["ledger"]).read_bytes())["variant"] == "four"
    receipt = json.loads((data / "research_receipts/again_00002.json").read_bytes())
    assert receipt["worker"]["starts"] == 0 and receipt["reused_from"] == second["reused_from"]
    changed = scan(workspace, "fee", {"threshold_pct": [4]}, "--transaction-cost-bps", "5")["results"][0]
    assert changed["research_identity"] != valid["research_identity"] and changed["reused_from"] is None
    assert changed["benchmark"]["net_value"] == pytest.approx(29986.5)
    assert changed["candidate"]["net_value"] == pytest.approx(29986.5)
