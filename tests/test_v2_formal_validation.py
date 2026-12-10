"""Synthetic acceptance tests at the trusted Validation and Human Admission seams."""

import sys
from dataclasses import replace
from pathlib import Path

import pytest
from test_stateful_rebalance_cli import make_bars_and_derived

from prajna_core.contracts import DateRange
from prajna_core.data.development import materialize_dev_projection
from prajna_core.governance import (
    FormalValidation,
    QuotaExceeded,
    ValidationExecutionError,
    ValidationPolicy,
    diagnostic_failure_codes,
)
from prajna_core.registry import load_package

SYMBOL = "SYNTHETIC_ETF"
DAYS = tuple(f"2020-01-{day:02d}" for day in (2, 3, 6, 7, 8, 9, 10, 13, 14, 15))


@pytest.fixture
def scenario(tmp_path):
    package = load_package(Path(__file__).resolve().parents[1] / "examples/strategies/demo_template")
    data = make_bars_and_derived(DAYS)
    for table in ("raw_bars", "derived"):
        data[table] = [row for row in data[table] if row["symbol"] == data[table][0]["symbol"]]
        for row, price in zip(data[table], [1000] * 7 + [10, 10, 12], strict=True):
            row["symbol"] = SYMBOL
            if table == "raw_bars":
                row.update(open=price, high=price, low=price, close=price)
            else:
                row["value"] = price
    development = materialize_dev_projection(
        data, dev_snapshots=tmp_path / "dev_snapshots", build_id="synthetic-build",
        snapshot_id="synthetic-snapshot", history_range=DateRange(DAYS[0], DAYS[-1]),
        as_of=DAYS[-1], data_kind="synthetic",
    )
    policy = ValidationPolicy(
        runtime_revision="synthetic-runtime-v1", initial_cash=10_000, transaction_cost_bps=0,
        stock_pool={
            "version": "synthetic-demo", "asset_class": "cn_etf",
            "execution_policy": "actual-open-lot-v1",
            "securities": [{"symbol": SYMBOL, "exchange": "SSE", "lot_size": 100}],
        },
    )
    runner = FormalValidation(tmp_path / "trusted_store")
    round_ = runner.quota.open_round(
        direction_key="demo", auto_validation_limit=1, data_snapshot=development.snapshot,
    )
    payload = {name: [row for row in rows if row["date"] in DAYS[7:]] for name, rows in data.items()}
    return package, development, policy, runner, round_, payload


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS restricted plugin runner required")
def test_formal_validation_freezes_debits_and_scores_demo_from_trailing_day_one(scenario):
    package, development, policy, runner, round_, payload = scenario
    params = {"cash_weight": 0.5}
    frozen = runner.freeze_candidate(package, development, policy, parameters=params)
    other = runner.freeze_candidate(package, development, policy)

    class Reader:
        reads = 0

        def read(self, candidate):
            self.reads += 1
            assert candidate == frozen
            assert candidate.strategy_code_identity == package.identity(params)
            with pytest.raises(QuotaExceeded):
                round_.gate.reserve(round_.round_id, other)
            return payload

    reader = Reader()
    result = runner.run(round_, package, development, policy, reader, parameters=params)
    assert result.receipt.candidate_digest == frozen.identity
    assert result.receipt.scoring_sessions == DAYS[7:]
    assert result.receipt.warmup_sessions == {"bars": DAYS[5:7]}
    assert result.receipt.metrics["strategy_return"] == pytest.approx(0.10)
    assert result.receipt.metrics["benchmark_return"] == pytest.approx(0.20)
    assert result.receipt.metrics["excess_max_drawdown"] == 0
    assert "max_drawdown" not in result.receipt.metrics
    assert result.summary.to_json() == {
        "evidence_level": "E3", "scope": "synthetic", "data_kind": "synthetic",
        "verdict": "passed", "metric_buckets": {
            "excess_return": -0.1, "max_drawdown": 0.0, "cost_drag": 0.0,
        },
        "failure_codes": [], "applicability_tags": ["cn_etf", "1d"],
    }
    restarted = FormalValidation(runner.path)
    replay_round = restarted.quota.open_round(
        direction_key="demo", auto_validation_limit=1, data_snapshot=development.snapshot,
    )
    assert restarted.run(replay_round, package, development, policy, reader, parameters=params) == result
    assert reader.reads == 1


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS restricted plugin runner required")
def test_human_admission_requires_exact_persisted_receipt_and_lifecycle_does_not_change_release(scenario):
    package, development, policy, runner, round_, payload = scenario
    package = replace(package, parameters={"cash_weight": 0.5})
    frozen = runner.freeze_candidate(package, development, policy)

    class Reader:
        def read(self, candidate):
            return payload

    receipt = runner.run(round_, package, development, policy, Reader()).receipt
    receipt_id = receipt.validation_receipt_id
    approval = {"admission_id": "synthetic-approval-1", "approved_by": "synthetic-operator"}
    reopened = FormalValidation(runner.path)
    changed = runner.freeze_candidate(
        replace(package, parameters={"cash_weight": 0.25}), development, policy,
    )
    with pytest.raises(ValueError, match="does not match"):
        reopened.admit(changed, scope="synthetic", validation_receipt_id=receipt_id, admission_record=approval)
    with pytest.raises(ValueError, match="Unknown Validation receipt"):
        reopened.admit(frozen, scope="synthetic", validation_receipt_id="a" * 64, admission_record=approval)
    with pytest.raises(ValueError, match="scope"):
        reopened.admit(frozen, scope="real", validation_receipt_id=receipt_id, admission_record=approval)

    release = reopened.admit(frozen, scope="synthetic", validation_receipt_id=receipt_id, admission_record=approval)
    before = release.to_json()
    assert before == {
        "release_id": release.release_id, "candidate_digest": frozen.identity,
        "validation_receipt_id": receipt_id, "admission_record": approval,
        "scope": "synthetic", "data_kind": "synthetic",
    }
    reopened.append_lifecycle(release.release_id, "paused")
    reopened.append_lifecycle(release.release_id, "retired")
    with pytest.raises(ValueError, match="retired"):
        reopened.append_lifecycle(release.release_id, "approved_tracking")

    reopened = FormalValidation(runner.path)
    assert reopened.release(release.release_id).to_json() == before
    assert reopened.admit(
        frozen, scope="synthetic", validation_receipt_id=receipt_id, admission_record=approval,
    ) == release
    assert [event.status for event in reopened.lifecycle(release.release_id)] == [
        "approved_tracking", "paused", "retired",
    ]


def test_discovery_identity_mismatch_fails_before_debit_or_read(scenario):
    package, development, policy, runner, round_, _ = scenario
    changed = replace(package, parameters={"cash_weight": 0.5})

    class Unreadable:
        def read(self, candidate):
            pytest.fail("Changed config must not open Trailing data")

    with pytest.raises(ValueError, match="StrategyCodeIdentity changed"):
        runner.run(round_, changed, development, policy, Unreadable(), expected_identity=package.identity())
    unchanged = runner.freeze_candidate(package, development, policy)
    round_.gate.reserve(round_.round_id, unchanged)
    with pytest.raises(ValueError, match="Unknown Validation receipt"):
        runner.admit(
            unchanged, scope="synthetic", validation_receipt_id="a" * 64,
            admission_record={"admission_id": "synthetic-approval", "approved_by": "synthetic-operator"},
        )


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS restricted plugin runner required")
def test_changed_trailing_rows_are_rejected_without_leaking_and_replay_retains_debit(scenario):
    package, development, policy, runner, round_, payload = scenario

    class ChangedReader:
        def read(self, candidate):
            bars = [{"date": DAYS[7], "open": 987654.12}, *payload["raw_bars"][1:]]
            return {**payload, "raw_bars": bars}

    with pytest.raises(ValidationExecutionError, match="Trailing execution failed; reservation retained") as failure:
        runner.run(round_, package, development, policy, ChangedReader())
    assert failure.value.__context__ is None and failure.value.__cause__ is None
    assert DAYS[7] not in str(failure.value) and "987654.12" not in str(failure.value)
    other = runner.freeze_candidate(package, development, policy, parameters={"cash_weight": 0.5})
    with pytest.raises(QuotaExceeded):
        round_.gate.reserve(round_.round_id, other)

    class Reader:
        def read(self, candidate):
            return payload

    restarted = FormalValidation(runner.path)
    assert restarted.run(round_, package, development, policy, Reader()).receipt.scoring_sessions == DAYS[7:]


@pytest.mark.parametrize(("metrics", "codes"), [
    ({"excess_return": 0.05, "excess_max_drawdown": 0.0, "cost_drag": 0.01}, ()),
    ({"excess_return": 0.05, "excess_max_drawdown": -0.03, "cost_drag": 0.01}, ("excess_drawdown",)),
    # 2% gross edge over the benchmark, entirely consumed by 3% extra costs.
    ({"excess_return": -0.01, "excess_max_drawdown": 0.02, "cost_drag": 0.03}, ("cost_drag",)),
    ({"excess_return": 0.0, "excess_max_drawdown": -0.01, "cost_drag": 0.02}, ("excess_drawdown", "cost_drag")),
    # Underperforming before costs is not a cost problem.
    ({"excess_return": -0.05, "excess_max_drawdown": 0.0, "cost_drag": 0.01}, ()),
    ({"excess_return": -0.05, "excess_max_drawdown": 0.0, "cost_drag": -0.01}, ()),
])
def test_diagnostic_failure_codes_flag_relative_drawdown_and_cost_consumed_edge(metrics, codes):
    assert diagnostic_failure_codes(metrics) == codes
