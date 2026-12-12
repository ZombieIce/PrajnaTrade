"""Synthetic Define-to-Discovery and trusted Formal basket acceptance."""

import json
import sys
from datetime import date, timedelta

import pytest
from cli_helpers import module_cli

from prajna_core.adapters.ml4t_research import ML4TResearchAdapter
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
        "--pool", *SYMBOLS, "--frequency", "1d", "--date-axis", "authority", "--benchmark", A, B, "--confirm",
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


def materialize(workspace, data, **options):
    calendar = [row["date"] for row in data["calendar"]]
    return materialize_dev_projection(
        data, dev_snapshots=workspace / "PrajnaData/dev_snapshots",
        build_id="trusted-full-build", snapshot_id="trusted-full-snapshot",
        history_range=DateRange(calendar[0], calendar[-1]), as_of=calendar[-1], data_kind="synthetic",
        **options,
    )


def discovery_cli(workspace, dev, name, *, initial_cash=10000, trading_cost_policy=None):
    policy = workspace / "policy.json"
    policy.write_text(json.dumps({
        "runtime_revision": "synthetic-basket-v1", "initial_cash": initial_cash,
        "transaction_cost_bps": 0, "slippage_bps": 0, "stock_pool": POOL, "trading_cost_policy": trading_cost_policy,
    }))
    return module_cli(
        "prajna_core.data", "discover", "--strategies-root", workspace / "PrajnaStrategies",
        "--data-root", workspace / "PrajnaData", "--strategy", "etf_daily", "--policy", policy,
        "--dev-snapshot", dev.projection.dev_snapshot_id, "--run", name,
        cwd=workspace, timeout=120,
    )


def discover(workspace, dev, name, **options):
    result = discovery_cli(workspace, dev, name, **options)
    assert result.returncode == 0, (result.stdout, result.stderr)
    status = json.loads(result.stdout)
    return status, json.loads((workspace / "PrajnaData/research_runs" / name / "comparison.json").read_text())


@pytest.fixture
def trusted_synthetic_benchmark(monkeypatch):
    from prajna_core.governance import validation

    compare = validation.run_research_comparison
    observed = []

    def verify_trusted_synthetic_comparison(*args, **kwargs):
        strategy, baseline = compare(*args, **kwargs)
        assert baseline.receipt["data_kind"] == "synthetic"
        observed.append({"candidate": strategy.receipt, "benchmark": baseline.receipt})
        return strategy, baseline

    monkeypatch.setattr(validation, "run_research_comparison", verify_trusted_synthetic_comparison)
    return observed


def protected_benchmark(workspace, data, dev, name, observed, *, initial_cash=10000, trading_cost_policy=None):
    policy = ValidationPolicy(
        runtime_revision="synthetic-basket-v1", initial_cash=initial_cash, transaction_cost_bps=0,
        stock_pool=POOL, trading_cost_policy=trading_cost_policy,
    )
    package = load_package(workspace / "PrajnaStrategies/etf_daily")
    formal = FormalValidation(workspace / "PrajnaData/trusted_store" / name)
    round_ = formal.quota.open_round(direction_key=name, auto_validation_limit=1, data_snapshot=dev.snapshot)
    dates = [row["date"] for row in data["calendar"]]
    trailing = dates[len(dates) * 7 // 10:]

    class TrustedFixtureReader:
        def read(self, candidate):
            return {name: [row for row in rows if row["date"] in trailing] for name, rows in data.items()}

    before = len(observed)
    result = formal.run(round_, package, dev, policy, TrustedFixtureReader())
    assert len(observed) == before + 1
    assert result.receipt.scoring_sessions == tuple(trailing)
    assert not any(day in json.dumps(result.summary.to_json()) for day in trailing)
    return observed[-1]["benchmark"]


def benchmark_in_stage(workspace, data, name, stage, observed, *, compare_both=False, **policy):
    if stage == "discovery":
        _, replay = discover(workspace, materialize(workspace, data), name, **policy)
        return replay if compare_both else replay["benchmark"]

    # Give the protected reader exactly the same six-session hand-calculated
    # scenario as Discovery; an unrelated prefix is projected for Development.
    dates = [row["date"] for row in data["calendar"]]
    desired = dates[:len(dates) * 7 // 10]
    first = date.fromisoformat(desired[0])
    prefix, offset = [], 0
    while len(prefix) < len(desired) * 10 // 3 - len(desired):
        offset += 1
        day = first - timedelta(days=offset)
        if day.weekday() < 5:
            prefix.append(day.isoformat())
    prehistory = panel(reversed(prefix), {})
    protected = {name: prehistory.get(name, []) + [row for row in rows if row["date"] in desired]
                 for name, rows in data.items()}
    baseline = protected_benchmark(workspace, protected, materialize(workspace, protected), name, observed, **policy)
    return observed[-1] if compare_both else baseline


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


@pytest.mark.isolation
@MACOS
def test_discovery_delayed_leg_only_completes_its_frozen_target(workspace):
    days = (
        "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02",
        "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
    )
    data = panel(days, {
        (days[1], A): (10, 6), (days[2], A): (6, 6), (days[2], B): (5, 5),
    })
    for row in data["raw_bars"]:
        if (row["date"], row["symbol"]) == (days[1], B):
            row["open"] = None
    _, replay = discover(workspace, materialize(workspace, data), "delayed")
    benchmark = replay["benchmark"]
    first_open, recovered = benchmark["equity_curve"][1:3]
    assert first_open["holdings"][A]["quantity"] == 500
    assert first_open["holdings"][B]["quantity"] == 0
    assert first_open["cash"] == 5000
    assert recovered["holdings"][A]["quantity"] == 500
    assert recovered["holdings"][B]["quantity"] == 1000
    assert recovered["cash"] == 0
    assert [(row["date"], row["symbol"], row["quantity"]) for row in benchmark["fills"][:2]] == [
        (days[1], A, 500), (days[2], B, 1000),
    ]

_MINIMUM_COMMISSION = {
    "version": "dated-trading-cost-v1",
    "schedule": [{
        "policy_id": "synthetic-minimum", "effective_from": "2024-01-01",
        "minimum_commission": 5, "commission_rate": 0, "transfer_fee_rate": 0,
        "buy_tax_rate": 0, "sell_tax_rate": 0,
    }],
}


@pytest.mark.parametrize("stage", ["discovery", "formal"])
@pytest.mark.isolation
@MACOS
def test_month_end_replaces_old_pending_leg_before_a_blocked_open(workspace, stage, trusted_synthetic_benchmark):
    days = (
        "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02",
        "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
    )
    data = panel(days, {(days[4], B): (5, 5), (days[5], A): (20, 20), (days[5], B): (5, 5)})
    for row in data["raw_bars"]:
        if row["symbol"] == B and row["date"] in days[1:4] or (row["date"], row["symbol"]) == (days[4], A):
            row["open"] = None
    benchmark = benchmark_in_stage(workspace, data, "month-expiry", stage, trusted_synthetic_benchmark)
    assert benchmark["cancellations"] == [{
        "date": days[4], "cycle": "2024-01", "symbol": B, "target_amount": 5000,
        "target_position_quantity": None, "remaining_order_quantity": None,
        "reason": "replaced_by_new_month",
    }]
    assert not [row for row in benchmark["fills"] if row["date"] == days[4]]
    blocked = next(row for row in benchmark["order_attempts"] if row["date"] == days[4])
    assert {row["reason"] for row in blocked["lot_orders"]} == {"equity_basis_unknown"}
    assert [(row["symbol"], row["side"], row["quantity"]) for row in benchmark["fills"]
            if row["date"] == days[5]] == [(A, "sell", 200), (B, "buy", 1500)]
    assert benchmark["equity_curve"][5]["cash"] == 1500


@pytest.mark.parametrize("stage", ["discovery", "formal"])
@pytest.mark.isolation
@MACOS
def test_commission_consumes_buying_power_without_preferential_lots(workspace, stage, trusted_synthetic_benchmark):
    days = (
        "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02",
        "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
    )
    data = panel(days, {(days[2], A): (5, 5), (days[2], B): (7, 7)})
    fees = {"initial_cash": 2000, "trading_cost_policy": _MINIMUM_COMMISSION}
    benchmark = benchmark_in_stage(workspace, data, "commission", stage, trusted_synthetic_benchmark, **fees)
    package = workspace / "PrajnaStrategies/etf_daily/manifest.yaml"
    source = package.read_text()
    prefix, separator, benchmark_config = source.partition("benchmark:\n")
    package.write_text(prefix + separator + benchmark_config.replace(f"- {A}\n  - {B}\n", f"- {B}\n  - {A}\n"))
    assert package.read_text() != source
    reversed_ = benchmark_in_stage(workspace, data, "reversed", stage, trusted_synthetic_benchmark, **fees)
    assert benchmark["fills"] == reversed_["fills"]
    first = benchmark["order_attempts"][0]
    assert first["status"] == "not_filled"
    assert [(row["symbol"], row["remaining_order_quantity"], row["reason"]) for row in first["lot_orders"]] == [
        (A, 100, "cash_constrained"), (B, 100, "cash_constrained"),
    ]
    assert [(row["date"], row["symbol"], row["quantity"], row["fee"]) for row in benchmark["fills"][:2]] == [
        (days[2], A, 100, 5), (days[2], B, 100, 5),
    ]
    assert benchmark["equity_curve"][2]["cash"] == 790



@pytest.mark.isolation
@MACOS
def test_formal_preserves_target_shares_across_fee_shortfall_and_late_leg(workspace):
    jan = date(2024, 1, 4)
    days = tuple((jan + timedelta(days=i)).isoformat() for i in range(31) if (jan + timedelta(days=i)).weekday() < 5)
    split = len(days) * 7 // 10
    assert days[split:split + 4] == ("2024-01-25", "2024-01-26", "2024-01-29", "2024-01-30")
    data = panel(days, {
        (day, symbol): (price, price) for day in days[split + 2:] for symbol, price in ((A, 5), (B, 7))
    })
    for row in data["raw_bars"]:
        if (row["date"], row["symbol"]) == (days[split + 2], B):
            row["status_available_at"] = days[split + 2] + "T10:01:00+08:00"
    for row in data["raw_bars"]:
        if (row["date"], row["symbol"]) == (days[split + 3], B):
            row.update(open=8, high=8)
    dev = materialize(workspace, data)
    package = load_package(workspace / "PrajnaStrategies/etf_daily")
    policy = ValidationPolicy(
        runtime_revision="synthetic-basket-fees", initial_cash=2000, transaction_cost_bps=0,
        stock_pool=POOL, trading_cost_policy=_MINIMUM_COMMISSION,
    )
    formal = FormalValidation(workspace / "PrajnaData/trusted_store")
    round_ = formal.quota.open_round(direction_key="synthetic-basket-delay", auto_validation_limit=1,
                                    data_snapshot=dev.snapshot)

    class TrustedFixtureReader:
        def read(self, candidate):
            return {name: [row for row in rows if row["date"] in days[split:]] for name, rows in data.items()}

    result = formal.run(round_, package, dev, policy, TrustedFixtureReader())
    assert result.receipt.metrics["benchmark_return"] == pytest.approx(-0.055)
    assert result.receipt.metrics["strategy_return"] == pytest.approx(0.0)
    assert result.receipt.scoring_sessions == days[split:]
    assert "low_fill_completion" in result.receipt.failure_codes
    assert "2024-01-30" not in json.dumps(result.summary.to_json())


@pytest.mark.parametrize("stage", ["discovery", "formal"])
@pytest.mark.isolation
@MACOS
def test_rebalance_buys_share_only_net_sell_proceeds_proportionally(workspace, stage, trusted_synthetic_benchmark):
    days = (
        "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02",
        "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
    )
    c = SYMBOLS[2]
    prices = {(day, A): (30, 30) for day in days[3:]}
    prices.update({(day, c): (5, 5) for day in days[3:]})
    data = panel(days, prices)
    package = workspace / "PrajnaStrategies/etf_daily/manifest.yaml"
    source = package.read_text()
    prefix, separator, benchmark = source.partition("benchmark:\n")
    package.write_text(prefix + separator + benchmark.replace(f"- {B}\n", f"- {B}\n  - {c}\n", 1))
    cost_rules = {
        **_MINIMUM_COMMISSION,
        "schedule": [
            {**_MINIMUM_COMMISSION["schedule"][0], "minimum_commission": 0},
            {**_MINIMUM_COMMISSION["schedule"][0], "policy_id": "synthetic-february",
             "effective_from": days[3], "minimum_commission": 2000},
        ],
    }
    baseline = benchmark_in_stage(
        workspace, data, "proportional", stage, trusted_synthetic_benchmark,
        initial_cash=30000, trading_cost_policy=cost_rules,
    )
    trades = [row for row in baseline["fills"] if row["date"] == days[4]]
    assert [(row["symbol"], row["side"], row["quantity"], row["fee"]) for row in trades] == [
        (A, "sell", 500, 2000), (B, "buy", 200, 2000), (c, "buy", 1300, 2000),
    ]
    # 13,000 sale funds were split 1:2 over the 5,000 / 10,000 raw deficits.
    # After minimum commissions and lot truncation, spending is 4,000 + 8,500.
    point = baseline["equity_curve"][4]
    assert point["cash"] == 500 and point["nav"] == 39000
    attempt = next(row for row in baseline["order_attempts"] if row["date"] == days[4])
    assert {row["symbol"]: row["remaining_order_quantity"] for row in attempt["lot_orders"]} == {
        A: 0, B: 300, c: 700,
    }



@pytest.mark.parametrize("field", ["open_conflict", "status_conflict", "execution_blocker"])
@pytest.mark.isolation
@MACOS
def test_band_optional_development_retains_negative_open_evidence(workspace, field):
    days = (
        "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02",
        "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
    )
    data = panel(days, {})
    row = next(row for row in data["raw_bars"] if (row["date"], row["symbol"]) == (days[1], A))
    row[field] = "quote_available_after_session" if field == "execution_blocker" else True
    _, replay = discover(workspace, materialize(workspace, data), "conflicting-open")
    for account in (replay["candidate"], replay["benchmark"]):
        assert not [fill for fill in account["fills"] if (fill["date"], fill["symbol"]) == (days[1], A)]
    fills = replay["benchmark"]["fills"]
    assert [(fill["date"], fill["symbol"], fill["quantity"]) for fill in fills[:2]] == [
        (days[1], B, 500), (days[2], A, 500),
    ]


@pytest.mark.isolation
@MACOS
def test_band_optional_development_does_not_certify_a_conflicting_held_close(workspace):
    days = (
        "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02",
        "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
    )
    data = panel(days, {})
    row = next(row for row in data["raw_bars"] if (row["date"], row["symbol"]) == (days[2], A))
    row.update(close_conflict=True)
    _, replay = discover(workspace, materialize(workspace, data), "conflicting-close")
    assert replay["benchmark"]["equity_curve"][2]["nav"] is None
    assert replay["benchmark"]["metrics"]["total_return"] is None


@pytest.mark.parametrize("timely", [True, False], ids=["timely", "after-open"])
@pytest.mark.isolation
@MACOS
def test_band_optional_development_preserves_share_adjustment_proof_and_cutoff(workspace, timely):
    days = (
        "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02",
        "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
    )
    data = panel(days, {(day, A): (5, 5) for day in days[2:]})
    data["corporate_actions"] = [{
        "date": days[2], "symbol": A, "type": "share_adjustment", "sequence": 1, "ratio": 2,
        "available_at": days[2] + ("T09:00:00+08:00" if timely else "T09:31:00+08:00"),
        "availability_evidence": "synthetic-original-action-proof-never-in-development",
    }]
    dev = materialize(workspace, data)
    _, replay = discover(workspace, dev, "split-proof")
    assert "synthetic-original-action-proof-never-in-development" not in json.dumps(replay)
    assert "synthetic-original-action-proof-never-in-development" not in json.dumps(dev.projection.to_json())
    point = replay["benchmark"]["equity_curve"][2]
    assert point["holdings"][A]["quantity"] == (1000 if timely else 500)
    assert point["nav"] == (10000 if timely else None)



@pytest.mark.isolation
@MACOS
def test_formal_and_development_replay_the_same_band_optional_evidence(workspace):
    start = date(2024, 1, 2)
    days = tuple((start + timedelta(days=i)).isoformat() for i in range(24)
                 if (start + timedelta(days=i)).weekday() < 5)
    first_trailing = len(days) * 7 // 10
    # At first opening A must wait because its open is in conflict. Meanwhile
    # B buys 500 shares and then receives a timely 2-for-1 split without a gain.
    prices = {(day, B): (5, 5) for begin, end in ((0, first_trailing), (first_trailing, len(days)))
              for day in days[begin + 2:end]}
    prices.update({(days[begin + 1], A): (1, 10) for begin in (0, first_trailing)})
    data = panel(days, prices)
    for begin in (0, first_trailing):
        opened, split_day = days[begin + 1:begin + 3]
        next(row for row in data["raw_bars"] if (row["date"], row["symbol"]) == (opened, A))[
            "open_conflict"
        ] = True
        data["corporate_actions"].append({
            "date": split_day, "symbol": B, "type": "share_adjustment", "sequence": 1, "ratio": 2,
            "available_at": split_day + "T09:00:00+08:00",
            "availability_evidence": "synthetic-action-with-authoritative-proof",
        })
    dev = materialize(workspace, data)
    _, visible = discover(workspace, dev, "band-optional-parity")
    account = visible["benchmark"]
    assert account["equity_curve"][1]["holdings"][A]["quantity"] == 0
    assert account["equity_curve"][2]["holdings"][B]["quantity"] == 1000
    assert account["metrics"]["total_return"] == 0.0
    package = load_package(workspace / "PrajnaStrategies/etf_daily")
    policy = ValidationPolicy(
        runtime_revision="synthetic-band-optional-parity", initial_cash=10000, transaction_cost_bps=0, stock_pool=POOL,
    )
    formal = FormalValidation(workspace / "PrajnaData/trusted_store")
    round_ = formal.quota.open_round(direction_key="synthetic-evidence-parity", auto_validation_limit=1,
                                    data_snapshot=dev.snapshot)

    class TrustedFixtureReader:
        def read(self, candidate):
            return {name: [row for row in rows if row["date"] in days[first_trailing:]] for name, rows in data.items()}

    protected = formal.run(round_, package, dev, policy, TrustedFixtureReader())
    assert protected.receipt.metrics["benchmark_return"] == 0.0


@pytest.mark.isolation
@MACOS
def test_typed_discovery_cannot_certify_historical_projection_evidence(workspace):
    days = ("2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02")
    data = panel(days, {})
    dev = materialize(workspace, data, execution_evidence_version=None)
    assert len(ML4TResearchAdapter(dev.path).frame()) == 3 * len(SYMBOLS)
    result = discovery_cli(workspace, dev, "legacy-projection")
    assert result.returncode == 2
    assert "lacks execution evidence" in json.loads(result.stdout)["error"]
    assert not (workspace / "PrajnaData/research_runs/legacy-projection/comparison.json").exists()


def dividend_fact(day, stage, **terms):
    return {
        "date": day, "symbol": A, "event_id": "synthetic-distribution", "stage": stage,
        "available_at": f"{day}T11:00:00+08:00", "availability_evidence": "synthetic-issuer",
        "source": "synthetic-issuer", "source_role": "issuer_announcement",
        "implementation_reference": "synthetic-publication", "security_class": "ETF", **terms,
    }


@pytest.mark.isolation
@MACOS
def test_discovery_dividend_is_receivable_then_restricted_cash_until_a_newly_signaled_cycle(workspace):
    days = (
        "2024-01-26", "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01",
        "2024-02-02", "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
    )
    prices = {(day, A): (5, 5) for day in days[2:]}
    prices[days[5], B] = (8, 8)
    data = panel(days, prices)
    data["dividend_facts"] = [
        dividend_fact(days[0], "implementation", record_date=days[1], ex_date=days[2], cash_per_share_cny=5),
        dividend_fact(days[3], "correction", pay_date=days[3]),
        # This out-of-slice disclosure must never appear in Development.
        dividend_fact(days[-1], "correction", pay_date=days[-1], cash_per_share_cny=123456),
    ]
    for row in data["raw_bars"]:
        if (row["date"], row["symbol"]) == (days[1], B):
            row["open"] = None
    _, replay = discover(
        workspace, materialize(workspace, data), "dividend", initial_cash=2000,
        trading_cost_policy=_MINIMUM_COMMISSION,
    )
    benchmark = replay["benchmark"]
    rows = {row["date"]: row for row in benchmark["equity_curve"]}
    assert rows[days[2]]["dividend_receivables"] == 500
    assert rows[days[2]]["nav"] == 1995
    assert rows[days[3]]["dividend_receivables"] == 0
    assert rows[days[3]]["cash"] == 1495
    assert rows[days[3]]["buying_power"] == 995
    assert rows[days[3]]["restricted_dividend_cash"] == 500
    assert rows[days[3]]["nav"] == 1995
    assert rows[days[4]]["holdings"][B]["quantity"] == 0
    assert rows[days[5]]["holdings"][B]["quantity"] == 100
    assert rows[days[5]]["cash"] == 690
    assert rows[days[5]]["restricted_dividend_cash"] == 0
    assert "123456" not in json.dumps(replay)


@pytest.mark.parametrize("amount_known", [True, False], ids=["pay-day-unknown", "amount-unknown"])
@pytest.mark.isolation
@MACOS
def test_discovery_does_not_invent_dividend_amount_or_credit_unconfirmed_vendor_date(workspace, amount_known):
    days = (
        "2024-01-26", "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01",
        "2024-02-02", "2024-02-05",
    )
    data = panel(days, {(day, A): (9, 9) for day in days[2:]})
    terms = {"cash_per_share_cny": 1} if amount_known else {}
    data["dividend_facts"] = [
        dividend_fact(days[0], "implementation", record_date=days[1], ex_date=days[2], **terms),
        {**dividend_fact(days[2], "correction", pay_date=days[2]), "source_role": "vendor"},
    ]
    _, replay = discover(workspace, materialize(workspace, data), "unconfirmed-dividend")
    for account in (replay["benchmark"], replay["candidate"]):
        close = account["equity_curve"][2]
        assert close["cash"] == (0 if account is replay["benchmark"] else 5000)
        if amount_known:
            assert close["dividend_receivables"] == 500
            assert close["nav"] == 10000
            assert account["metrics"]["total_return"] == 0.0
        else:
            assert close["nav"] is None
            assert account["metrics"]["total_return"] is None


@pytest.mark.parametrize("amount_known", [True, False], ids=["confirmed-payment", "amount-unknown"])
@pytest.mark.isolation
@MACOS
def test_protected_synthetic_basket_dividends_are_scored_or_explicitly_insufficient(workspace, amount_known):
    start = date(2024, 1, 4)
    days = tuple((start + timedelta(days=i)).isoformat() for i in range(31) if (start + timedelta(days=i)).weekday() < 5)
    split = len(days) * 7 // 10
    entry, record, ex, pay = days[split:split + 4]
    assert (entry, record, ex, pay) == ("2024-01-25", "2024-01-26", "2024-01-29", "2024-01-30")
    prices = {(day, A): (9, 9) for day in days[split + 2:]}
    data = panel(days, prices)
    data["dividend_facts"] = [
        dividend_fact(days[split - 1], "implementation", record_date=record, ex_date=ex,
                      **({"cash_per_share_cny": 1} if amount_known else {})),
        dividend_fact(pay, "correction", pay_date=pay),
    ]
    dev = materialize(workspace, data)
    package = load_package(workspace / "PrajnaStrategies/etf_daily")
    policy = ValidationPolicy(
        runtime_revision="synthetic-basket-v1", initial_cash=10000, transaction_cost_bps=0, stock_pool=POOL,
    )
    formal = FormalValidation(workspace / "PrajnaData/trusted_store")
    round_ = formal.quota.open_round(direction_key="synthetic-dividend", auto_validation_limit=1, data_snapshot=dev.snapshot)

    class TrustedFixtureReader:
        def read(self, candidate):
            return {name: [row for row in rows if row["date"] in days[split:]] for name, rows in data.items()}

    result = formal.run(round_, package, dev, policy, TrustedFixtureReader())
    if amount_known:
        assert result.receipt.verdict == "passed"
        assert result.receipt.metrics["strategy_return"] == pytest.approx(0.0)
        assert result.receipt.metrics["benchmark_return"] == pytest.approx(0.0)
    else:
        assert result.receipt.verdict == "insufficient_evidence"
        assert result.receipt.metrics["strategy_return"] is None
        assert result.receipt.metrics["benchmark_return"] is None
        assert result.summary.metric_buckets["excess_return"] is None
    assert pay not in json.dumps(result.summary.to_json())
    assert formal.run(round_, package, dev, policy, TrustedFixtureReader()).receipt == result.receipt


@pytest.mark.isolation
@MACOS
def test_ex_day_buyer_never_acquires_preopening_record_date_entitlement(workspace):
    days = (
        "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02",
        "2024-02-05", "2024-02-06",
    )
    data = panel(days, {})
    data["dividend_facts"] = [
        dividend_fact(days[0], "implementation", record_date=days[0], ex_date=days[1], cash_per_share_cny=3),
        dividend_fact(days[2], "correction", pay_date=days[2]),
    ]
    _, replay = discover(workspace, materialize(workspace, data), "after-record")
    for account in (replay["candidate"], replay["benchmark"]):
        initial_fill = account["equity_curve"][1]
        credit_day = account["equity_curve"][2]
        assert initial_fill["holdings"][A]["quantity"] == 500
        assert credit_day["dividends"]["booked"] == []
        assert credit_day["dividend_receivables"] == 0
        assert credit_day["nav"] == 10000


@pytest.mark.parametrize("stage", ["discovery", "formal"])
@pytest.mark.parametrize("amount_at_open", [True, False], ids=["known", "unknown-until-close"])
@pytest.mark.isolation
@MACOS
def test_ex_date_open_freezes_only_with_point_in_time_dividend_valuation(
    workspace, stage, amount_at_open, trusted_synthetic_benchmark,
):
    record, ex_date = "2024-02-01", "2024-02-02"
    if stage == "discovery":
        days = (
            "2024-01-26", "2024-01-29", "2024-01-30", "2024-01-31", record, ex_date,
            "2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08",
        )
    else:
        start = date(2024, 1, 4)
        days = tuple((start + timedelta(days=i)).isoformat() for i in range(31)
                     if (start + timedelta(days=i)).weekday() < 5)
    data = panel(days, {(day, A): (8, 8) for day in days if day >= ex_date})
    data["dividend_facts"] = [
        dividend_fact(
            "2024-01-26", "implementation", record_date=record, ex_date=ex_date,
            **({"cash_per_share_cny": 2} if amount_at_open else {}),
        ),
    ]
    if not amount_at_open:
        data["dividend_facts"].append(dividend_fact(ex_date, "correction", cash_per_share_cny=2))
    dev = materialize(workspace, data)
    if stage == "discovery":
        _, replay = discover(workspace, dev, "ex-date-freeze")
        benchmark = replay["benchmark"]
    else:
        benchmark = protected_benchmark(workspace, data, dev, "synthetic-ex-open", trusted_synthetic_benchmark)

    # A goes ex at 8, B remains 10, and both held 500 shares at the record close.
    # The announced 1,000 receivable restores equity to 10,000, not spendable cash.
    # Omitting it would freeze 4,500 per leg and wrongly sell 100 B shares.
    attempt = next(row for row in benchmark["order_attempts"] if row["date"] == ex_date)
    orders = {row["symbol"]: row for row in attempt["lot_orders"]}
    assert not any(row["date"] == ex_date for row in benchmark["fills"])
    if amount_at_open:
        assert orders[A]["target_amount"] == orders[B]["target_amount"] == 5000
        assert orders[A]["target_position_quantity"] == 600
        assert orders[A]["remaining_order_quantity"] == 100
        assert orders[B]["target_position_quantity"] == 500
        assert orders[B]["remaining_order_quantity"] == 0
    else:
        assert all(row["target_amount"] is None and row["reason"] == "equity_basis_unknown"
                   for row in orders.values())
    point = next(row for row in benchmark["equity_curve"] if row["date"] == ex_date)
    assert point["holdings"][A]["quantity"] == point["holdings"][B]["quantity"] == 500
    assert point["dividend_receivables"] == 1000 and point["nav"] == 10000
    assert point["cash"] == point["buying_power"] == 0
    assert len(point["dividends"]["entitlements"]) == 1


@pytest.mark.parametrize("stage", ["discovery", "formal"])
@pytest.mark.parametrize("standalone", [False, True], ids=["unproven", "verified-close"])
@pytest.mark.isolation
@MACOS
def test_late_status_cannot_supply_benchmark_valuation_before_its_session(
    workspace, stage, standalone, trusted_synthetic_benchmark,
):
    days = ("2024-01-24", "2024-01-25", "2024-01-26", "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01")
    data = panel(days, {(days[2], A): (12, 12)})
    row = next(row for row in data["raw_bars"] if row["date"] == days[2] and row["symbol"] == A)
    row.update(
        open=None, close_available_at=f"{days[2]}T15:03:00+08:00",
        status_available_at=f"{days[3]}T10:00:00+08:00",
    )
    if standalone:
        row["valuation_basis"] = "observed_close_status_unverified"
    replay = benchmark_in_stage(
        workspace, data, "late-status-valuation", stage, trusted_synthetic_benchmark, compare_both=True,
    )
    for receipt in (replay["candidate"], replay["benchmark"]):
        observation = receipt["equity_curve"][2]
        assert observation["date"] == days[2]
        assert observation["holdings"][A]["quantity"] == 500
        assert not [fill for fill in receipt["fills"] if fill["date"] == days[2]]
        assert observation["nav"] == (11_000 if standalone else None)
        assert receipt["metrics"]["total_return"] == (0.0 if standalone else None)
