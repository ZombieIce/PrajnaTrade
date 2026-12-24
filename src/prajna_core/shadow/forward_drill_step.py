"""Independent synthetic forward drill advancement; never an actual market path."""

from datetime import datetime

from prajna_core.contracts.schema import digest, sha256_text, text
from prajna_core.market.pit import session_cutoff
from prajna_core.shadow.named_daily import next_account_day

from .forward_drill_state import verify_forward_drill_approval
from .named_data_grant_check import (
    FORWARD_DRILL_DATA_PURPOSE,
    check_forward_drill_grant,
    data_grant_expiry,
    require_named_forward_drill_data_grant,
)
from .named_release import open_shadow_release_lease, restore_shadow_package


def check_forward_drill_projection(identity, approval, current, grant, projection, descriptor):
    """Rebind an actual independently leased Data descriptor; metadata alone grants nothing."""
    if any(descriptor.get(key) != value for key, value in {
        "scope": "named_shadow_forward_drill_authority_v1", "purpose": FORWARD_DRILL_DATA_PURPOSE,
        "data_kind": "synthetic", "mode": "forward_drill", "actual_forward": False,
        "data_authorization_id": grant["data_authorization_id"], "source_digest": grant["source_digest"],
        "account_approval_id": approval["id"], "prior_head": current["head"],
        **{key: identity[key] for key in ("account_id", "release_id", "candidate_digest", "validation_receipt_id")},
    }.items()):
        raise ValueError("Forward drill Data descriptor differs from its exact account, grant or prefix")
    ready = descriptor["status"] == "ready"
    if ready:
        if (descriptor["reasons"] or projection is None or descriptor["projection_digest"] != digest(projection)
                or any(projection.get(key) != value for key, value in {
                    "scope": "native_etf_shadow_forward_drill_projection_v1", "purpose": FORWARD_DRILL_DATA_PURPOSE,
                    "status": "completed", "actual_forward": False, "data_kind": "synthetic", "clock": identity["clock"],
                    "source_digest": grant["source_digest"], "formal_validation_eligible": False, "shadow_eligible": False,
                }.items())):
            raise ValueError("Expected the separately authorized native synthetic forward drill projection")
    elif (descriptor["status"] != "missed" or not descriptor["reasons"] or projection is not None
          or descriptor["projection_digest"] is not None):
        raise ValueError("Missed forward drill input cannot contain an economic projection")
    warmup = grant["calendar"][:identity["warmup_sessions"]]
    sessions = descriptor["sessions"]
    dates = [*warmup, *sessions]
    if (len(sessions) != len(current["dates"]) + 1 or tuple(sessions[:-1]) != current["dates"]
            or dates != grant["calendar"][:len(dates)] or dates != sorted(set(dates))
            or dates[0] <= identity["validation_scoring_sessions"][-1]
            or set(descriptor["session_refs"]) != set(dates) or set(descriptor["timing"]) != set(dates)):
        raise ValueError("Forward drill reader did not bind the exact next independent post-Validation prefix")
    if ready and (projection["warmup"] != warmup or projection["dev_calendar"] != sessions
                  or projection["selection"]["symbols"] != identity["account_roles"]["candidate"]["members"]
                  or set(projection["selection"]["fields"]) != {"etf_open", "etf_close", "suspended"}):
        raise ValueError("Forward drill projection differs from the admitted price-only calendar/basket")

    members = set(identity["account_roles"]["candidate"]["members"])
    for day in dates:
        ref = sha256_text(descriptor["session_refs"][day], "independent forward drill packet reference")
        proof = descriptor["timing"][day]
        classification = proof["classification"]
        if (proof["data_mode"] != "synthetic_forward_drill" or proof["actual_forward"] is not False
                or proof["receipt_digest"] != ref
                or classification["scope"] != "synthetic_forward_timing_rehearsal_v1"
                or classification["data_kind"] != "synthetic" or classification["actual_forward"] is not False
                or classification["authority_granted"] is not False or classification["opening_eligibility_verified"] is not False
                or classification["session"] != day or classification["source_version"] != grant["source_digest"]
                or classification["calendar_digest"] != digest(grant["calendar"]) or classification["prior_status"] is not None
                or classification["cutoff"] != proof["cutoff"] or classification["job_at"] != proof["job_at"]
                or classification["scheduled_phase"] != "primary_18" or set(proof["opening_status"]) != members
                or any(item["packet_digest"] != ref for item in classification["evidence_archive"].values())):
            raise ValueError("Forward drill packet, timing or opening evidence differs")
        # The pure classifier's 15:31 evidence cannot substitute for Data's
        # independent 09:30 opening proof (known halt is not tradability).
        if ready or day != dates[-1]:
            if (classification["decision_status"] != "eligible_inputs" or classification["status"] != "ready"
                    or classification["may_compute_decision"] is not True
                    or proof["opening_eligibility_verified"] is not True
                    or any(value not in ("opening_observed", "confirmed_halt") for value in proof["opening_status"].values())):
                raise ValueError("Forward drill opening or cutoff evidence not established")
            opening = session_cutoff(day, opening=True)
            archive = classification["evidence_archive"]
            for symbol, opening_state in proof["opening_status"].items():
                fields = ("suspended",) if opening_state == "confirmed_halt" else ("suspended", "etf_open")
                for field in fields:
                    item = archive.get(f"{symbol}/{field}")
                    if item is None or any(item.get(k) is None for k in ("received_at", "queryable_observed_by")):
                        raise ValueError("Forward drill opening observation is missing")
                    effective, received, queryable = (
                        datetime.fromisoformat(item[k]) for k in ("effective_at", "received_at", "queryable_observed_by")
                    )
                    if (any(stamp.utcoffset() is None for stamp in (effective, received, queryable))
                            or effective != opening or not effective <= received <= queryable <= opening):
                        raise ValueError("Forward drill opening observation was not available at the opening")
    warmup_digest = digest({day: [descriptor["session_refs"][day], descriptor["timing"][day]] for day in warmup})
    for entry in current["attempts"]:
        day = entry["date"]
        authority = entry["authority"]
        if (authority["data_authorization_id"] != grant["data_authorization_id"]
                or authority["source_digest"] != grant["source_digest"] or authority["warmup_digest"] != warmup_digest
                or authority["session_ref"] != descriptor["session_refs"][day] or authority["timing"] != descriptor["timing"][day]):
            raise ValueError("Independent forward drill source or committed timing history changed")
    return {
        **{key: descriptor[key] for key in ("data_authorization_id", "source_digest", "projection_digest", "prior_head",
                                            "status", "reasons")},
        "warmup_digest": warmup_digest, "session_ref": descriptor["session_refs"][sessions[-1]],
        "timing": descriptor["timing"][sessions[-1]],
    }


def advance_forward_drill_account(roots, ledger, approval, *, data_authorization_id, advance_id):
    """Only one independent synthetic forward day, or an immutable terminal missed attempt."""
    text(data_authorization_id, "independent synthetic forward drill Data authorization ID")
    text(advance_id, "synthetic forward drill advance ID")
    identity = ledger.identity
    if identity["mode"] != "forward_drill" or identity["data_kind"] != "synthetic":
        raise ValueError("Real market or historical Shadow cannot enter the synthetic forward drill")
    if ledger.synthetic_phase_activated():
        raise ValueError("Activated synthetic phase account cannot use the old whole-day writer")
    current = ledger.forward_drill_authority()
    existing = next((row for row in current["attempts"] if row["advance_id"] == advance_id), None)
    if existing:
        # Existing results remain historical, including a terminal missed
        # day. A retry reads no packets and can never book another attempt.
        if current["approval"] != approval or current["paused"] or current["revoked"]:
            raise ValueError("Independent synthetic forward drill Data authority unavailable")
        verify_forward_drill_approval(approval)
        check_forward_drill_grant(roots, identity, approval, current["grant"], data_authorization_id)
        if existing["authority"]["data_authorization_id"] != data_authorization_id:
            raise ValueError("Advance ID is already bound to another drill Data grant")
        return
    grant = require_named_forward_drill_data_grant(
        roots, identity["release_id"], identity["candidate_digest"], account_id=identity["account_id"],
        data_authorization_id=data_authorization_id,
    )
    try:
        from prajna_core.data.etf_personal_shadow import read_forward_drill_projection
    except ImportError as error:
        raise ValueError("Independent synthetic forward drill Data reader is not installed") from error
    with read_forward_drill_projection(
        roots, identity["release_id"], identity["candidate_digest"], account_id=identity["account_id"],
        data_authorization_id=data_authorization_id,
    ) as (projection, checkpoint, descriptor):
        authority = check_forward_drill_projection(identity, approval, current, grant, projection, descriptor)
        checkpoint()
        session = None
        bundle = None
        if projection is not None:
            try:
                from prajna_core.data.etf_portfolio import run_shadow_forward_drill_sessions
            except ImportError as error:
                raise ValueError("Dedicated synthetic forward drill economic engine is not installed") from error
            package, bundle = restore_shadow_package(roots, identity["release_id"], identity["candidate_digest"])
            results = run_shadow_forward_drill_sessions(
                projection, package, bundle["parameters"], options=identity["cost_rules"],
                account_roles=identity["account_roles"], checkpoint=checkpoint.check_current,
            )
            day = next_account_day(identity, [item["session"]["snapshot"] for item in current["attempts"]],
                                   results, descriptor["sessions"])
            session = {"date": day["date"], "snapshot": day, "authority": authority, "advance_id": advance_id}
        attempt = {"date": descriptor["sessions"][-1], "advance_id": advance_id,
                   "status": "committed" if session is not None else "missed", "data_kind": "synthetic",
                   "actual_forward": False, "authority": authority, "session": session}
        # Data's independent source lease is already held. No R -> Data
        # inversion: take the short same-R/original-source lease only at
        # publication, then the exclusive account transaction.
        with open_shadow_release_lease(roots, identity["release_id"], identity["candidate_digest"]) as (
            release, checked_bundle, checked_report, release_checkpoint,
        ):
            if (release.validation_receipt_id != identity["validation_receipt_id"]
                    or (bundle is not None and checked_bundle != bundle)
                    or checked_report["scoring_sessions"] != identity["validation_scoring_sessions"]):
                raise ValueError("Exact governed version or source changed before synthetic drill publication")

            def final_check():
                release_checkpoint()
                checkpoint()
                verify_forward_drill_approval(approval)
                data_grant_expiry(grant["expires_at"])

            ledger.commit_forward_drill_attempt(current["head"], attempt, approval=approval, checkpoint=final_check)
