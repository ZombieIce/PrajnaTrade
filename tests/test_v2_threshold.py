"""Synthetic three-ETF Discovery through the external package and native worker."""

import json

import pytest
import yaml
from cli_helpers import module_cli, repo_root
from test_v2_auto_history_cli import DEFINE, LoopbackProvider, Market
from test_v2_observed_discovery import DAYS, MACOS, discover_observed, sync_observed

POOL = A, B, C = ("511260", "513300", "518880")


class ThresholdMarket(Market):
    def sessions(self, symbol):
        return DAYS


@pytest.fixture
def threshold(tmp_path):
    root = tmp_path / "PrajnaStrategies"
    root.mkdir()
    result = module_cli(DEFINE, "--strategies-root", root, "--strategy-id", "etf_daily",
                        "--pool", *POOL, "--frequency", "1d", "--confirm", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    example = repo_root() / "examples/threshold"
    package = root / "etf_daily"
    (package / "strategy/decision.py").write_bytes((example / "decision.py").read_bytes())
    manifest = package / "manifest.yaml"
    fields = json.loads((example / "manifest-fields.json").read_bytes())
    manifest.write_text(yaml.safe_dump({**yaml.safe_load(manifest.read_bytes()), **fields}))
    market = ThresholdMarket(POOL)
    market.closes = dict.fromkeys(market.closes, 10)
    server = LoopbackProvider(market)
    try:
        yield tmp_path, server
    finally:
        server.close()


@pytest.mark.isolation
@MACOS
def test_strict_absolute_threshold_and_opening_anchors(threshold):
    workspace, provider = threshold
    for i, close in enumerate([10.5, 9.5, 9.499], start=2):
        provider.market.closes[B, DAYS[i]] = close
    snapshot = sync_observed(workspace, provider, "etf_daily")["dev_snapshot_id"]
    _, report = discover_observed(workspace, "etf_daily", snapshot, "pct5_rebalance", initial_cash=30_000)
    assert [s["date"] for s in report["candidate"]["signals"]] == [DAYS[0], DAYS[4]]
    assert report["candidate_state"]["reference_prices"] == {A: 10, B: 10, C: 10}
    assert report["candidate_state"]["reference_date"] == DAYS[5]


@pytest.mark.isolation
@MACOS
def test_partial_initial_and_partial_rebalance_retarget_after_reversal(threshold):
    workspace, provider = threshold
    market = provider.market
    market.quotes[B, DAYS[1]] = market.quotes[B, DAYS[4]] = None
    market.closes[C, DAYS[3]] = 11
    for i, opens in [(2, (10.02, 9.97, 10.04)), (4, (12, 10, 10)), (5, (10.01, 9.99, 10.02))]:
        for symbol, price in zip(POOL, opens, strict=True):
            if market.quotes.get((symbol, DAYS[i]), {}) is not None:
                market.quotes[symbol, DAYS[i]] = {"open": price, "high": max(10, price), "low": min(10, price)}

    snapshot = sync_observed(workspace, provider, "etf_daily")["dev_snapshot_id"]
    _, report = discover_observed(workspace, "etf_daily", snapshot, "retry", initial_cash=30_000)
    candidate = report["candidate"]
    assert [(s["date"], s["purpose"], s["cycle"]) for s in candidate["signals"]] == [
        (DAYS[0], "initial", DAYS[0]), (DAYS[1], "initial", DAYS[0]),
        (DAYS[3], "rebalance", DAYS[3]), (DAYS[4], "rebalance", DAYS[3]),
    ]
    first, second, third, fourth = candidate["order_attempts"]
    assert first["shares"] == {A: 1000, B: 0, C: 1000}
    assert second["shares"] == {A: 1000, B: 1000, C: 900}
    assert third["expired"] == {B: "missing_observed_bar"} and third["fills"]
    assert fourth["batch_complete"] and len(fourth["fills"]) < 3
    state = report["candidate_state"]
    assert state["reference_prices"] == {A: 10.01, B: 9.99, C: 10.02}
    assert state["reference_date"] == DAYS[5]
    assert state["phase"] == "monitoring" and state["attempts"] == 0
    assert state["last_trigger"] == {"date": DAYS[3], "symbol": C, "close": 11, "reference": 10.04}


@pytest.mark.isolation
@MACOS
def test_only_four_distinct_failed_opens_then_pause_without_liquidation(threshold):
    workspace, provider = threshold
    for day in DAYS[1:5]:
        provider.market.quotes[B, day] = None
    provider.market.closes[A, DAYS[6]] = 12
    snapshot = sync_observed(workspace, provider, "etf_daily")["dev_snapshot_id"]
    _, report = discover_observed(workspace, "etf_daily", snapshot, "pause", initial_cash=30_000)
    candidate = report["candidate"]
    assert [a["date"] for a in candidate["order_attempts"]] == DAYS[1:5]
    assert candidate["equity_curve"][6]["nav"] == 32_000
    assert candidate["equity_curve"][-1]["shares"] == {A: 1000, B: 0, C: 1000}
    state = report["candidate_state"]
    assert state["reference_prices"] == {} and state["reference_date"] is None
    assert state["phase"] == "paused" and state["attempts"] == 4 and state["retry_count"] == 3
    assert state["warning"] == {
        "code": "retry_limit_exhausted", "date": DAYS[4], "purpose": "initial",
        "missing_openings": [B], "expired": {B: "missing_observed_bar"},
    }


@pytest.mark.isolation
@MACOS
def test_final_opening_exhausts_zero_retries_but_keeps_entire_prior_reference(threshold):
    workspace, provider = threshold
    config = workspace / "PrajnaStrategies/etf_daily/config"
    config.mkdir(exist_ok=True)
    (config / "parameters.json").write_text('{"max_retries": 0}')
    provider.market.closes[C, DAYS[12]] = 11
    provider.market.quotes[B, DAYS[13]] = None
    provider.market.closes[A, DAYS[13]] = 12
    snapshot = sync_observed(workspace, provider, "etf_daily")["dev_snapshot_id"]
    _, report = discover_observed(workspace, "etf_daily", snapshot, "final", initial_cash=30_000)
    state = report["candidate_state"]
    assert state["phase"] == "paused" and state["retry_count"] == 0
    assert state["warning"]["date"] == DAYS[13] and state["warning"]["purpose"] == "rebalance"
    assert state["reference_date"] == DAYS[1]
    assert state["reference_prices"] == {A: 10, B: 10, C: 10}
    assert [s["execution_date"] for s in report["candidate"]["signals"]] == [DAYS[1], DAYS[13]]


@pytest.mark.isolation
@MACOS
def test_four_named_variants_have_distinct_triggers_on_one_frozen_cycle(threshold):
    from test_v2_auto_history_cli import DATA

    workspace, provider = threshold
    for i, close in [(2, 10.6), (4, 11.1), (6, 11.6), (8, 12.1)]:
        provider.market.closes[A, DAYS[i]] = close
    sync = sync_observed(workspace, provider, "etf_daily")
    config = workspace / "PrajnaStrategies/etf_daily/config"
    config.mkdir(exist_ok=True)
    reports = []
    for pct, expected in [(5, [2, 4, 6, 8]), (10, [4, 6, 8]), (15, [6, 8]), (20, [8])]:
        variant = f"pct{pct}_rebalance"
        (config / "parameters.json").write_text(json.dumps({"threshold_pct": pct}))
        result = module_cli(
            DATA, "discover", "--strategy", "etf_daily", "--cycle", sync["cycle_id"],
            "--run", variant, "--variant", variant, "--initial-cash", "30000",
            "--transaction-cost-bps", "0", "--slippage-bps", "0", cwd=workspace,
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        report = json.loads((workspace / "PrajnaData/research_runs" / variant / "comparison.json").read_bytes())
        assert report["variant"] == variant and report["dev_snapshot_id"] == sync["dev_snapshot_id"]
        signals = report["candidate"]["signals"][1:]
        assert [s["date"] for s in signals] == [DAYS[i] for i in expected]
        assert [s["strategy_note"]["close"] for s in signals] == [10.6, 11.1, 11.6, 12.1][-len(expected):]
        assert all(a["zero_trade_satisfied"] for a in report["candidate"]["order_attempts"][1:])
        assert report["candidate_state"]["reference_date"] == DAYS[9]
        reports.append(report)
    assert len({r["research_identity"] for r in reports}) == 4
    assert all(r["benchmark"] == reports[0]["benchmark"] for r in reports)


@pytest.mark.isolation
@MACOS
def test_restarted_worker_deduplicates_openings_and_wont_fill_a_missing_reference(threshold):
    from dataclasses import replace

    from test_v2_decision_runtime import context

    from prajna_core.adapters.decision_runtime import PackageDecision
    from prajna_core.registry import load_package

    workspace, _ = threshold
    package = load_package(workspace / "PrajnaStrategies/etf_daily")
    params = {"max_retries": 1}
    decide = PackageDecision(package, params)
    flat = replace(context(DAYS[0]), shares=dict.fromkeys(POOL, 0))
    _, state = decide(flat, None)
    # Even a purportedly completed basket cannot substitute a closing mark
    # or a stale price for the missing third opening.
    current = {s: {"close": 10} for s in POOL}
    feedback = {"date": DAYS[1], "opening_prices": {A: 10, B: 10}, "batch_complete": True, "expired": {}}
    first = replace(flat, signal_date=DAYS[1], previous_order_attempted=feedback,
                    calendar_cursors={"observed_inputs": {"same_session_bars": current}})
    retry, state = decide(first, state)
    assert retry.purpose == "initial" and state["attempts"] == 1 and not state["reference_prices"]
    restored = PackageDecision(package, params)
    assert restored(first, json.loads(json.dumps(state))) == (retry, state)
    second = replace(first, signal_date=DAYS[2], previous_order_attempted={
        **feedback, "date": DAYS[2], "opening_prices": {A: 10.2, B: 10, C: 9.8},
    })
    hold, completed = restored(second, state)
    assert not hold.assets and completed["reference_prices"] == {A: 10.2, B: 10, C: 9.8}
    assert completed["attempts"] == completed["retry_count"] == 0
    assert restored(replace(second, signal_date=DAYS[3]), completed) == (hold, completed)
