"""Synthetic-only rehearsal for real-forward timing policy, not a data reader.

The eventual caller must obtain this metadata from the independently verified
Data source, account, clock and authorization. A digest-shaped string or a
caller-provided timestamp is not evidence of receipt, readback, or authority.
This pure classifier never enables a real source, account, scheduler or order.
"""
from collections.abc import Mapping, Sequence
from datetime import datetime, time

from prajna_core.contracts.schema import digest, sha256_text, text
from prajna_core.contracts.schema import session as trading_session
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff

_SCOPE = "synthetic_forward_timing_rehearsal_v1"
_PHASES = {"primary_18", "recheck_21", "recovery_0830"}
_FIELDS = {"source_version", "packet_digest", "fact_digest", "receipt_digest", "query_digest",
           "effective_at", "received_at", "queryable_observed_by"}
_MISSING = {"fact_missing", "receipt_missing", "queryability_unproven"}
_LABELS = {"ready": "合成输入及时，仍非执行授权", "late": "超过决策截点，不能补造信号",
           "missing": "输入或时点证明缺失，停止决策", "missed": "本日已错过，不可恢复决策",
           "committed": "本日已有提交，不重复决策", "recovery_only": "次交易日恢复检查，不补造前日订单",
           "not_due": "非约定处理窗口，不推进账户"}


def _aware(value, label):
    if not isinstance(value, str):
        raise ValueError(f"Expected {label} ISO timestamp")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            raise ValueError
    except ValueError:
        raise ValueError(f"Expected aware {label} timestamp") from None
    return parsed


def _optional_proof(row, field, clock_field):
    if row[field] is None and row[clock_field] is None:
        return None
    if row[field] is None or row[clock_field] is None:
        raise ValueError("Shadow timing digest and timestamp must be bound together")
    sha256_text(row[field], "observation evidence digest")
    return _aware(row[clock_field], "observed")


def _observation(row, source_version, cutoff, job_at):
    if not isinstance(row, Mapping) or set(row) != _FIELDS or row["source_version"] != source_version:
        raise ValueError("Shadow timing metadata differs from its exact source or schema")
    for field in ("packet_digest", "fact_digest"):
        sha256_text(row[field], field)
    effect = _aware(row["effective_at"], "effective")
    received = _optional_proof(row, "receipt_digest", "received_at")
    queryable = _optional_proof(row, "query_digest", "queryable_observed_by")
    if (effect.astimezone(cutoff.tzinfo).date() != cutoff.date() or effect > job_at
            or received is not None and not effect <= received <= job_at
            or queryable is not None and (received is None or not received <= queryable <= job_at)):
        raise ValueError("Shadow timing session or receipt/readback chronology differs")
    reasons = []
    if received is None:
        reasons.append("receipt_missing")
    else:
        if received > cutoff:
            reasons.append("received_after_cutoff")
        if queryable is None:
            reasons.append("queryability_unproven")
        elif received <= cutoff < queryable:
            reasons.append("queryability_not_proven_by_cutoff")
    state = "missing" if set(reasons) & _MISSING else ("late" if reasons else "timely")
    # The exact archive identity is a metadata reference, not a body proof.
    # Normalize every timestamp to the release's Shanghai clock for output.
    archive = dict(row)
    for field, value in (("effective_at", effect), ("received_at", received), ("queryable_observed_by", queryable)):
        archive[field] = value.astimezone(cutoff.tzinfo).isoformat() if value is not None else None
    return {"state": state, "reasons": reasons}, archive


def _due(phase, job, day, next_session):
    actual = job.date().isoformat()
    clock = job.time()
    if phase == "primary_18":
        return actual == day and time(18) <= clock < time(21)
    if phase == "recheck_21":
        return actual == day and clock >= time(21)
    # Recovery is deliberately not a decision slot, even if delayed after
    # the next observed market open. No guessed weekend/holiday calendar.
    return actual == next_session and clock >= time(8, 30)


def classify_synthetic_forward_timing(*, calendar, session: str, source_version: str, required,
                                      observations, scheduled_phase: str, job_at: datetime,
                                      prior_status: str | None = None):
    """Classify one invented session from metadata only; never grant authority.

    ``calendar``, ``session``, ``required``, the source version and all clock
    fields are stand-ins for a future *verified* authority and real clock.
    Required keys represent same-session observed market facts (not earlier
    corporate-action announcements). The caller must separately establish
    actual opening eligibility, corporate-event coverage, account/head, and
    independent source/authorization. This module opens no files or network.

    ``prior_status`` is a terminal ledger state (or absent), not a caller's
    suggestion to redo a completed or missed decision. The future account
    transaction, not this classifier, enforces its actual immutable value.
    """
    if not isinstance(calendar, Sequence) or isinstance(calendar, (str, bytes)) or not calendar:
        raise ValueError("Expected exact ordered independent observed calendar")
    calendar = [trading_session(day, "observed calendar session") for day in calendar]
    if calendar != sorted(set(calendar)):
        raise ValueError("Expected exact ordered independent observed calendar")
    trading_session(session, "forward timing session")
    if (session not in calendar or not isinstance(scheduled_phase, str) or scheduled_phase not in _PHASES
            or prior_status not in (None, "missed", "committed")):
        raise ValueError("Expected exact scheduled synthetic timing session and terminal state")
    sha256_text(source_version, "immutable forward source version")
    if (not isinstance(required, Sequence) or isinstance(required, (str, bytes)) or not required
            or not isinstance(observations, Mapping)):
        raise ValueError("Expected exact required input identities and timing metadata")
    keys = sorted(text(key, "required field identity") for key in required)
    if len(set(keys)) != len(keys) or not set(observations) <= set(keys):
        raise ValueError("Unexpected or duplicate Shadow source input identity")
    if not isinstance(job_at, datetime) or job_at.utcoffset() is None:
        raise ValueError("Expected aware synthetic job timestamp")
    cutoff = observed_signal_cutoff(session, observed_signal_clock())
    job = job_at.astimezone(cutoff.tzinfo)
    index = calendar.index(session)
    next_session = calendar[index + 1] if index + 1 < len(calendar) else None
    states, archive = {}, {}
    for key in keys:
        if key not in observations:
            states[key] = {"state": "missing", "reasons": ["fact_missing"]}
        else:
            states[key], archive[key] = _observation(observations[key], source_version, cutoff, job)
    missing = [key for key, row in states.items() if row["state"] == "missing"]
    late = [key for key, row in states.items() if set(row["reasons"]) - _MISSING]
    due = _due(scheduled_phase, job, session, next_session)
    decision = "not_attempted"
    if not due:
        status = "not_due"
    elif scheduled_phase == "recovery_0830":
        status = decision = "recovery_only"
    elif prior_status is not None:
        status = decision = prior_status
    elif missing or late:
        status, decision = ("missing" if missing else "late"), "missed"
    else:
        status, decision = "ready", "eligible_inputs"
    calendar_id = digest(calendar)
    archive_id = digest({"scope": _SCOPE, "session": session, "source_version": source_version,
                         "calendar_digest": calendar_id, "required": keys, "evidence_archive": archive})
    return {"scope": _SCOPE, "data_kind": "synthetic", "actual_forward": False, "authority_granted": False,
            "opening_eligibility_verified": False, "session": session, "next_session": next_session,
            "source_version": source_version, "calendar_digest": calendar_id, "cutoff": cutoff.isoformat(), "job_at": job.isoformat(),
            "scheduled_phase": scheduled_phase, "prior_status": prior_status, "status": status,
            "recovery_late": due and scheduled_phase == "recovery_0830" and job.time() >= time(9, 30),
            "status_zh": _LABELS[status], "decision_status": decision, "may_compute_decision": status == "ready",
            "input_status": states, "late_keys": late, "missing_keys": missing,
            "evidence_archive": archive, "archive_digest": archive_id}
