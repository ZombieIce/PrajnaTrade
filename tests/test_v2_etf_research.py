"""P0: synthetic operator experience, never a real-data or manual acceptance claim."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from cli_helpers import offline_env
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_observed_discovery import MACOS

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_installed_entry_explains_research_and_requires_confirmation(tmp_path):
    command = Path(sys.executable).with_name("prajna-discovery")

    def invoke(*args):
        return subprocess.run([command, "etf", *args], cwd=tmp_path, env=offline_env(tmp_path),
                              capture_output=True, text=True, timeout=30)

    help_text = invoke("--help")
    assert help_text.returncode == 0, help_text.stderr
    assert all(verb in help_text.stdout for verb in ("preview", "run", "compare", "resume"))
    refused = invoke("run", "--name", "sample", "--strategy", "mix", "--run", "first", "--research-grant", "a" * 64)
    assert refused.returncode == 2 and "--preview-id" in refused.stderr
    assert not (tmp_path / ".prajna").exists()


def test_preview_requires_no_new_authority_or_history(tmp_path, capsys, operator):  # noqa: F811
    from cli_helpers import data_report
    from test_v2_native_threshold import bind

    request, cycle, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    common = ("--name", cycle["name"], "--research-grant", request[-1], "--warmup", "2",
              "--strategy", "permanent", "--template", "permanent")
    plan = operator("etf", "preview", *common, program="prajna-discovery", allowed=set())
    assert plan["status"] == "planned" and plan["data_kind"] == "synthetic"
    assert plan["score_start"] == cycle["development"][0]
    assert plan["coverage"]["511260"]["sessions"] == 9
    assert plan["boundary_source"] == "frozen" and plan["inherited_cycle_id"] is None
    operator("etf", "preview", *common, "--inherit-cycle", "d" * 64,
             program="prajna-discovery", allowed=set(), code=2)
    invalid = operator("etf", "preview", *common[:-1], "erc", program="prajna-discovery", allowed=set(), code=2)
    assert "warmup" in invalid["error"]
    assert plan["parameters"]["weights"] == {code: 0.25 for code in ("511260", "513300", "518880", "CASH")}
    assert plan["options"] == {"initial_cash": 1_000_000, "transaction_cost_bps": 1, "slippage_bps": 2}
    assert plan["benchmark_includes_cash"] is False
    assert plan["preview_id"] and "validation" not in plan
    assert "no_dividends" in plan["limitations"]
    assert not (tmp_path / "PrajnaStrategies" / "permanent").exists()
    operator("etf", "run", *common, "--preview-id", plan["preview_id"], "--run", "first",
             "--include-cash", program="prajna-discovery", allowed=set(), code=2)
    assert not (tmp_path / "PrajnaStrategies" / "permanent").exists()


def test_quarterly_research_keeps_failures_and_refuses_mixed_costs():
    from prajna_core.data.etf_research_reports import compare_trials

    def trial(window, gain):
        report = {
            "scope": "development", "data_kind": "synthetic", "version_id": "a" * 64, "cycle_id": "b" * 64,
            "frozen_id": "c" * 64, "benchmark_includes_cash": False, "warmup": ["2024-03-29"],
            "dev_calendar": ["2024-04-01", "2024-04-02"], "options": {"transaction_cost_bps": 1},
            "score_start": "2024-04-01", "execution": "next_unadjusted_open_proxy",
            "execution_policy": {"stamp_duty_bps": 0}, "execution_basis": "observed_open_proxy",
            "benchmark_members": ["511260", "513300", "518880"],
            "run_name": f"q{window}", "label": "季度调仓", "strategy_id": "quarterly",
            "parameters": {"window": window, "frequency": "quarterly"},
            "limitations": ["no_dividends"], "symbols": ["511260", "513300", "518880"],
            "status": "completed", "research_identity": str(window),
        }
        if gain is None:
            return {**report, "status": "failed", "reason": "decision_failed"}
        for key, value in (("candidate", gain), ("benchmark", 0.125), ("buy_hold", 0)):
            report[key] = {"metrics": {"raw_price_return": value}, "settled": True, "fills": [],
                           "order_attempts": []}
        return report

    trials = [trial(20, 0.25), trial(60, None), trial(120, 0.0625)]
    summary = compare_trials(trials)
    assert summary["status"] == "partial"
    short, failed, long = summary["trials"]
    assert short["excess_vs_benchmark"] == 0.125
    assert failed["status"] == "failed" and failed["reason"] == "decision_failed"
    assert "excess_vs_benchmark" not in failed
    assert long["excess_vs_benchmark"] == -0.0625
    for key, mismatch in (("options", {"transaction_cost_bps": 2}), ("score_start", "2024-04-02"),
                          ("execution_policy", {"stamp_duty_bps": 1}), ("version_id", "d" * 64), ("benchmark_includes_cash", True)):
        with pytest.raises(ValueError):
            compare_trials([trials[0], dict(trials[2], **{key: mismatch})])


def test_private_failure_receipt_is_namespaced_and_bound(tmp_path):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.data import etf_research_reports as reports
    from prajna_core.data import etf_threshold_reports as old
    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    roots = resolve_workspace(tmp_path)
    cycle = "a" * 64
    binding = {"cycle_id": cycle, "evidence_id": "b" * 64, "grant_id": "d" * 64}
    report = {
        "status": "failed", "reason": "decision_failed", "data_kind": "synthetic", "scope": "development",
        "cycle_id": cycle, "run_name": "test_01", "research_identity": "c" * 64,
    }
    path = reports.trial_path(roots, cycle, "test_01")
    assert path != old.report_path(roots, cycle, "test_01")
    reports.save(path, report, binding, lambda: None)
    assert reports.restore(path, binding, lambda: None) == report
    with pytest.raises(ValueError):
        reports.restore(path, {**binding, "grant_id": "e" * 64}, lambda: None)
    with pytest.raises(ValueError):
        old.reopen(path, binding, lambda: None)
    with pytest.raises(ValueError):
        reports.save(path, report, binding, lambda: None)
    (path / "comparison.json").write_text("{}")
    with pytest.raises(ValueError):
        reports.restore(path, binding, lambda: None)


@pytest.mark.isolation
@MACOS
def test_installed_fixed_portfolio_and_quarterly_comparison_resume_offline(tmp_path, capsys, operator):  # noqa: F811
    from cli_helpers import data_report
    from test_v2_native_threshold import bind

    from prajna_core.data.market_versions import read_daily_version_header

    request, cycle, acquisitions = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    grant = request[-1]
    granted = {
        p["sha256"] for source in acquisitions
        for p in read_daily_version_header(tmp_path / "PrajnaData", source["version_id"])["partitions"]
        if p["table"] in {"daily", "status"} and p["date"] in cycle["warmup"] + cycle["development"]
    }

    def invoke(verb, *args, **kwargs):
        return operator("etf", verb, "--name", cycle["name"], "--research-grant", grant, *args,
                        allowed=granted if verb == "run" else set(), program="prajna-discovery", **kwargs)

    common = ("--strategy", "permanent", "--warmup", "2", "--label", "永久组合")
    first = (*common, "--template", "permanent")
    plan = invoke("preview", *first)
    report = invoke("run", *first, "--preview-id", plan["preview_id"], "--run", "band")
    assert report["data_kind"] == "synthetic" and report["cycle_id"] == cycle["cycle_id"]
    account = report["candidate"]
    assert [row["date"] for row in account["equity_curve"]] == cycle["development"]
    assert account["equity_curve"][0]["nav"] == 1_000_000
    assert account["equity_curve"][1]["nav"] > 1_000_000
    assert account["metrics"]["fees"] > 0 and account["metrics"]["annualized_volatility"] > 0
    assert len(account["fills"]) == 3 and report["benchmark"]["fills"] and report["buy_hold"]["fills"]
    assert not report["formal_validation_eligible"] and not report["shadow_eligible"]
    quarterly = (*common, "--parameters", '{"frequency":"quarterly"}')
    next_plan = invoke("preview", *quarterly)
    other = invoke("run", *quarterly, "--preview-id", next_plan["preview_id"], "--run", "quarter")
    assert other["research_identity"] != report["research_identity"]
    key = ("--cycle", cycle["cycle_id"])
    comparison = invoke("compare", *key, "--run", "band", "quarter")
    assert [t["run_name"] for t in comparison["trials"]] == ["band", "quarter"]
    assert comparison["trials"][0]["candidate"]["metrics"] == account["metrics"]
    assert comparison["trials"][1]["benchmark"]["metrics"] == report["benchmark"]["metrics"]
    assert invoke("resume", *key)["runs"] == ["band", "quarter"]
    (tmp_path / "PrajnaStrategies/permanent/strategy/decision.py").write_text("raise AssertionError()")
    assert invoke("resume", *key, "--run", "band") == report
    operator("revoke-etf-research", "--research-grant", grant)
    invoke("resume", *key, "--run", "band", code=2)
