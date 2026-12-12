"""One private, synthetic research cycle. All inputs and reports cross the public CLI."""

import json

import pytest
import yaml
from cli_helpers import module_cli
from test_v2_auto_history_cli import DATA
from test_v2_observed_discovery import sync_observed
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
