"""Independent trusted-operator data authorization for a named synthetic replay account."""

from datetime import UTC, datetime

from prajna_core.contracts.schema import sha256_text, text

from .ledger import ShadowLedger
from .named_account_state import verified_named_account
from .named_data_grant_check import (
    data_grant_binding,
    data_grant_expiry,
    verify_grant_calendar,
)
from .named_data_grant_check import (
    require_named_shadow_data_grant as require_named_shadow_data_grant,
)
from .named_release import open_shadow_release_lease


def authorize_named_shadow_data(roots, release_id, candidate_id, mode, *, account_id, data_authorization_id,
                                source_digest, approved_by, expires_at, confirm):
    """Operator explicitly approves the exact published independent synthetic source, never its values."""
    if confirm is not True:
        raise ValueError("Explicit independent Shadow data approval required: --confirm")
    text(data_authorization_id, "Shadow data authorization ID")
    text(approved_by, "Shadow data approved by")
    sha256_text(source_digest, "Shadow source digest")
    expires = data_grant_expiry(expires_at)
    identity, approval = verified_named_account(roots, release_id, candidate_id, mode, account_id=account_id)
    if expires > datetime.fromisoformat(approval["expires_at"]):
        raise ValueError("Shadow data grant cannot outlive the account approval")
    try:
        from prajna_core.data.etf_personal_shadow import inspect_shadow_replay_source
    except ImportError as error:
        raise ValueError("Independent synthetic Shadow source inspector is not installed") from error
    source = inspect_shadow_replay_source(roots, release_id, candidate_id, account_id=account_id,
                                          source_digest=source_digest)
    binding = data_grant_binding(roots, identity, approval)
    if any(source.get(key) != value for key, value in {
        **binding, "scope": "named_shadow_replay_source_reference_v1", "source_digest": source_digest,
        "symbols": identity["account_roles"]["candidate"]["members"],
    }.items()):
        raise ValueError("Independent synthetic source does not match the exact governed account")
    verify_grant_calendar(identity, source["calendar"])
    sha256_text(source["source_metadata_digest"], "Shadow source metadata digest")
    # Source inspector holds no lock across this separate account transaction.
    # Reader must recheck the immutable published source under its own lock.
    # Data inspector exited its independent directory lock. A historical grant
    # record is dormant until Data independently verifies the exact live
    # source, under its own lock, before any read. No R -> Data lock inversion.
    grant = {
        **binding, "scope": "named_shadow_replay_data_grant_v1", "data_authorization_id": data_authorization_id,
        "source_digest": source_digest, "source_metadata_digest": source["source_metadata_digest"],
        "calendar": source["calendar"], "approved_by": approved_by, "approved_at": datetime.now(UTC).isoformat(),
        "expires_at": expires.isoformat(),
    }
    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, checkpoint):
        current = verified_named_account(roots, release_id, candidate_id, mode, account_id=account_id)
        if current != (identity, approval) or expires <= datetime.now(UTC):
            raise ValueError("Account approval changed or expired during source inspection")
        ledger = ShadowLedger.for_named_account(roots.data, identity)
        return ledger.record_named_data_grant(grant, approval=approval, checkpoint=checkpoint)


def revoke_named_shadow_data(roots, release_id, candidate_id, mode, *, account_id, data_authorization_id,
                             revoked_by, confirm):
    if confirm is not True:
        raise ValueError("Explicit synthetic Shadow grant revocation required: --confirm")
    text(revoked_by, "Shadow data revocation operator")
    if mode != "replay":
        raise ValueError("Only synthetic historical Shadow grant revocation is supported")
    ledger = ShadowLedger.for_named_retirement(roots.data, account_id)
    identity, approval = ledger.identity, ledger.account_approval()
    if identity["release_id"] != release_id or identity["candidate_digest"] != candidate_id:
        raise ValueError("Revocation does not match stored exact account version")
    evidence = ledger.named_data_grant_status(approval=approval)
    if not evidence or any(evidence["grant"].get(k) != v for k, v in {
        **data_grant_binding(roots, identity, approval), "data_authorization_id": data_authorization_id,
    }.items()):
        raise ValueError("Revocation does not match stored independent data grant")
    # Retire the stored synthetic grant even while paused, expired or after
    # release/source withdrawal. No governance reactivation or new reads.
    ledger.revoke_named_data_grant(data_authorization_id, {
        "data_authorization_id": data_authorization_id, "revoked_by": revoked_by,
        "revoked_at": datetime.now(UTC).isoformat(),
    }, approval=approval)
    return {"status": "revoked", "data_authorization_id": data_authorization_id, "data_kind": "synthetic"}


def authorize_named_forward_drill_data(roots, release_id, candidate_id, *, account_id, data_authorization_id,
                                       source_digest, approved_by, expires_at, confirm):
    """Separate operator grant for a fixed independent synthetic drill source, no actual data read."""
    from .forward_drill_state import verified_forward_drill_state, verify_forward_drill_approval
    from .named_data_grant_check import FORWARD_DRILL_GRANT_SCOPE, forward_drill_grant_binding

    if confirm is not True:
        raise ValueError("Explicit independent synthetic forward drill Data approval required: --confirm")
    text(data_authorization_id, "forward drill Data authorization ID")
    text(approved_by, "forward drill Data approved by")
    sha256_text(source_digest, "forward drill source digest")
    expires = data_grant_expiry(expires_at)
    state = verified_forward_drill_state(roots, release_id, candidate_id, account_id=account_id)
    identity, approval, _, head = state
    if expires > datetime.fromisoformat(approval["expires_at"]):
        raise ValueError("Forward drill Data grant cannot outlive the account approval")
    try:
        from prajna_core.data.etf_personal_shadow import inspect_shadow_forward_drill_source
    except ImportError as error:
        raise ValueError("Independent synthetic forward drill source inspector is not installed") from error
    source = inspect_shadow_forward_drill_source(roots, release_id, candidate_id, account_id=account_id,
                                                 source_digest=source_digest)
    binding = forward_drill_grant_binding(roots, identity, approval)
    expected = {
        **binding, "scope": "named_shadow_forward_drill_source_reference_v1", "source_digest": source_digest,
        "symbols": identity["account_roles"]["candidate"]["members"],
    }
    if (set(source) != set(expected) | {"calendar", "source_metadata_digest"}
            or any(source.get(k) != v for k, v in expected.items())):
        raise ValueError("Independent synthetic forward drill source differs from the exact governed account")
    verify_grant_calendar(identity, source["calendar"])
    sha256_text(source["source_metadata_digest"], "forward drill source metadata digest")
    grant = {
        **binding, "scope": FORWARD_DRILL_GRANT_SCOPE, "data_authorization_id": data_authorization_id,
        "source_digest": source_digest, "source_metadata_digest": source["source_metadata_digest"],
        "calendar": source["calendar"], "approved_by": approved_by, "approved_at": datetime.now(UTC).isoformat(),
        "expires_at": expires.isoformat(),
    }
    # The read-only inspector has exited the independent Data lock; publication
    # of this dormant grant does not assert a current read. The Data reader
    # must independently re-bind the source under its live lease before reading.
    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, release_checkpoint):
        if verified_forward_drill_state(roots, release_id, candidate_id, account_id=account_id) != state:
            raise ValueError("Forward drill account changed during source approval")

        def final_check():
            # The ledger's EXCLUSIVE transaction checked the same account
            # approval, pause state, revocation and prefix. Do not open a
            # second connection against that exclusive writer.
            release_checkpoint()
            verify_forward_drill_approval(approval)
            data_grant_expiry(grant["expires_at"])

        ledger = ShadowLedger.for_forward_drill(roots.data, identity)
        return ledger.record_forward_drill_data_grant(grant, approval=approval, expected_head=head,
                                                      checkpoint=final_check)


def revoke_named_forward_drill_data(roots, release_id, candidate_id, *, account_id, data_authorization_id,
                                    revoked_by, confirm):
    """Retire a stored exact synthetic drill data grant without reactivating rights."""
    from .named_data_grant_check import forward_drill_grant_binding

    if confirm is not True:
        raise ValueError("Explicit independent synthetic forward drill Data revocation required: --confirm")
    text(revoked_by, "forward drill Data revocation operator")
    ledger = ShadowLedger.for_forward_drill_retirement(roots.data, account_id)
    identity, approval = ledger.identity, ledger.account_approval()
    if identity["release_id"] != release_id or identity["candidate_digest"] != candidate_id:
        raise ValueError("Revocation does not match stored forward drill account version")
    evidence = ledger.named_data_grant_status(approval=approval)
    if not evidence or any(evidence["grant"].get(k) != v for k, v in {
        **forward_drill_grant_binding(roots, identity, approval), "data_authorization_id": data_authorization_id,
    }.items()):
        raise ValueError("Revocation does not match stored independent forward drill Data grant")
    ledger.revoke_named_data_grant(data_authorization_id, {
        "data_authorization_id": data_authorization_id, "revoked_by": revoked_by,
        "revoked_at": datetime.now(UTC).isoformat(),
    }, approval=approval)
    return {"status": "revoked", "data_authorization_id": data_authorization_id,
            "data_kind": "synthetic", "actual_forward": False}
