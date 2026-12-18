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
    assert plan["share_events"] == []
    assert plan["valuation_policy"]["confirmed_halt"] == "reference_only_no_fill"
    assert plan["valuation_policy"]["anomalous_price_jump"] == "checked_at_run"
    assert plan["boundary_source"] == "frozen" and plan["inherited_cycle_id"] is None
    assert plan["validation_overlap_status"] == cycle["validation_overlap_status"]
    assert plan["validation_overlap_count"] == cycle["validation_overlap_count"]
    assert "validation_boundary" not in plan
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


def test_installed_automatic_continuation_never_replaces_missing_or_ambiguous_history(tmp_path, capsys, operator):  # noqa: F811
    from cli_helpers import data_report
    from test_v2_etf_prepare import PRICES
    from test_v2_factor_fixed import record_workspace
    from test_v2_native_etf_cycle_plan import synthetic_release
    from test_v2_native_etf_cycles import cycle_args, grant_args, registration

    record_workspace(tmp_path)
    (tmp_path / "PrajnaStrategies").mkdir()
    publication, _ = synthetic_release(tmp_path, capsys, fields=PRICES)
    issue = grant_args(publication, fields=PRICES)
    key = data_report(tmp_path, capsys, *issue)["grant_id"]
    options = dict(program="prajna-discovery", allowed=set())
    preview = ("etf", "preview", "--strategy", "study", "--template", "permanent", "--warmup", "2")
    operator(*preview, **options, code=2)
    build = data_report(tmp_path, capsys, *registration(key, PRICES))["build_id"]
    old = data_report(tmp_path, capsys, *cycle_args(build, key, name="pilot", warmup=0))
    selection = ("--symbols", "518880", "513300", "511260")
    plan = operator(*preview, *selection, **options)
    assert plan["name"] == "pilot" and plan["boundary_source"] == "frozen"
    assert plan["development"] == old["development"][2:]
    assert key not in str(plan)
    assert operator("etf", "resume", **options)["cycle_id"] == old["cycle_id"]
    subset = operator(*preview, "--symbols", "511260", **options)
    assert subset["symbols"] == ["511260"] and subset["inherited_cycle_id"] == old["cycle_id"]
    assert subset["development"][-1] == plan["development"][-1]
    operator(*preview, "--symbols", "510300", **options, code=2)
    second = data_report(tmp_path, capsys, *issue)["grant_id"]
    other = data_report(tmp_path, capsys, *registration(second, PRICES))["build_id"]
    data_report(tmp_path, capsys, *cycle_args(other, second, name="second", warmup=0))
    assert "Multiple" in operator(*preview, **options, code=2)["error"]
    decision = operator("etf", "resume", **options, code=2)
    assert "Multiple" in decision["error"] and key not in str(decision) and second not in str(decision)
    had = {choice["study"]: choice for choice in decision["choices"]}
    assert set(had) == {"pilot", "second"}
    pilot = had["pilot"]
    assert pilot["symbols"] == ["511260", "513300", "518880"]
    assert pilot["development"] == [old["development"][0], old["development"][-1]]
    assert pilot["strategies"] == []
    assert operator("etf", "resume", *pilot["selection_argv"], **options)["cycle_id"] == old["cycle_id"]
    assert operator(*preview, *pilot["selection_argv"], **options) == plan
    assert operator("etf", "resume", "--name", "pilot", **options)["cycle_id"] == old["cycle_id"]
    assert operator(*preview, "--name", "pilot", **options) == plan
    operator("revoke-etf-research", "--research-grant", key)
    operator("etf", "resume", "--name", "pilot", **options, code=2)
    operator(*preview, "--name", "pilot", **options, code=2)
    assert operator(*preview, **options)["name"] == "second"
    # A corrupt unrelated grant packet must not prevent using an independently
    # verified study, and the damaged grant must not itself be accepted.
    packets = tmp_path / ".prajna/etf-research"
    corrupt = (packets / key)
    corrupt.write_text('{"grant": "damaged"}')
    assert operator("etf", "resume", "--name", "second", **options)["name"] == "second"
    operator("etf", "resume", "--name", "pilot", "--research-grant", key, **options, code=2)
    operator("revoke-etf-research", "--research-grant", second)
    operator(*preview, **options, forbid_cycle_and_result=True, code=2)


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
    assert failed["validation_overlap_status"] == "unknown" and failed["validation_overlap_count"] is None
    assert "excess_vs_benchmark" not in failed
    assert long["excess_vs_benchmark"] == -0.0625
    # Settled orders alone cannot establish a complete valuation curve.
    unpriced = trial(60, 0.25)
    unpriced["buy_hold"]["metrics"]["raw_price_return"] = None
    result = compare_trials([trials[0], unpriced])
    assert result["status"] == "partial" and "excess_vs_benchmark" not in result["trials"][1]

    event = {"effective_date": "2024-04-02", "symbol": "511260", "ratio": "2"}
    short_run = dict(trials[0], share_events=[event])
    restricted = dict(trial(120, 0.0625), share_events=[event], status="partial")
    account = restricted["benchmark"]
    account.update(settled=False, reason="missing_quote",
                   valuation_issues=[{"session": "2024-04-02", "symbol": "518880", "reason": "missing_quote",
                                      "held": True}])
    restricted["candidate"]["risk_windows"] = [
        {"session": "2024-04-01", "window": 120,
         "by_symbol": {"518880": {"halt_days": 1, "observed_quotes": 120, "usable": True}}},
    ]
    incomplete = compare_trials([short_run, restricted])
    assert incomplete["status"] == "partial" and incomplete["share_events"] == [event]
    last = incomplete["trials"][-1]
    assert "excess_vs_benchmark" not in last and "excess_vs_buy_hold" not in last
    assert last["benchmark"]["reason"] == "missing_quote"
    assert last["benchmark"]["valuation_issues"] == account["valuation_issues"]
    assert last["candidate"]["risk_windows"] == restricted["candidate"]["risk_windows"]
    with pytest.raises(ValueError):
        compare_trials([short_run, dict(restricted, share_events=[dict(event, ratio="0.5")])])
    with pytest.raises(ValueError):
        compare_trials([short_run, dict(restricted, valuation_policy={"missing_open": "allow"})])
    with pytest.raises(ValueError):
        compare_trials([short_run, trials[1]])  # Legacy run has no event evidence.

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
        return operator("etf", verb, "--symbols", "513300", "511260", "518880", *args,
                        allowed=granted if verb == "run" else set(), program="prajna-discovery", **kwargs)

    common = ("--strategy", "permanent", "--warmup", "2", "--label", "永久组合")
    first = (*common, "--template", "permanent")
    plan = invoke("preview", *first)
    report = invoke("run", *first, "--preview-id", plan["preview_id"], "--run", "band")
    assert report["data_kind"] == "synthetic" and report["cycle_id"] == cycle["cycle_id"]
    assert report["validation_overlap_status"] == plan["validation_overlap_status"]
    assert report["validation_overlap_count"] == plan["validation_overlap_count"]
    assert "validation_boundary" not in report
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
    comparison = invoke("compare", "--run", "band", "quarter")
    assert [t["run_name"] for t in comparison["trials"]] == ["band", "quarter"]
    assert comparison["trials"][0]["candidate"]["metrics"] == account["metrics"]
    assert comparison["trials"][0]["validation_overlap_count"] == plan["validation_overlap_count"]
    assert comparison["trials"][1]["benchmark"]["metrics"] == report["benchmark"]["metrics"]
    listing = invoke("resume")
    assert listing["runs"] == ["band", "quarter"]
    for recorded, saved in zip(listing["trials"], (report, other), strict=True):
        for field in ("run_name", "package", "parameters", "symbols", "research_identity", "options",
                      "version_id", "cycle_id", "frozen_id", "benchmark_name", "benchmark_includes_cash"):
            assert recorded[field] == saved[field]
        assert recorded["scored"] == [saved["development"][0], saved["development"][-1]]
    (tmp_path / "PrajnaStrategies/permanent/strategy/decision.py").write_text("raise AssertionError()")
    assert invoke("resume", "--run", "band") == report
    assert operator("etf", "resume", "--name", cycle["name"], "--research-grant", grant, *key,
                    "--run", "band", allowed=set(), program="prajna-discovery") == report
    operator("revoke-etf-research", "--research-grant", grant)
    invoke("resume", *key, "--run", "band", code=2)


@pytest.mark.isolation
@MACOS
def test_installed_halt_keeps_nav_but_missing_control_quote_limits_comparison(tmp_path, capsys, operator):  # noqa: F811
    from cli_helpers import data_report
    from test_v2_native_threshold import SESSIONS, B, C, bind

    from prajna_core.data.market_versions import read_daily_version_header

    halted, late = SESSIONS[6], SESSIONS[8]
    _, cycle, sources = bind(
        tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a), halted={(B, halted)},
        overrides={(C, late, "etf_close"): {"lower": "15:31:00.000001"}},
    )
    granted = {
        p["sha256"] for source in sources
        for p in read_daily_version_header(tmp_path / "PrajnaData", source["version_id"])["partitions"]
        if p["table"] in {"daily", "status"} and p["date"] in cycle["warmup"] + cycle["development"]
    }
    params = {"weights": {B: 0.5, "CASH": 0.5}, "frequency": "hold"}
    spec = ("--strategy", "fixed", "--template", "fixed", "--warmup", "2", "--parameters", json.dumps(params))
    plan = operator("etf", "preview", *spec, allowed=set(), program="prajna-discovery")
    assert plan["coverage"][B]["session_issues"] == [{"session": halted, "reason": "confirmed_halt"}]
    assert {"session": late, "reason": "missing_quote"} in plan["coverage"][C]["session_issues"]
    assert plan["development"] == cycle["development"]
    report = operator("etf", "run", *spec, "--preview-id", plan["preview_id"], "--run", "halt",
                      allowed=granted, code=3, program="prajna-discovery")
    assert report["status"] == "partial" and report["candidate"]["settled"]
    curve = {point["date"]: point for point in report["candidate"]["equity_curve"]}
    assert list(curve) == cycle["development"]
    assert curve[halted]["shares"][B] > 0 and curve[halted]["valuation_flags"][B] == "confirmed_halt"
    assert curve[SESSIONS[5]]["nav"] == curve[halted]["nav"] == curve[SESSIONS[7]]["nav"]
    assert B not in curve[SESSIONS[7]]["valuation_flags"]
    assert not any(f["date"] == halted for f in report["candidate"]["fills"])
    assert curve[late]["nav"] is not None
    issue = {"session": late, "symbol": C, "reason": "missing_quote", "held": True}
    for control in ("benchmark", "buy_hold"):
        assert not report[control]["settled"] and report[control]["metrics"]["raw_price_return"] is None
        assert issue in report[control]["valuation_issues"]
    assert operator("etf", "resume", "--run", "halt", allowed=set(), code=3, program="prajna-discovery") == report


def test_allocation_errors_offer_local_corrections_without_revealing_authority(tmp_path, capsys, operator):  # noqa: F811
    from cli_helpers import data_report
    from test_v2_native_threshold import bind

    from prajna_core.registry.portfolio import create_portfolio_package

    request, cycle, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    grant = request[-1]
    common = ("--name", cycle["name"], "--warmup", "2")
    create_portfolio_package(tmp_path / "PrajnaStrategies", "previous", ["511260", "513300", "518880"])
    cases = [
        ("all_weather", {"cash_weight": 0.2, "groups": [{"members": ["511260", "513300", "518880"],
                                                        "budget": 0.9}]}, "Group budgets plus cash_weight"),
        ("permanent", {"weights": {"511260": 0.5, "999999": 0.5}}, "only the declared ETFs and CASH"),
        (None, {"weights": {"511260": 0.5, "not-a-ticker": 0.5}}, "only the declared ETFs and CASH"),
        ("all_weather", {"groups": [{"members": ["511260", "513300", "518880"],
                                     "budget": 0.8, "within": [0.5, 0.5, 0.5]}]}, "within fractions"),
    ]
    tracked = (tmp_path / "PrajnaStrategies", tmp_path / ".prajna", tmp_path / "PrajnaData")
    before = [{p.relative_to(root) for p in root.rglob("*")} for root in tracked]

    def refused(verb, template, params, *, authority=grant):
        flags = ("--preview-id", "a" * 64, "--run", "must_not_write") if verb == "run" else ()
        strategy = ("--strategy", "invalid_mix", "--template", template) if template else ("--strategy", "previous")
        result = operator("etf", verb, *common, "--research-grant", authority, *strategy,
                          "--parameters", json.dumps(params), *flags, program="prajna-discovery",
                          allowed=set(), code=2)
        assert set(result) == {"status", "error", "stage"}
        assert all(value not in result["error"] for value in (authority, str(tmp_path), cycle["cycle_id"]))
        return result["error"]

    for template, params, correction in cases:
        for verb in ("preview", "run"):
            hint = refused(verb, template, params)
            assert correction in hint
            assert "not-a-ticker" not in hint
    template, params, _ = cases[0]
    assert "permissions and integrity" in refused("run", template, params, authority="b" * 64)
    assert before == [{p.relative_to(root) for p in root.rglob("*")} for root in tracked]


def test_invalid_edited_strategy_exits_safely_with_syntax_guidance(tmp_path, capsys, operator):  # noqa: F811
    from cli_helpers import data_report
    from test_v2_native_threshold import bind

    request, cycle, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    decision = tmp_path / "PrajnaStrategies/etf_daily/strategy/decision.py"
    decision.write_text("broken = ('do-not-echo-source'\n", encoding="utf-8")
    report = operator("etf", "preview", "--name", cycle["name"], "--research-grant", request[-1],
                      "--strategy", "etf_daily", "--warmup", "2", program="prajna-discovery", allowed=set(), code=2)
    assert "Python syntax" in report["error"] and "decision.py" in report["error"]
    assert "do-not-echo-source" not in str(report) and "Traceback" not in str(report)


@pytest.mark.isolation
@MACOS
def test_same_five_symbol_receipts_distinguish_cash_from_equal_weights(tmp_path):
    from test_v2_etf_portfolio import DAYS, FUNDS, execute, projection
    from test_v2_factor_fixed import record_workspace

    from prajna_core.data import etf_research_reports as reports
    from prajna_core.data.etf_trial_identity import recorded_identity
    from prajna_core.registry.portfolio import preview_portfolio_package
    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    roots = resolve_workspace(tmp_path)
    symbols = [*FUNDS, "510360", "512100"]
    data = projection(symbols, warmup=1)
    cycle = "a" * 64
    data["cycle_id"] = cycle
    binding = {"cycle_id": cycle, "grant_id": "b" * 64, "evidence_id": "c" * 64,
               "version_id": data["version_id"], "snapshot": "d" * 64}
    mixed = {**dict.fromkeys((*FUNDS, "CASH"), .25), "510360": 0, "512100": 0}
    equal = dict.fromkeys(symbols, .20)
    for name, weights in (("mixed", mixed), ("equal", equal)):
        package = preview_portfolio_package("permanent", symbols, parameters={"weights": weights})
        result = execute(data, package, score_start=DAYS[2])
        assert result["status"] == "completed"
        receipt = {**result, "run_name": name, "label": "同一永久组合", "scope": "development",
                   "data_kind": "synthetic", "version_id": data["version_id"], "cycle_id": cycle,
                   "frozen_id": data["frozen_id"], "symbols": symbols, "parameters": package.normalized_parameters(),
                   "package": package.identity().to_json(), "strategy_id": "permanent",
                   "benchmark_name": "monthly_equal_weight", "execution": "next_unadjusted_open_proxy",
                   "limitations": result["limits"], "warmup": DAYS[:2], "development": DAYS[2:]}
        reports.save(reports.trial_path(roots, cycle, name), receipt, binding, lambda: None)
    (tmp_path / "five_equal.csv").write_text("name,return\nmixed,0.3549")
    rows = [recorded_identity(reports.restore(reports.trial_path(roots, cycle, name), binding, lambda: None))
            for name in ("mixed", "equal")]
    assert rows[0]["parameters"]["weights"] == mixed and rows[1]["parameters"]["weights"] == equal
    assert rows[0]["research_identity"] != rows[1]["research_identity"]
    assert rows[0]["benchmark_includes_cash"] is rows[1]["benchmark_includes_cash"] is False
    assert rows[0]["scored"] == rows[1]["scored"] == [DAYS[2], DAYS[-1]]
