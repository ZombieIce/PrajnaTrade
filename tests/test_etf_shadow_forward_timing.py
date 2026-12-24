"""Pure synthetic forward-clock decisions; never call a provider or read prices."""
from datetime import datetime

import pytest

from prajna_core.data.etf_shadow_forward_timing import classify_synthetic_forward_timing

DAY, NEXT = "2030-02-01", "2030-02-04"
CALENDAR = [DAY, NEXT, "2030-02-05"]
SOURCE = "1" * 64
REQUIRED = ["510300/etf_close", "510300/suspended"]


def stamp(clock, day=DAY):
    return f"{day}T{clock}+08:00"


def evidence(*, effective="15:00:00", received="15:30:00", query="15:31:00"):
    return {"source_version": SOURCE, "packet_digest": "2" * 64, "fact_digest": "3" * 64,
            "receipt_digest": "4" * 64 if received else None, "query_digest": "5" * 64 if query else None,
            "effective_at": stamp(effective), "received_at": stamp(received) if received else None,
            "queryable_observed_by": stamp(query) if query else None}


def classify(observations=None, *, phase="primary_18", job="18:00:00", job_day=DAY, prior=None, **changes):
    inputs = {"calendar": CALENDAR, "session": DAY, "source_version": SOURCE, "required": REQUIRED,
              "observations": dict.fromkeys(REQUIRED, evidence()) if observations is None else observations,
              "scheduled_phase": phase, "job_at": datetime.fromisoformat(stamp(job, job_day)), "prior_status": prior}
    return classify_synthetic_forward_timing(**(inputs | changes))


def test_exact_cutoff_and_private_scope_are_only_synthetic_readiness():
    result = classify()
    assert result["status"] == "ready" and result["may_compute_decision"] is True
    assert result["scope"] == "synthetic_forward_timing_rehearsal_v1"
    assert result["data_kind"] == "synthetic" and result["actual_forward"] is False
    assert result["authority_granted"] is False and result["opening_eligibility_verified"] is False
    assert result["evidence_archive"][REQUIRED[0]]["queryable_observed_by"] == stamp("15:31:00")
    assert result["cutoff"] == stamp("15:31:00")
    assert result == classify(dict(reversed(list(dict.fromkeys(REQUIRED, evidence()).items()))))


@pytest.mark.parametrize(("row", "status", "reason"), [
    (evidence(received="15:31:01", query="15:32:00"), "late", "received_after_cutoff"),
    (evidence(query="15:31:01"), "late", "queryability_not_proven_by_cutoff"),
    (evidence(received=None, query=None), "missing", "receipt_missing"),
    (evidence(query=None), "missing", "queryability_unproven"),
])
def test_whole_pool_never_treats_late_or_unproven_as_ready(row, status, reason):
    result = classify({REQUIRED[0]: evidence(), REQUIRED[1]: row})
    assert result["status"] == status and not result["may_compute_decision"]
    assert result["input_status"][REQUIRED[1]]["reasons"] == [reason]
    assert result["decision_status"] == "missed"


def test_successful_empty_source_result_is_missing_not_zero():
    result = classify({})
    assert result["status"] == "missing" and not result["may_compute_decision"]
    assert all(row["reasons"] == ["fact_missing"] for row in result["input_status"].values())
    assert result["evidence_archive"] == {}


def test_18_missing_cannot_be_revived_at_21_even_with_timely_archive():
    missing = classify({})
    assert missing["decision_status"] == "missed"
    late = classify(phase="recheck_21", job="21:00:00", prior="missed")
    assert late["status"] == "missed" and not late["may_compute_decision"]
    assert all(row["state"] == "timely" for row in late["input_status"].values())
    # If the earlier job never committed any terminal state, same-day
    # processing may use evidence verifiably present before cutoff.
    assert classify(phase="recheck_21", job="21:05:00")["may_compute_decision"]
    assert classify(phase="recheck_21", job="21:05:00", prior="committed")["status"] == "committed"


def test_21_cannot_use_a_late_readback_to_reconstruct_the_day():
    obs = dict.fromkeys(REQUIRED, evidence(query="18:00:00"))
    result = classify(obs, phase="recheck_21", job="21:00:00")
    assert result["status"] == "late" and not result["may_compute_decision"]


def test_next_observed_session_recovery_never_recreates_a_close_order():
    result = classify(phase="recovery_0830", job="08:30:00", job_day=NEXT)
    assert result["status"] == "recovery_only" and not result["may_compute_decision"]
    assert result["next_session"] == NEXT
    holiday = classify(phase="recovery_0830", job="08:30:00", job_day="2030-02-02")
    assert holiday["status"] == "not_due" and not holiday["may_compute_decision"]
    assert not classify(phase="primary_18", job="18:00:00", job_day=NEXT)["may_compute_decision"]
    late = classify(phase="recovery_0830", job="10:00:00", job_day=NEXT)
    assert late["recovery_late"] and not late["may_compute_decision"]


@pytest.mark.parametrize(("phase", "job"), [("primary_18", "17:59:59"), ("primary_18", "21:00:00"), ("recheck_21", "20:59:59")])
def test_job_slot_drift_does_not_open_another_slot(phase, job):
    assert classify(phase=phase, job=job)["status"] == "not_due"


@pytest.mark.parametrize("changes", [
    {"source_version": "f" * 64}, {"packet_digest": "not-a-digest"},
    {"receipt_digest": None}, {"query_digest": None},
    {"received_at": stamp("14:59:59")}, {"queryable_observed_by": stamp("15:29:59")},
    {"queryable_observed_by": stamp("18:01:00")}, {"effective_at": stamp("15:00:00", "2030-02-02")},
    {"effective_at": "2030-02-01T15:00:00"}, {"value": "must not accept a price payload"},
])
def test_wrong_source_clock_or_malformed_evidence_fails_closed(changes):
    with pytest.raises(ValueError):
        classify({REQUIRED[0]: evidence() | changes})


def test_missing_and_late_reasons_remain_distinct_and_archive_identity_changes():
    mixed = classify({REQUIRED[0]: evidence(query="15:32:00")})
    assert mixed["status"] == "missing" and mixed["late_keys"] == [REQUIRED[0]]
    assert mixed["missing_keys"] == [REQUIRED[1]]
    assert mixed["archive_digest"] != classify()["archive_digest"]
    assert classify(calendar=[DAY, NEXT])["archive_digest"] != classify()["archive_digest"]


def test_wrong_required_calendar_or_mode_never_implicitly_advances():
    with pytest.raises(ValueError):
        classify(required=REQUIRED + REQUIRED[:1])
    with pytest.raises(ValueError):
        classify({"unapproved/key": evidence()})
    with pytest.raises(ValueError):
        classify(calendar=[NEXT, DAY])
    with pytest.raises(ValueError):
        classify(phase="forward")
    with pytest.raises(ValueError):
        classify(prior="ready")
    with pytest.raises(ValueError):
        classify(job_at=datetime(2030, 2, 1, 18))
