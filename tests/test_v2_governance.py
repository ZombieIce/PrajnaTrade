import json
import multiprocessing
import os
import traceback
from dataclasses import FrozenInstanceError
from datetime import date, timedelta

import pytest

from prajna_core.contracts import (
    CandidateDigest,
    DataSnapshot,
    DateRange,
    SplitDescriptor,
    StrategyCodeIdentity,
)
from prajna_core.governance import QuotaExceeded, ValidationQuotaGate, redact_evidence


def evidence(**changes):
    return {
        "evidence_level": "E3",
        "data_kind": "synthetic",
        "verdict": "passed",
        "metric_buckets": {
            "excess_return": 0.126,
            "max_drawdown": -0.024,
            "cost_drag": 0.005,
        },
        "failure_codes": [],
        "applicability_tags": ["cn_etf", "1d"],
        **changes,
    }


def test_trusted_redaction_emits_only_frozen_bucketed_allowlist():
    source = evidence()
    summary = redact_evidence(source, scope="synthetic")
    expected = {
        "evidence_level": "E3",
        "scope": "synthetic",
        "data_kind": "synthetic",
        "verdict": "passed",
        "metric_buckets": {
            "excess_return": 0.13, "max_drawdown": -0.02, "cost_drag": 0.01,
        },
        "failure_codes": [],
        "applicability_tags": ["cn_etf", "1d"],
    }
    assert json.loads(json.dumps(summary.to_json())) == expected
    source["metric_buckets"]["cost_drag"] = 999
    summary.to_json()["metric_buckets"]["excess_return"] = 999
    assert summary.to_json() == expected
    with pytest.raises(FrozenInstanceError):
        summary.verdict = "failed"


SECRET = "2099-12-31 price=98765.4321 fills.candidate=[{nav:123456}]"


@pytest.mark.parametrize("changes", [
    {SECRET: [SECRET]},
    {"scope": "real"},
    {"round_detail": {"fills": {"candidate": [SECRET]}}},
    {"evidence_level": SECRET},
    {"data_kind": SECRET},
    {"verdict": SECRET},
    {"metric_buckets": {SECRET: [SECRET]}},
    {"metric_buckets": {"excess_return": SECRET, "max_drawdown": 0, "cost_drag": 0}},
    {"metric_buckets": {"excess_return": float("nan"), "max_drawdown": 0, "cost_drag": 0}},
    {"failure_codes": [SECRET]},
    {"failure_codes": SECRET},
    {"applicability_tags": [SECRET]},
    {"applicability_tags": "cn_etf"},
    {"notes": SECRET},
])
def test_redaction_rejects_raw_details_and_free_text_without_echoing(changes, caplog, capsys):
    with pytest.raises(ValueError) as caught:
        redact_evidence(evidence(**changes), scope="synthetic")
    rendered = "".join(traceback.format_exception(caught.value))
    assert SECRET not in rendered
    assert SECRET not in repr(caught.value)
    assert caught.value.__context__ is None
    assert caplog.text == ""
    assert capsys.readouterr() == ("", "")


def test_phase_one_rejects_real_e4_and_scope_spoofing():
    with pytest.raises(ValueError, match="Phase 1"):
        redact_evidence(evidence(evidence_level="E4", data_kind="real"), scope="real")
    with pytest.raises(ValueError, match="scope"):
        redact_evidence(evidence(), scope="real")
    with pytest.raises(ValueError):
        redact_evidence(evidence(), scope=SECRET)
    for kind in ("synthetic", "replay"):
        assert redact_evidence(
            evidence(evidence_level="E4", data_kind=kind), scope=kind,
        ).to_json()["evidence_level"] == "E4"


def snapshot(offset=0):
    days = []
    day = date(2025, 1, 1)
    while len(days) < offset + 100:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    calendar = days[offset:]
    return DataSnapshot(
        build_id=f"build-{offset}", snapshot_id=f"snapshot-{offset}",
        trading_calendar=calendar, as_of=calendar[-1],
        split_descriptor=SplitDescriptor(
            development=DateRange(calendar[0], calendar[69]),
            trailing=DateRange(calendar[70], calendar[-1]),
            development_hash=f"dev-{offset}", trailing_hash=f"trailing-{offset}",
        ),
    )


def candidate(data, variant=0):
    return CandidateDigest(
        strategy_code_identity=StrategyCodeIdentity.from_sources(
            f"strategy-{variant}", {"main.py": b"pass"}, {"variant": variant},
        ),
        runtime_identity={"engine": "test"}, execution_rules={}, valuation_rules={},
        cost_rules={}, data_snapshot=data, split_identity=data.split_identity,
    )


class CountingTrailingReader:
    def __init__(self):
        self.reads = 0

    def read(self, frozen_candidate):
        self.reads += 1
        return "trusted trailing payload"


def test_shifted_overlapping_round_cannot_reset_direction_quota(tmp_path):
    path = tmp_path / "quota.sqlite"
    data = snapshot()
    reader = CountingTrailingReader()
    first = ValidationQuotaGate(path).open_round(
        direction_key="D", auto_validation_limit=2, data_snapshot=data,
    )
    first.validate(candidate(data, 1), reader)
    first.validate(candidate(data, 2), reader)
    shifted = snapshot(10)
    assert len(set(data.trading_calendar[70:]) & set(shifted.trading_calendar[70:])) == 20
    second = ValidationQuotaGate(path).open_round(
        direction_key="D", auto_validation_limit=2, data_snapshot=shifted,
    )
    assert first.direction_id == second.direction_id
    with pytest.raises(QuotaExceeded):
        second.validate(candidate(shifted, 3), reader)
    assert reader.reads == 2
    independent = ValidationQuotaGate(path).open_round(
        direction_key="independent", auto_validation_limit=2, data_snapshot=shifted,
    )
    independent.validate(candidate(shifted, 4), reader)
    approval = second.gate.record_manual_admission(
        direction_key="D", candidate=candidate(shifted, 5), approved_by="operator",
    )
    manual = second.validate(candidate(shifted, 5), reader, manual_admission_id=approval)
    assert manual.reservation.manual_admission_id == approval
    assert manual.payload == "trusted trailing payload"
    assert reader.reads == 4
    with pytest.raises(QuotaExceeded):
        second.validate(candidate(shifted, 6), reader)


def test_reader_exception_is_sanitized_and_crash_replay_retains_one_debit(tmp_path, caplog):
    path = tmp_path / "quota.sqlite"
    data = snapshot()
    gate = ValidationQuotaGate(path)
    opened = gate.open_round(direction_key="D", auto_validation_limit=1, data_snapshot=data)
    frozen = candidate(data)

    class FailingReader:
        def read(self, frozen_candidate):
            # A second connection observes the committed debit before the first read.
            competing = ValidationQuotaGate(path).open_round(
                direction_key="D", auto_validation_limit=1, data_snapshot=data,
            )
            untouched = CountingTrailingReader()
            with pytest.raises(QuotaExceeded):
                competing.validate(candidate(data, 1), untouched)
            assert untouched.reads == 0
            raise RuntimeError(SECRET)

    with pytest.raises(ValueError) as caught:
        opened.validate(frozen, FailingReader())
    assert SECRET not in "".join(traceback.format_exception(caught.value))
    assert caught.value.__context__ is None
    assert SECRET not in caplog.text
    replay_round = ValidationQuotaGate(path).open_round(
        direction_key="D", auto_validation_limit=1, data_snapshot=data,
    )
    reader = CountingTrailingReader()
    resumed = replay_round.validate(frozen, reader)
    replayed = replay_round.validate(frozen, reader)
    assert resumed.reservation == replayed.reservation
    with pytest.raises(QuotaExceeded):
        replay_round.validate(candidate(data, 2), reader)
    assert reader.reads == 2


def validate_process(path, variant, barrier, results):
    data = snapshot()
    opened = ValidationQuotaGate(path).open_round(
        direction_key="D", auto_validation_limit=1, data_snapshot=data,
    )

    class ProcessReader:
        def read(self, frozen_candidate):
            results.put(("read", variant))
            return None

    barrier.wait(timeout=30)
    try:
        opened.validate(candidate(data, variant), ProcessReader())
    except QuotaExceeded:
        results.put(("blocked", variant))
    else:
        results.put(("won", variant))


def crash_process(path):
    data = snapshot()
    opened = ValidationQuotaGate(path).open_round(
        direction_key="D", auto_validation_limit=1, data_snapshot=data,
    )

    class CrashReader:
        def read(self, frozen_candidate):
            os._exit(73)

    opened.validate(candidate(data), CrashReader())


def test_concurrent_processes_racing_last_slot_allow_exactly_one_trailing_read(tmp_path):
    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    barrier = context.Barrier(2)
    processes = [
        context.Process(
            target=validate_process, args=(tmp_path / "quota.sqlite", variant, barrier, results),
        )
        for variant in (1, 2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=40)
        if process.is_alive():
            process.terminate()
            process.join()
            pytest.fail("Validation race did not terminate")
        assert process.exitcode == 0
    messages = [results.get(timeout=5) for _ in range(3)]
    results.close()
    results.join_thread()
    assert sorted(kind for kind, _ in messages) == ["blocked", "read", "won"]
    assert next(value for kind, value in messages if kind == "read") == next(
        value for kind, value in messages if kind == "won"
    )


def test_process_death_after_reservation_does_not_restore_or_double_charge_slot(tmp_path):
    path = tmp_path / "quota.sqlite"
    process = multiprocessing.get_context("spawn").Process(target=crash_process, args=(path,))
    process.start()
    process.join(timeout=30)
    if process.is_alive():
        process.terminate()
        process.join()
        pytest.fail("Crash worker did not terminate")
    assert process.exitcode == 73
    data = snapshot()
    opened = ValidationQuotaGate(path).open_round(
        direction_key="D", auto_validation_limit=1, data_snapshot=data,
    )
    reader = CountingTrailingReader()
    with pytest.raises(QuotaExceeded):
        opened.validate(candidate(data, 1), reader)
    assert reader.reads == 0
    recovered = opened.validate(candidate(data), reader)
    replay = opened.validate(candidate(data), reader)
    assert recovered.reservation == replay.reservation
    with pytest.raises(QuotaExceeded):
        opened.validate(candidate(data, 2), reader)
    assert reader.reads == 2


@pytest.mark.parametrize("invalid", [0, -1, True, 1.5, "2", None])
def test_operator_must_supply_positive_integer_allowance(tmp_path, invalid):
    gate = ValidationQuotaGate(tmp_path / "quota.sqlite")
    with pytest.raises(ValueError, match="positive integer"):
        gate.open_round(direction_key="D", auto_validation_limit=invalid, data_snapshot=snapshot())
    with pytest.raises(TypeError):
        gate.open_round(direction_key="D", data_snapshot=snapshot())


def test_snapshot_binding_and_direction_binding_cannot_be_bypassed(tmp_path):
    gate = ValidationQuotaGate(tmp_path / "quota.sqlite")
    data = snapshot()
    opened = gate.open_round(direction_key="D", auto_validation_limit=1, data_snapshot=data)
    reader = CountingTrailingReader()
    with pytest.raises(ValueError, match="snapshot"):
        opened.validate(candidate(snapshot(10)), reader)
    with pytest.raises(ValueError, match="manual_admission_id"):
        opened.validate(candidate(data), reader, manual_admission_id="")
    assert reader.reads == 0
    opened.validate(candidate(data), reader)
    other_direction = gate.open_round(
        direction_key="other", auto_validation_limit=1, data_snapshot=data,
    )
    with pytest.raises(ValueError, match="direction"):
        other_direction.validate(candidate(data), reader)
    assert reader.reads == 1


@pytest.mark.parametrize("offset,blocked", [(29, True), (30, False)])
def test_exact_session_overlap_not_calendar_envelope_controls_quota(tmp_path, offset, blocked):
    gate = ValidationQuotaGate(tmp_path / "quota.sqlite")
    data, shifted = snapshot(), snapshot(offset)
    reader = CountingTrailingReader()
    gate.open_round(direction_key="D", auto_validation_limit=1, data_snapshot=data).validate(
        candidate(data), reader,
    )
    opened = gate.open_round(direction_key="D", auto_validation_limit=1, data_snapshot=shifted)
    if blocked:
        with pytest.raises(QuotaExceeded):
            opened.validate(candidate(shifted), reader)
        assert reader.reads == 1
    else:
        opened.validate(candidate(shifted), reader)
        assert reader.reads == 2


def test_exhausted_historical_overlap_cannot_be_reset_by_another_shift_or_larger_k(tmp_path):
    gate = ValidationQuotaGate(tmp_path / "quota.sqlite")
    reader = CountingTrailingReader()
    for offset in (0, 29):
        data = snapshot(offset)
        gate.open_round(direction_key="D", auto_validation_limit=2, data_snapshot=data).validate(
            candidate(data), reader,
        )
    shifted = snapshot(58)
    opened = gate.open_round(direction_key="D", auto_validation_limit=20, data_snapshot=shifted)
    with pytest.raises(QuotaExceeded):
        opened.validate(candidate(shifted), reader)
    assert reader.reads == 2


def test_manual_reservation_does_not_consume_automatic_allowance(tmp_path):
    data = snapshot()
    opened = ValidationQuotaGate(tmp_path / "quota.sqlite").open_round(
        direction_key="D", auto_validation_limit=1, data_snapshot=data,
    )
    reader = CountingTrailingReader()
    approval = opened.gate.record_manual_admission(
        direction_key="D", candidate=candidate(data, 1), approved_by="operator",
    )
    manual = opened.validate(candidate(data, 1), reader, manual_admission_id=approval)
    assert manual.reservation.manual_admission_id == approval
    automatic = opened.validate(candidate(data, 2), reader)
    assert automatic.reservation.manual_admission_id is None
    with pytest.raises(QuotaExceeded):
        opened.validate(candidate(data, 3), reader)
    assert reader.reads == 2


@pytest.mark.parametrize("value", [True, None, float("inf"), float("-inf"), 10 ** 400])
def test_redaction_rejects_nonfinite_or_nonnumeric_metric_values(value):
    source = evidence()
    source["metric_buckets"]["cost_drag"] = value
    with pytest.raises(ValueError, match="metric"):
        redact_evidence(source, scope="synthetic")


def test_redaction_preserves_finite_codes_and_missing_fields_fail_closed():
    codes = [
        "excess_drawdown", "cost_drag", "low_fill_completion", "data_gap",
        "rule_violation", "regime_degradation", "other_policy_block",
    ]
    summary = redact_evidence(
        evidence(failure_codes=codes, verdict="failed", data_kind="real"), scope="real",
    )
    assert summary.to_json()["failure_codes"] == codes
    for name in evidence():
        incomplete = evidence()
        del incomplete[name]
        with pytest.raises(ValueError, match="fields"):
            redact_evidence(incomplete, scope="synthetic")


def test_manual_admission_must_be_a_recorded_single_use_approval_for_candidate_and_direction(tmp_path):
    gate = ValidationQuotaGate(tmp_path / "quota.sqlite")
    data = snapshot()
    opened = gate.open_round(direction_key="D", auto_validation_limit=1, data_snapshot=data)
    other = gate.open_round(direction_key="other", auto_validation_limit=1, data_snapshot=data)
    reader = CountingTrailingReader()
    opened.validate(candidate(data, 0), reader)
    approval = gate.record_manual_admission(
        direction_key=" D ", candidate=candidate(data, 1), approved_by="operator",
    )
    for round_, variant, forged in (
        (opened, 1, "agent-invented-approval"),
        (opened, 2, approval),
        (other, 1, approval),
    ):
        with pytest.raises(QuotaExceeded, match="manual admission") as failure:
            round_.validate(candidate(data, variant), reader, manual_admission_id=forged)
        assert forged not in str(failure.value)
    assert reader.reads == 1

    used = opened.validate(candidate(data, 1), reader, manual_admission_id=approval)
    assert used.reservation.manual_admission_id == approval
    replay = ValidationQuotaGate(gate.path).reserve(
        opened.round_id, candidate(data, 1), manual_admission_id=approval,
    )
    assert replay == used.reservation
    with pytest.raises(QuotaExceeded, match="manual admission"):
        opened.validate(candidate(data, 3), reader, manual_admission_id=approval)
    assert reader.reads == 2
