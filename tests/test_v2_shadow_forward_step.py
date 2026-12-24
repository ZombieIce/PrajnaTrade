"""Synthetic consumer-contract fixtures only; no actual source grant or strategy run."""

from datetime import datetime

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data.etf_shadow_forward_timing import classify_synthetic_forward_timing
from prajna_core.shadow.forward_drill_step import check_forward_drill_projection


@pytest.fixture
def descriptor_fixture():
    s, r, c, v = ["1" * 64, "2" * 64, "3" * 64, "4" * 64]
    dates = ["2030-01-02", "2030-01-03", "2030-01-04"]
    identity = {"account_id": "drill", "release_id": r, "candidate_digest": c, "validation_receipt_id": v,
                "validation_scoring_sessions": ["2030-01-01"], "warmup_sessions": 1,
                "account_roles": {"candidate": {"members": ["510300"]}}, "clock": {"cutoff": "15:31"}}
    approval = {"id": "independent"}
    current = {"dates": (), "head": "5" * 64, "attempts": []}
    grant = {"data_authorization_id": "grant", "source_digest": s, "calendar": dates}
    scope, purpose = "native_etf_shadow_forward_drill_projection_v1", "synthetic_forward_drill_economic_rehearsal"
    projection = {"scope": scope, "purpose": purpose, "data_kind": "synthetic", "actual_forward": False,
                  "formal_validation_eligible": False, "shadow_eligible": False, "status": "completed",
                  "clock": identity["clock"], "source_digest": s, "warmup": dates[:1], "dev_calendar": dates[1:2],
                  "selection": {"symbols": ["510300"], "fields": ["suspended", "etf_open", "etf_close"]}}
    packet = "6" * 64
    timing = {}
    for day in dates[:2]:
        field = "510300/etf_close"
        row = {"source_version": s, "packet_digest": packet, "fact_digest": "7" * 64, "receipt_digest": "8" * 64,
               "query_digest": "9" * 64, "effective_at": day + "T15:00:00+08:00", "received_at": day + "T15:29:00+08:00",
               "queryable_observed_by": day + "T15:30:00+08:00"}
        observations = {field: row}
        for opening_field in ("suspended", "etf_open"):
            observations["510300/" + opening_field] = {
                **row, "effective_at": day + "T09:30:00+08:00", "received_at": day + "T09:30:00+08:00",
                "queryable_observed_by": day + "T09:30:00+08:00",
            }
        classifier = classify_synthetic_forward_timing(calendar=dates, session=day, source_version=s,
                                                       required=list(observations), observations=observations,
                                                       scheduled_phase="primary_18",
                                                       job_at=datetime.fromisoformat(day + "T18:00:00+08:00"))
        timing[day] = {"cutoff": classifier["cutoff"], "job_at": classifier["job_at"], "data_mode": "synthetic_forward_drill",
                       "actual_forward": False, "receipt_digest": packet, "opening_eligibility_verified": True,
                       "opening_status": {"510300": "opening_observed"}, "classification": classifier}
    descriptor = {"scope": "named_shadow_forward_drill_authority_v1", "purpose": purpose, "data_kind": "synthetic",
                  "mode": "forward_drill", "actual_forward": False, "status": "ready", "reasons": [],
                  "data_authorization_id": "grant", "source_digest": s, "account_approval_id": "independent",
                  **{key: identity[key] for key in ("account_id", "release_id", "candidate_digest", "validation_receipt_id")},
                  "prior_head": current["head"], "sessions": dates[1:2], "session_refs": dict.fromkeys(dates[:2], packet),
                  "timing": timing, "projection_digest": digest(projection)}
    return identity, approval, current, grant, projection, descriptor


def test_independent_descriptor_keeps_opening_and_cutoff_separate(descriptor_fixture):
    *_, descriptor = descriptor_fixture
    result = check_forward_drill_projection(*descriptor_fixture)
    assert result["timing"]["opening_eligibility_verified"] is True
    assert result["timing"]["classification"]["opening_eligibility_verified"] is False
    assert result["timing"]["classification"]["authority_granted"] is False
    assert result["session_ref"] == descriptor["session_refs"]["2030-01-03"]


@pytest.mark.parametrize("fault", ["actual_forward", "wrong_source", "wrong_head", "wrong_date", "opening_missing",
                                   "opening_flag_only", "wrong_role", "wrong_packet", "wrong_projection", "wrong_scope", "late_open"])
def test_consumer_refuses_mismatched_forward_descriptor(descriptor_fixture, fault):
    identity, approval, current, grant, projection, descriptor = descriptor_fixture
    latest = descriptor["timing"]["2030-01-03"]
    if fault == "actual_forward":
        descriptor["actual_forward"] = True
    elif fault == "wrong_source":
        descriptor["source_digest"] = "a" * 64
    elif fault == "wrong_head":
        descriptor["prior_head"] = "a" * 64
    elif fault == "wrong_date":
        descriptor["sessions"] = ["2030-01-04"]
    elif fault == "opening_missing":
        latest["opening_eligibility_verified"] = False
    elif fault == "opening_flag_only":
        latest["opening_status"]["510300"] = "opening_unproven"
    elif fault == "late_open":
        latest["classification"]["evidence_archive"]["510300/etf_open"]["queryable_observed_by"] = "2030-01-03T09:31:00+08:00"
    elif fault == "wrong_role":
        projection["selection"]["symbols"] = ["510500"]
        descriptor["projection_digest"] = digest(projection)
    elif fault == "wrong_packet":
        latest["receipt_digest"] = "a" * 64
    elif fault == "wrong_projection":
        descriptor["projection_digest"] = "a" * 64
    else:
        projection["scope"] = "native_etf_shadow_replay_projection_v1"
        descriptor["projection_digest"] = digest(projection)
    with pytest.raises(ValueError):
        check_forward_drill_projection(identity, approval, current, grant, projection, descriptor)


def test_missed_forward_descriptor_has_no_economic_projection(descriptor_fixture):
    identity, approval, current, grant, projection, descriptor = descriptor_fixture
    descriptor.update(status="missed", reasons=["opening_queryability_unproven"], projection_digest=None)
    descriptor["timing"]["2030-01-03"]["opening_eligibility_verified"] = False
    descriptor["timing"]["2030-01-03"]["opening_status"]["510300"] = "opening_unproven"
    with pytest.raises(ValueError, match="cannot contain"):
        check_forward_drill_projection(identity, approval, current, grant, projection, descriptor)
    assert check_forward_drill_projection(identity, approval, current, grant, None, descriptor)["status"] == "missed"
