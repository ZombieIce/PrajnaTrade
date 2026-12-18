"""The native ETF batch pilot never opens real or held-out observations."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from cli_helpers import data_report
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_native_threshold import bind
from test_v2_observed_discovery import MACOS

from prajna_core.data.market_versions import read_daily_version_header
from prajna_core.registry.portfolio import create_portfolio_package

FUNDS = ["511260", "513300", "518880"]
pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def _case(tmp_path, capsys, invoke_native):
    request, cycle, sources = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    create_portfolio_package(tmp_path / "PrajnaStrategies", "alpha", FUNDS)
    granted = {
        p["sha256"] for source in sources
        for p in read_daily_version_header(tmp_path / "PrajnaData", source["version_id"])["partitions"]
        if p["table"] in ("daily", "status") and p["date"] in cycle["warmup"] + cycle["development"]
    }
    matrix = [{"run": "monthly", "strategy": "alpha", "parameters": {"frequency": "monthly"}},
              {"run": "quarterly", "strategy": "alpha", "parameters": {"frequency": "quarterly"}}]
    grant = request[-1]
    def call(*flags, rows=matrix, allowed=(), code=0):
        return invoke_native("etf", "batch", "--name", cycle["name"], "--cycle", cycle["cycle_id"],
                             "--research-grant", grant, "--batch", "sample", "--matrix", json.dumps(rows), *flags,
                             program="prajna-discovery", allowed=set(allowed), code=code)
    return call, matrix, cycle, grant, granted


def test_installed_preview_is_readonly_and_pins_inputs(tmp_path, capsys, operator):  # noqa: F811
    call, rows, _cycle, grant, _granted = _case(tmp_path, capsys, operator)
    def inventory():
        return {p.relative_to(tmp_path) for d in (".prajna", "PrajnaData", "PrajnaStrategies")
                for p in (tmp_path / d).rglob("*")}
    before = inventory()
    preview = call()
    assert preview["status"] == "planned"
    assert len(preview["batch_id"]) == 64
    assert [row["run"] for row in preview["variants"]] == ["monthly", "quarterly"]
    assert preview["scope"] == "development" and preview["data_kind"] == "synthetic"
    assert grant not in str(preview) and str(tmp_path) not in str(preview)
    assert call(rows=[{**row, "unexpected": True} for row in rows], code=2)["status"] == "blocked"
    assert call(rows=[rows[0], rows[0]], code=2)["status"] == "blocked"
    assert call("--preview-id", preview["batch_id"], rows=list(reversed(rows)), code=2)["status"] == "blocked"
    assert inventory() == before
    expired = {**rows[0], "environment_lock": "a" * 64}
    assert call(rows=[expired, rows[1]], code=2)["status"] == "blocked"
    strategy = tmp_path / "PrajnaStrategies" / "alpha" / "strategy" / "decision.py"
    strategy.write_text(strategy.read_text() + "\n# different package proof\n")
    assert call("--preview-id", preview["batch_id"], code=2)["status"] == "blocked"
    assert inventory() == before


@pytest.mark.isolation
@MACOS
def test_installed_batch_missing_only_and_sealed_receipt_integrity(tmp_path, capsys, operator):  # noqa: F811
    call, _rows, cycle, grant, allowed = _case(tmp_path, capsys, operator)
    token = ("--preview-id", call()["batch_id"])
    first = call(*token, "--max-new", "1", allowed=allowed, code=3)
    assert [(r["run"], r["state"]) for r in first["results"]] == [
        ("monthly", "new"), ("quarterly", "queued")]
    assert call(*token, code=2)["status"] == "blocked"
    trials = tmp_path / ".prajna" / "etf-portfolio-reports" / cycle["cycle_id"]
    old = Path(trials, "monthly", "comparison.json")
    checksum = sha256(old.read_bytes()).hexdigest()
    second = call(*token, "--resume", allowed=allowed)
    assert [(r["run"], r["state"]) for r in second["results"]] == [
        ("monthly", "reused"), ("quarterly", "new")]
    assert sha256(old.read_bytes()).hexdigest() == checksum
    hits = call(*token, "--resume")  # no market payload authorized by the test audit
    assert [r["state"] for r in hits["results"]] == ["reused", "reused"]
    original = ("--name", cycle["name"], "--cycle", cycle["cycle_id"], "--research-grant", grant)
    listed = operator("etf", "resume", *original, allowed=set(), program="prajna-discovery")
    assert listed["runs"] == ["monthly", "quarterly"]
    compared = operator("etf", "compare", *original, "--run", "monthly", "quarterly",
                        allowed=set(), program="prajna-discovery")
    assert compared["status"] == "completed"
    after = {p.relative_to(trials) for p in trials.rglob("*")}
    old.write_text("{}")
    assert call(*token, "--resume", code=2)["status"] == "blocked"
    assert {p.relative_to(trials) for p in trials.rglob("*")} == after
    operator("revoke-etf-research", "--research-grant", grant)
    assert call(*token, "--resume", code=2)["status"] == "blocked"




@pytest.mark.isolation
@MACOS
def test_installed_retry_preserves_failed_and_completed_receipts(tmp_path, capsys, operator):  # noqa: F811
    call, rows, cycle, _grant, allowed = _case(tmp_path, capsys, operator)
    create_portfolio_package(tmp_path / "PrajnaStrategies", "broken", FUNDS)
    decision = tmp_path / "PrajnaStrategies" / "broken" / "strategy" / "decision.py"
    decision.write_text("def decide(context, state, params): raise ValueError('private-strategy-marker')\n")
    rows = [rows[0], {**rows[1], "strategy": "broken", "run": "blocked"}]
    token = ("--preview-id", call(rows=rows)["batch_id"])
    first = call(*token, rows=rows, allowed=allowed, code=3)
    assert [(r["trial"], r["state"], r["status"]) for r in first["results"]] == [
        ("monthly", "new", "completed"), ("blocked", "new", "failed")]
    assert "private-strategy-marker" not in str(first)
    result_folder = tmp_path / ".prajna" / "etf-portfolio-reports" / cycle["cycle_id"]
    before = {name: (result_folder / name / "comparison.json").read_bytes() for name in ("monthly", "blocked")}
    second = call(*token, "--resume", rows=rows, allowed=allowed, code=3)
    assert [(r["trial"], r["state"], r["status"]) for r in second["results"]] == [
        ("monthly", "reused", "completed"), ("blocked-retry-1", "new", "failed")]
    assert all((result_folder / name / "comparison.json").read_bytes() == raw for name, raw in before.items())
