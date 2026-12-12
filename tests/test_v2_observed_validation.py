"""Synthetic operator-only observed Validation through an external workspace."""

import json

import pytest
from cli_helpers import assert_hex, module_cli
from test_etf_pool_cli import weekdays
from test_v2_auto_history_cli import COLLECTED, DATA, DEFINE, LoopbackProvider, Market
from test_v2_observed_discovery import DAYS, MACOS

VALIDATION = "prajna_core.governance.cli"
POOL = ("511260", "513300", "518880")
pytestmark = [pytest.mark.isolation, MACOS]


class ETFMarket(Market):
    def __init__(self, days):
        self.days = days
        super().__init__(POOL)

    def sessions(self, symbol):
        return self.days


def operator(root, *args, code=0):
    result = module_cli(VALIDATION, *args, cwd=root, timeout=120)
    assert result.returncode == code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def research(root, *, gaps=(), days=DAYS, fail_on=None, closes=None):
    strategies = root / "PrajnaStrategies"
    strategies.mkdir()
    defined = module_cli(DEFINE, "--strategies-root", strategies, "--strategy-id", "funds",
                         "--pool", *POOL, "--frequency", "1d", "--confirm", cwd=root)
    assert defined.returncode == 0, defined.stderr
    package = strategies / "funds"
    manifest = package / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace("warmup_sessions: 0", "warmup_sessions: 2").replace(
        "schedule_policy: {}", "schedule_policy: {signal_cutoff: '16:05'}",
    ))
    (package / "strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        f"    if context.signal_date == {fail_on!r}: raise ValueError('synthetic private exception')\n"
        "    if state is None:\n"
        "        return TargetAllocationIntent(weights={'511260': .5, '513300': .5}), context.signal_date\n"
        "    return TargetAllocationIntent(), state\n"
    )
    market = ETFMarket(days)
    for symbol in POOL:
        for day in days:
            market.closes[symbol, day] = 10
    market.closes.update(closes or {})
    for day in gaps:
        market.quotes["513300", day] = None
    server = LoopbackProvider(market)
    try:
        sync = module_cli(DATA, "sync", "--strategy", "funds", "--start", days[0], "--end", days[-1],
                          "--collected-at", COLLECTED, cwd=root, env=server.env())
        assert sync.returncode == 0, sync.stdout
    finally:
        server.close()
    return json.loads(sync.stdout), discover(root, "first", "half")


def discover(root, run, variant):
    discovered = module_cli(DATA, "discover", "--strategy", "funds", "--run", run, "--variant", variant,
                            "--initial-cash", "30000", "--transaction-cost-bps", "0", "--slippage-bps", "0",
                            cwd=root, timeout=120)
    assert discovered.returncode == 0, (discovered.stdout, discovered.stderr)
    return json.loads(discovered.stdout)


def test_freeze_rejects_equivalent_run_without_rebinding_validation_history(tmp_path):
    _, first = research(tmp_path)
    freeze = ("freeze", "--strategy", "funds", "--run")
    frozen = operator(tmp_path, *freeze, "first")
    assert operator(tmp_path, *freeze, "first") == frozen
    target = ("--candidate", frozen["candidate_digest"])
    result = operator(tmp_path, "run", *target, "--authorization-id", "synthetic-first")
    history = operator(tmp_path, "history", *target)

    second = discover(tmp_path, "second", "equivalent")
    assert second["research_identity"] == first["research_identity"]
    assert second["comparison_digest"] != first["comparison_digest"]
    conflict = operator(tmp_path, *freeze, "second", code=2)
    assert conflict["stage"] == "freeze"
    assert "first" in conflict["error"] and "half" in conflict["error"]
    assert frozen["candidate_digest"] in conflict["error"]
    assert first["comparison_digest"] in conflict["error"]
    assert operator(tmp_path, *freeze, "first") == frozen
    assert operator(tmp_path, "history", *target) == history
    use, = history["uses"]
    assert (use["research_run"], use["variant"]) == ("first", "half")
    assert use["comparison_digest"] == first["comparison_digest"]
    assert use["validation_receipt_id"] == result["validation_receipt_id"]
    report = operator(tmp_path, "report", "--receipt", use["validation_receipt_id"])
    assert (report["research_run"], report["variant"]) == ("first", "half")


def test_freeze_binds_the_selected_observed_run_before_opening_validation(tmp_path):
    cycle, discovery = research(tmp_path)
    build = tmp_path / "PrajnaData/market_data/observed_history/builds" / cycle["build_id"]
    build.rename(build.with_name("unavailable"))
    frozen = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "first")
    assert_hex(frozen["candidate_digest"])
    assert frozen["status"] == "frozen" and frozen["data_kind"] == "synthetic"
    assert frozen["variant"] == "half" and frozen["cycle_id"] == cycle["cycle_id"]
    assert frozen["environment_lock"] == discovery["environment_lock"]
    assert frozen["execution_rules"]["schedule"]["signal_cutoff"] == "16:05"
    assert frozen["execution_rules"]["date_axis"] == "observed_union"
    assert frozen["execution_rules"]["benchmark"]["constituents"] == list(POOL)
    assert frozen["cost_rules"]["transaction_cost_bps"] == frozen["cost_rules"]["slippage_bps"] == 0
    assert frozen["cost_rules"]["initial_cash"] == 30000
    assert frozen["scoring_sessions"] == DAYS[14:]
    strategy = tmp_path / "PrajnaStrategies/funds/strategy/decision.py"
    strategy.write_text(strategy.read_text() + "# changed\n")
    changed = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "first", code=2)
    assert "identity" in changed["error"]


def test_validation_cold_accounts_preserve_prior_close_history_and_normal_expiries(tmp_path):
    days = weekdays(30, "2026-10-01")
    _, discovery = research(tmp_path, days=days, gaps=[days[21]], closes={
        ("518880", "2026-11-02"): 20, ("518880", "2026-11-03"): 20,
    })
    frozen = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "first")
    # Editing the live package or mutable defaults cannot silently change this selected version.
    (tmp_path / "PrajnaStrategies/funds/strategy/decision.py").write_text("raise AssertionError()")
    (tmp_path / ".prajna/defaults.json").write_text('{"initial_cash": 7}')
    args = ("run", "--candidate", frozen["candidate_digest"], "--authorization-id", "synthetic-trial")
    result = operator(tmp_path, *args)
    assert result["status"] == "completed" and result["data_kind"] == "synthetic"
    assert_hex(result["validation_receipt_id"])
    report = operator(tmp_path, "report", "--receipt", result["validation_receipt_id"])
    lookup = module_cli(DATA, "runs", "--strategy", "funds", cwd=tmp_path)
    assert json.loads(lookup.stdout)["display_labels"] == report["display_labels"] == {
        "development": "Discovery 数据", "trailing": "Validation 数据", "strategy_code": "策略代码",
    }
    for path in ("research_receipts/first.json", "research_runs/first/comparison.json"):
        assert "display_labels" not in json.loads((tmp_path / "PrajnaData" / path).read_bytes())
    assert report["scoring_sessions"] == days[21:]
    assert report["warmup_sessions"] == {"bars": days[18:20]}
    assert report["candidate"]["strategy_state"] == days[20]
    for side, lots, cash in (("candidate", [1500, 0, 0], 15000), ("benchmark", [1000, 0, 1000], 10000)):
        account = report[side]
        assert [point["date"] for point in account["equity_curve"]] == days[21:]
        attempt = account["order_attempts"][0]
        assert (attempt["signal_date"], attempt["date"]) == (days[20], days[21])
        assert attempt["expired"] == {"513300": "missing_observed_bar"}
        assert attempt["shares"] == dict(zip(POOL, lots, strict=True))
        assert attempt["cash"] == cash
    # Oct 30: partial initial entry. Nov 2 close: the third ETF doubled.
    # Nov 3 opening NAV 40k; round each 13,333 target down to 100-share lots.
    _, rebalance = report["benchmark"]["order_attempts"]
    assert (rebalance["signal_date"], rebalance["date"]) == ("2026-11-02", "2026-11-03")
    assert rebalance["shares"] == {"511260": 1300, "513300": 1300, "518880": 600}
    assert rebalance["cash"] == 2000
    assert report["benchmark"]["equity_curve"][-1]["nav"] == 34000
    assert report["candidate"]["metrics"]["total_return"] == 0
    assert report["comparison"]["relative_return"] == pytest.approx(-4/30)
    assert report["candidate_digest"] == frozen["candidate_digest"]
    assert operator(tmp_path, *args) == result
    assert json.loads(lookup.stdout)["runs"] == [discovery]
    # Discovery remains unable to read the operator's persisted Validation report.
    probe = tmp_path / "probe.py"
    store = tmp_path / "PrajnaData/trusted_store"
    assert store.is_dir()
    probe.write_text(
        "import os\n"
        "try:\n"
        f"    os.listdir({str(store)!r})\n"
        "except PermissionError:\n"
        "    print('denied')\n"
    )
    check = module_cli(DATA, "discover", "--script", probe, "--run", "probe",
                       "--dev-snapshot", discovery["dev_snapshot_id"], cwd=tmp_path)
    assert check.returncode == 0 and json.loads(check.stdout)["stdout"].strip() == "denied"


def test_missing_held_valuation_blocks_the_entire_period_even_after_recovery(tmp_path):
    days = weekdays(30)
    research(tmp_path, days=days, gaps=days[22:28])
    frozen = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "first")
    args = ("run", "--candidate", frozen["candidate_digest"], "--authorization-id", "synthetic-gap")
    result = operator(tmp_path, *args, code=3)
    assert result["status"] == "blocked" and "validation_receipt_id" not in result
    assert result["comparison"] == {"relative_return": None, "rank_eligible": False}
    report = operator(tmp_path, "report", "--receipt", result["report_id"])
    assert report["status"] == "blocked" and "validation_receipt_id" not in report
    denied = operator(tmp_path, "admit", "--candidate", frozen["candidate_digest"], "--receipt", result["report_id"],
                      "--approved-by", "synthetic-reviewer", "--admission-id", "gap", "--confirm", code=2)
    assert "completed" in denied["error"]
    for side in ("candidate", "benchmark"):
        curve = report[side]["equity_curve"]
        assert curve[5]["nav"] == curve[-1]["nav"] == 30000
        assert curve[6]["date"] == days[27]
        assert curve[6]["nav"] is None and curve[6]["valuation_gaps"] == ["513300"]
        assert report[side]["metrics"]["total_return"] is None


def test_protected_execution_failure_retains_use_and_cannot_publish_success(tmp_path):
    research(tmp_path, fail_on=DAYS[15])
    frozen = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "first")
    args = ("run", "--candidate", frozen["candidate_digest"], "--authorization-id", "synthetic-fault")
    error = operator(tmp_path, *args, code=2)
    assert error["status"] == "error" and error["stage"] == "validation_execution"
    assert (error["scope"], error["data_kind"]) == ("validation", "synthetic")
    assert error["authorization_id"] == "synthetic-fault" and error["use_retained"] is True
    assert "validation_receipt_id" not in error and "synthetic private exception" not in str(error)


def test_interrupted_use_resumes_once_with_the_same_operator_authorization(tmp_path):
    cycle, _ = research(tmp_path)
    identity = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "first")["candidate_digest"]
    target = ("--candidate", identity)
    args = ("run", *target, "--authorization-id", "synthetic-offline")
    build = tmp_path / "PrajnaData/market_data/observed_history/builds" / cycle["build_id"]
    hidden = build.rename(build.with_name("offline"))
    assert operator(tmp_path, *args, code=2)["use_retained"] is True
    pending = operator(tmp_path, "history", *target)
    assert pending["use_count"] == 1 and pending["uses"][0]["status"] == "reserved"
    hidden.rename(build)
    result = operator(tmp_path, *args)
    assert result["use_number"] == 1 and not result["warnings"]
    assert operator(tmp_path, *args) == result
    history = operator(tmp_path, "history", *target)
    assert history["use_count"] == 1
    completed, = history["uses"]
    assert completed["authorization_id"] == "synthetic-offline"
    assert completed["status"] == "completed"
    assert completed["validation_receipt_id"] == result["validation_receipt_id"]
    assert completed["scoring_sessions"] == DAYS[14:]


def test_operator_sees_partial_overlaps_and_can_repeat_without_moving_the_cut(tmp_path):
    cycle, _ = research(tmp_path, days=DAYS[:17])
    first = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "first")["candidate_digest"]
    args = ("run", "--candidate", first, "--authorization-id", "synthetic-original")
    original = operator(tmp_path, *args)
    market = ETFMarket(DAYS)
    market.closes = dict.fromkeys(market.closes, 10)
    server = LoopbackProvider(market)
    try:
        sync = module_cli(DATA, "sync", "--strategy", "funds", "--new-cycle", "--start", DAYS[0], "--end", DAYS[-1],
                          "--collected-at", COLLECTED, cwd=tmp_path, env=server.env())
        assert sync.returncode == 0, sync.stdout
    finally:
        server.close()
    new = module_cli(DATA, "discover", "--strategy", "funds", "--run", "later", "--cycle",
                     json.loads(sync.stdout)["cycle_id"], cwd=tmp_path, timeout=120)
    assert new.returncode == 0, new.stdout
    later = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "later")["candidate_digest"]
    assert later != first
    target = ("--candidate", later)
    history = operator(tmp_path, "history", *target)
    overlap, = history["warnings"]
    assert overlap["cycle_id"] == cycle["cycle_id"]
    assert overlap["dates"] == DAYS[14:17] and overlap["now_in_discovery"] == DAYS[11:14]
    assert overlap["authorization_id"] == "synthetic-original"
    retry = ("run", *target, "--authorization-id", "synthetic-repeat")
    warning = operator(tmp_path, *retry, code=3)
    assert warning["status"] == "warning" and warning["warnings"] == [overlap]
    assert operator(tmp_path, "history", *target) == history
    repeated = operator(tmp_path, *retry, "--acknowledge-overlap")
    assert repeated["use_number"] == 2 and repeated["warnings"] == [overlap]
    assert operator(tmp_path, *retry) == repeated
    assert operator(tmp_path, *args) == original
    assert operator(tmp_path, "run", *target, "--authorization-id", "synthetic-original", code=2)["status"] == "error"
    history = operator(tmp_path, "history", *target)
    assert history["use_count"] == 2
    assert history["warnings"][1]["dates"] == DAYS[14:]


def test_underperformer_needs_human_admission_and_code_changes_need_fresh_evidence(tmp_path):
    research(tmp_path, closes={("518880", DAYS[-1]): 20})
    digest = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "first")["candidate_digest"]
    original = operator(tmp_path, "run", "--candidate", digest, "--authorization-id", "synthetic-v1")
    assert original["comparison"]["relative_return"] == pytest.approx(-1/3)
    receipt = original["validation_receipt_id"]
    human = ("--approved-by", "synthetic-reviewer", "--admission-id", "approval-1")
    admit = ("admit", "--candidate", digest, "--receipt", receipt, *human)
    assert operator(tmp_path, "release", "--release", receipt, code=2)["status"] == "error"
    assert operator(tmp_path, *admit, code=2)["status"] == "error"
    release = operator(tmp_path, *admit, "--confirm")
    assert_hex(release["release_id"])
    assert release["scope"] == release["data_kind"] == "synthetic"
    assert release["candidate_digest"] == digest and release["validation_receipt_id"] == receipt
    assert release["admission_record"]["approved_by"] == "synthetic-reviewer"
    assert release["admission_record"]["admission_id"] == "approval-1"
    assert release["admission_record"]["approved_at"]
    assert operator(tmp_path, *admit, "--confirm") == release
    decision = tmp_path / "PrajnaStrategies/funds/strategy/decision.py"
    decision.write_text(decision.read_text().replace("'511260': .5, '513300': .5", "'511260': 1"))
    discover(tmp_path, "revise", "half")
    changed = operator(tmp_path, "freeze", "--strategy", "funds", "--run", "revise")["candidate_digest"]
    assert changed != digest
    request = ("admit", "--candidate", changed, "--confirm", "--receipt")
    fresh = ("--approved-by", "synthetic-reviewer", "--admission-id", "approval-2")
    assert operator(tmp_path, *request, receipt, *fresh, code=2)["status"] == "error"
    revised = operator(tmp_path, "run", "--candidate", changed, "--authorization-id", "synthetic-v2",
                       "--acknowledge-overlap")
    assert revised["warnings"][0]["dates"] == DAYS[14:]
    new_receipt = revised["validation_receipt_id"]
    assert operator(tmp_path, *request, new_receipt, *human, code=2)["status"] == "error"
    second = operator(tmp_path, *request, new_receipt, *fresh)
    assert second["release_id"] != release["release_id"]
    assert operator(tmp_path, "release", "--release", release["release_id"]) == release
