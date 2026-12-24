"""Named synthetic replay daily orchestration; reader owns independent Data grant."""

from prajna_core.contracts.schema import digest, sha256_text, text

from .named_daily import next_account_day
from .named_release import open_shadow_release_lease, restore_shadow_package


def check_shadow_projection(identity, approval, committed, head, grant, projection, descriptor):
    if any(descriptor.get(key) != value for key, value in {
        "scope": "named_shadow_replay_authority_v1", "data_kind": "synthetic", "mode": "replay",
        "purpose": "historical_shadow_replay", "data_authorization_id": grant["data_authorization_id"],
        "source_digest": grant["source_digest"],
        "account_approval_id": approval["id"], "prior_head": head,
        **{key: identity[key] for key in ("account_id", "release_id", "candidate_digest", "validation_receipt_id")},
        "projection_digest": digest(projection),
    }.items()):
        raise ValueError("Shadow projection authority differs from current exact account or prefix")
    if any(projection.get(key) != value for key, value in {
        "scope": "native_etf_shadow_replay_projection_v1", "purpose": "historical_shadow_replay",
        "data_kind": "synthetic", "clock": identity["clock"], "status": "completed",
        "formal_validation_eligible": False, "shadow_eligible": False,
    }.items()):
        raise ValueError("Expected separately authorized native synthetic Shadow replay projection")
    source = sha256_text(descriptor["source_digest"], "Shadow source digest")
    sessions, warmup = projection["dev_calendar"], projection["warmup"]
    if (descriptor["sessions"] != sessions or len(sessions) != len(committed) + 1
            or sessions[:-1] != [row["date"] for row in committed] or len(warmup) != identity["warmup_sessions"]
            or warmup + sessions != grant["calendar"][:len(warmup + sessions)]
            or warmup + sessions != sorted(set(warmup + sessions))
            or (warmup + sessions)[0] <= identity["validation_scoring_sessions"][-1]):
        raise ValueError("Shadow reader did not produce exactly the next independent observed prefix")
    if set(descriptor["session_refs"]) != set(warmup + sessions) or set(descriptor["timing"]) != set(warmup + sessions):
        raise ValueError("Shadow reader omitted source or timing evidence for the full prefix")
    for day in warmup + sessions:
        sha256_text(descriptor["session_refs"][day], "Shadow session reference")
        timing = descriptor["timing"][day]
        if timing["data_mode"] != "historical_replay" or timing["actual_forward"] is not False:
            raise ValueError("Historical Shadow replay cannot be declared actual forward")
        sha256_text(timing["receipt_digest"], "Shadow receipt digest")
    warmup_digest = digest({day: [descriptor["session_refs"][day], descriptor["timing"][day]] for day in warmup})
    for row in committed:
        prior = row["authority"]
        day = row["date"]
        if (prior["source_digest"] != source or prior["data_authorization_id"] != grant["data_authorization_id"]
                or prior["warmup_digest"] != warmup_digest
                or prior["session_ref"] != descriptor["session_refs"][day]
                or prior["timing"] != descriptor["timing"][day]):
            raise ValueError("Independent Shadow source, grant or historical session evidence changed")
    return {
        **{key: descriptor[key] for key in ("data_authorization_id", "source_digest", "projection_digest", "prior_head")},
        "warmup_digest": warmup_digest, "session_ref": descriptor["session_refs"][sessions[-1]],
        "timing": descriptor["timing"][sessions[-1]],
    }


def advance_named_account(roots, ledger, approval, *, data_authorization_id, advance_id):
    """Compute only one next synthetic observed date and atomically store its three books."""
    text(data_authorization_id, "independent Shadow data authorization ID")
    text(advance_id, "Shadow advance ID")
    identity = ledger.identity
    from .named_data_authority import require_named_shadow_data_grant
    grant = require_named_shadow_data_grant(
        roots, identity["release_id"], identity["candidate_digest"], identity["mode"],
        account_id=identity["account_id"], data_authorization_id=data_authorization_id,
    )
    committed, head = ledger.days()
    existing = next((row for row in committed if row["advance_id"] == advance_id), None)
    if existing:
        if existing["authority"]["data_authorization_id"] != data_authorization_id:
            raise ValueError("Advance ID is already bound to another data authorization")
        return
    if ledger.is_paused():
        raise ValueError("Named Shadow account is paused")
    try:
        from prajna_core.data.etf_personal_shadow import read_personal_shadow_projection
    except ImportError as error:
        raise ValueError("Independent synthetic Shadow data authorization reader is not installed") from error
    from prajna_core.data.etf_portfolio import run_shadow_replay_sessions

    with read_personal_shadow_projection(
        roots, identity["release_id"], identity["candidate_digest"],
        account_id=identity["account_id"], data_authorization_id=data_authorization_id,
    ) as (projection, checkpoint, descriptor):
        authority = check_shadow_projection(identity, approval, committed, head, grant, projection, descriptor)
        checkpoint()
        package, bundle = restore_shadow_package(roots, identity["release_id"], identity["candidate_digest"])
        results = run_shadow_replay_sessions(
            projection, package, bundle["parameters"], options=identity["cost_rules"], account_roles=identity["account_roles"],
            checkpoint=checkpoint.check_current,
        )
        day = next_account_day(identity, [row["snapshot"] for row in committed], results, descriptor["sessions"])
        row = {"date": day["date"], "snapshot": day, "authority": authority, "advance_id": advance_id}
        # The independent source lease is already held, and earlier R/source
        # metadata checks have exited. Acquire the short same-R governance
        # lease in the existing order: independent Data -> R/original source
        # -> account transaction. No computation in the commit lease.
        with open_shadow_release_lease(roots, identity["release_id"], identity["candidate_digest"]) as (
            release, checked_bundle, checked_report, release_checkpoint,
        ):
            if (release.validation_receipt_id != identity["validation_receipt_id"]
                    or checked_bundle != bundle or checked_report["scoring_sessions"] != identity["validation_scoring_sessions"]):
                raise ValueError("The exact governed release or source changed before Shadow commit")

            def final_check():
                release_checkpoint()
                # Data checkpoint reuses the active same-R governance lease;
                # it hashes all selected independent source packets and checks
                # the current grant, expiry, account head and custody.
                checkpoint()

            ledger.commit_named_session(head, row, approval=approval, checkpoint=final_check)
