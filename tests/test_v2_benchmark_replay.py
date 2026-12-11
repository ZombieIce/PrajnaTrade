"""Synthetic Define-to-Discovery and trusted Formal basket acceptance."""

import json
import sys
from datetime import date, timedelta

import pytest
from cli_helpers import module_cli

from prajna_core.contracts import DateRange
from prajna_core.data.development import materialize_dev_projection
from prajna_core.governance import FormalValidation, ValidationPolicy
from prajna_core.registry import load_package

SYMBOLS = tuple(f"SYNTHETIC_ETF_{letter}" for letter in "ABCDE")
A, B = SYMBOLS[:2]
POOL = {
    "version": "synthetic-basket", "asset_class": "cn_etf",
    "execution_policy": "actual-open-lot-v1",
    "securities": [{"symbol": symbol, "exchange": "SSE", "lot_size": 100} for symbol in SYMBOLS],
}
STATEFUL = f'''from prajna_core.contracts import TargetAllocationIntent


def decide(context, state, params):
    if state is None:
        return TargetAllocationIntent(weights={{{A!r}: 0.5, "CASH": 0.5}}), {{"started": True}}
    state = {{"cash": context.cash, "shares": context.shares[{A!r}], "attempted": context.previous_order_attempted is not None}}
    return TargetAllocationIntent(), state
'''
MACOS = pytest.mark.skipif(sys.platform != "darwin", reason="macOS restricted plugin runner required")


@pytest.fixture
def workspace(tmp_path):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    result = module_cli(
        "prajna_core.registry.define", "--strategies-root", strategies,
        "--pool", *SYMBOLS, "--frequency", "1d", "--benchmark", A, B, "--confirm",
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    (strategies / "etf_daily/strategy/decision.py").write_text(STATEFUL)
    return tmp_path


def panel(calendar, prices):
    result = {"calendar": [{"date": day} for day in calendar], "raw_bars": [], "derived": [], "corporate_actions": []}
    for day in calendar:
        for symbol in SYMBOLS:
            opening, close = prices.get((day, symbol), (10, 10))
            stamp = f"{day}T15:03:00+08:00"
            result["raw_bars"].append({
                "date": day, "symbol": symbol, "open": opening, "high": max(opening, close),
                "low": min(opening, close), "close": close, "volume": 20000,
                "available_at": stamp, "availability_evidence": "synthetic-close", "trading_status": "trading",
            })
            result["derived"].append({
                "date": day, "symbol": symbol, "value": close,
                "available_at": stamp, "availability_evidence": "synthetic-unadjusted",
            })
    return result


def materialize(workspace, data):
    calendar = [row["date"] for row in data["calendar"]]
    return materialize_dev_projection(
        data, dev_snapshots=workspace / "PrajnaData/dev_snapshots",
        build_id="trusted-full-build", snapshot_id="trusted-full-snapshot",
        history_range=DateRange(calendar[0], calendar[-1]), as_of=calendar[-1], data_kind="synthetic",
    )


def discover(workspace, dev, name, *, initial_cash=10000):
    policy = workspace / "policy.json"
    policy.write_text(json.dumps({
        "runtime_revision": "synthetic-basket-v1", "initial_cash": initial_cash,
        "transaction_cost_bps": 0, "stock_pool": POOL,
    }))
    result = module_cli(
        "prajna_core.data", "discover", "--strategies-root", workspace / "PrajnaStrategies",
        "--data-root", workspace / "PrajnaData", "--strategy", "etf_daily", "--policy", policy,
        "--dev-snapshot", dev.projection.dev_snapshot_id, "--run", name,
        cwd=workspace, timeout=120,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    status = json.loads(result.stdout)
    return status, json.loads((workspace / "PrajnaData/research_runs" / name / "comparison.json").read_text())


@pytest.mark.parametrize("opening", [20, 10], ids=["gap", "flat"])
@pytest.mark.isolation
@MACOS
def test_public_discovery_sizes_at_next_open_and_candidate_observes_actual_prajna_state(workspace, opening):
    calendar = tuple(f"2024-01-{day:02d}" for day in (29, 30, 31)) + (
        "2024-02-01", "2024-02-02", "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
    )
    data = panel(calendar, {(calendar[1], A): (opening, 10), (calendar[-1], A): (123456, 123456)})
    dev = materialize(workspace, data)
    status, replay = discover(workspace, dev, "gap")
    assert status["scope"] == "development" and status["data_kind"] == "synthetic"
    assert replay["scoring_sessions"] == list(dev.projection.dev_calendar)
    assert "trusted-full" not in json.dumps(replay) and "123456" not in json.dumps(replay)
    baseline, strategy = replay["benchmark"], replay["candidate"]
    assert {s: w for s, w in baseline["signals"][0]["target_weights"].items() if w} == {A: 0.5, B: 0.5}
    assert strategy["signals"][0]["target_weights"][A] == 0.5
    opening_point = baseline["equity_curve"][1]
    shares, cash = (200, 1000) if opening == 20 else (500, 0)
    assert opening_point["holdings"][A]["quantity"] == shares
    assert opening_point["holdings"][B]["quantity"] == 500
    assert opening_point["cash"] == cash
    assert replay["candidate_state"] == {"cash": 10000 - opening * shares, "shares": shares, "attempted": True}
    assert len(strategy["signals"]) == 1


@pytest.mark.isolation
@MACOS
def test_formal_monthly_benchmark_scores_actual_trailing_rebalance_without_reporting_daily_detail(workspace):
    start = date(2024, 1, 4)
    days = tuple((start + timedelta(days=i)).isoformat() for i in range(31) if (start + timedelta(days=i)).weekday() < 5)
    split = len(days) * 7 // 10
    assert days[split] == "2024-01-25"
    prices = {(day, symbol): (25, 25) for day in days for symbol in SYMBOLS}
    prices["2024-01-30", A] = (50, 50)
    prices["2024-01-31", A] = (50, 50)
    prices["2024-02-01", A] = (50, 50)
    prices["2024-02-02", A] = (50, 25)
    data = panel(days, prices)
    dev = materialize(workspace, data)
    package = load_package(workspace / "PrajnaStrategies/etf_daily")
    policy = ValidationPolicy(
        runtime_revision="synthetic-basket-v1", initial_cash=100_000, transaction_cost_bps=0, stock_pool=POOL,
    )
    formal = FormalValidation(workspace / "PrajnaData/trusted_store")
    round_ = formal.quota.open_round(direction_key="synthetic-replay", auto_validation_limit=1, data_snapshot=dev.snapshot)

    class TrustedFixtureReader:
        def read(self, candidate):
            return {name: [row for row in rows if row["date"] in days[split:]] for name, rows in data.items()}

    result = formal.run(round_, package, dev, policy, TrustedFixtureReader())
    assert result.receipt.verdict == "passed"
    assert result.receipt.metrics["benchmark_return"] == pytest.approx(0.125)
    assert result.receipt.metrics["strategy_return"] == pytest.approx(0.0)
    assert result.receipt.scoring_sessions == days[split:]
    assert "2024-02-02" not in json.dumps(result.summary.to_json())


@pytest.mark.isolation
@MACOS
def test_development_monthly_return_and_no_rebalance_control_on_same_data(workspace):
    (workspace / "PrajnaStrategies/etf_daily/strategy/decision.py").write_text(
        STATEFUL.replace(f"{{{A!r}: 0.5, \"CASH\": 0.5}}", f"{{{A!r}: 0.5, {B!r}: 0.5}}"),
    )
    days = (
        "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02",
        "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
    )
    prices = {(day, symbol): (25, 25) for day in days for symbol in SYMBOLS}
    prices[days[2], A] = prices[days[3], A] = (50, 50)
    prices[days[4], A] = (50, 25)
    dev = materialize(workspace, panel(days, prices))
    _, replay = discover(workspace, dev, "monthly", initial_cash=100000)
    baseline, candidate = replay["benchmark"], replay["candidate"]
    assert [(row["date"], row["execution_date"]) for row in baseline["signals"]] == [
        ("2024-01-29", "2024-01-30"), ("2024-02-01", "2024-02-02"),
    ]
    last_trade = baseline["equity_curve"][4]
    assert last_trade["cash"] == 0
    assert last_trade["holdings"][A]["quantity"] == 1500
    assert last_trade["holdings"][B]["quantity"] == 3000
    assert baseline["metrics"]["ending_equity"] == 112500
    assert candidate["metrics"]["ending_equity"] == 100000


@pytest.mark.isolation
@MACOS
def test_month_end_initial_signal_freezes_next_month_and_does_not_rebalance_again_that_close(workspace):
    days = (
        "2024-01-31", "2024-02-01", "2024-02-02", "2024-02-05", "2024-02-06",
        "2024-02-07", "2024-02-08",
    )
    dev = materialize(workspace, panel(days, {}))
    _, replay = discover(workspace, dev, "construction-month")
    assert [(row["date"], row["execution_date"]) for row in replay["benchmark"]["signals"]] == [
        ("2024-01-31", "2024-02-01"),
    ]
