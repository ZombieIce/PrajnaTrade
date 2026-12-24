"""Opening a synthetic account is separate from release admission and data authority."""
from datetime import UTC, datetime, timedelta

import pytest

from prajna_core.workspace import resolve_workspace

R, C = "a" * 64, "b" * 64


def workspace(tmp_path):
    (tmp_path / "PrajnaData").mkdir()
    (tmp_path / "PrajnaStrategies").mkdir()
    return resolve_workspace(str(tmp_path))


def expires():
    return (datetime.now(UTC) + timedelta(days=1)).isoformat()


def test_no_confirmation_no_authority_no_open(tmp_path):
    from prajna_core.shadow.named_account import open_account, read_account

    roots = workspace(tmp_path)
    from prajna_core.governance.observed_store import ObservedStore
    ObservedStore(roots.data)
    with pytest.raises(ValueError, match="Explicit synthetic account approval"):
        open_account(roots, R, C, "replay", account_id="example", approval_id="approval", approved_by="fixture",
                     expires_at=expires(), confirm=False)
    with pytest.raises(ValueError, match="Unknown approved release"):
        open_account(roots, R, C, "replay", account_id="example", approval_id="approval", approved_by="fixture",
                     expires_at=expires(), confirm=True)
    assert not (roots.data / "shadow_named_accounts").exists()
    with pytest.raises(ValueError):
        read_account(roots, R, C, "replay", account_id="example")
    assert not (roots.data / "shadow_named_accounts").exists()


def test_unapproved_account_namespace_does_not_exist(tmp_path):
    from prajna_core.shadow.ledger import ShadowLedger

    identity = {"strategy_id": "a", "account_id": "fixture", "mode": "replay", "data_kind": "synthetic",
                "release_id": R, "candidate_digest": C}
    with pytest.raises(ValueError, match="Unknown named account"):
        ShadowLedger.for_named_account(tmp_path, identity, create=False)
    assert not (tmp_path / "shadow_named_accounts").exists()


def test_internal_approval_record_is_immutable_and_controls_are_separate(tmp_path):
    from prajna_core.shadow.ledger import ShadowLedger

    # Persistence contract only. This is not a governance release and must
    # never pass a user-facing opener.
    identity = {"strategy_id": "invented", "account_id": "fixture", "mode": "replay", "data_kind": "synthetic",
                "release_id": R, "candidate_digest": C}
    journal = ShadowLedger.for_named_account(tmp_path, identity, create=True)
    approval = {"id": "invented-approval", "expires_at": expires()}
    assert journal.record_account_approval(approval) == approval
    reopened = ShadowLedger.for_named_account(tmp_path, identity, create=False)
    assert reopened.account_approval() == approval
    assert reopened.record_account_approval(approval) == approval
    with pytest.raises(ValueError, match="already bound"):
        reopened.record_account_approval({**approval, "id": "different"})
    with pytest.raises(ValueError, match="identity"):
        ShadowLedger.for_named_account(tmp_path, {**identity, "candidate_digest": "c" * 64},
                                       create=False).account_approval()
    reopened.set_paused(True)
    assert ShadowLedger.for_named_account(tmp_path, identity, create=False).is_paused()
    assert not reopened.days()[0]


def test_expired_or_forward_approval_cannot_create_account(tmp_path):
    from prajna_core.shadow.named_account import open_account

    roots = workspace(tmp_path)
    request = {"account_id": "fixture", "approval_id": "approval", "approved_by": "fixture", "confirm": True}
    expired = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError, match="expired"):
        open_account(roots, R, C, "replay", **request, expires_at=expired)
    with pytest.raises(ValueError, match="synthetic named replay"):
        open_account(roots, R, C, "forward", **request, expires_at=expires())
    assert not (roots.data / "shadow_named_accounts").exists()


def test_internal_account_ledger_does_not_accept_arbitrary_day(tmp_path):
    from prajna_core.shadow.ledger import ShadowLedger

    identity = {"strategy_id": "invented", "account_id": "isolated", "mode": "replay", "data_kind": "synthetic",
                "release_id": R, "candidate_digest": C}
    ledger = ShadowLedger.for_named_account(tmp_path, identity, create=True)
    ledger.record_account_approval({"id": "fixture"})
    before = ledger.days()
    with pytest.raises(ValueError, match="independent Shadow data authorization"):
        ledger.append(before[1], {"date": "2030-01-01", "arbitrary": "incomplete"})
    assert ledger.days() == before


def test_data_consumer_verifier_cannot_create_account_or_release(tmp_path):
    from prajna_core.governance.observed_store import ObservedStore
    from prajna_core.shadow.named_account import (
        verified_named_account,
        verified_named_account_state,
    )

    roots = workspace(tmp_path)
    ObservedStore(roots.data)
    with pytest.raises(ValueError, match="Unknown approved release"):
        verified_named_account(roots, R, C, "replay", account_id="example")
    with pytest.raises(ValueError, match="Unknown approved release"):
        verified_named_account_state(roots, R, C, "replay", account_id="example")
    assert not (roots.data / "shadow_named_accounts").exists()


def assert_installed_named_cash_account(console, release, candidate_digest):
    """Reusable integration assertions called after a fresh #417 synthetic release.

    The caller must supply its actual native installed operator fixture and
    genuinely approved release metadata; a forged dict cannot authorize it.
    """
    assert release["data_kind"] == "synthetic"
    release_id = release["release_id"]
    inspect = ("--release", release_id, "--candidate", candidate_digest, "--mode", "replay")
    approved = (*inspect, "--account-id", "cash-account-approval-test")
    request = (*approved, "--approval-id", "separate-cash-account-test", "--approved-by",
               "Synthetic fixture operator", "--expires-at", expires())
    denied = console("prajna-shadow", "account-report", *approved, expect=2, allowed=set())
    assert denied["status"] == "error"
    assert console("prajna-shadow", "open-account", *request, expect=2, allowed=set())["status"] == "error"
    opened = console("prajna-shadow", "open-account", *request, "--confirm", allowed=set())
    assert opened["status"] == "awaiting_data_authorization" and opened["data_kind"] == "synthetic"
    assert opened["release_id"] == release_id and opened["candidate_digest"] == candidate_digest
    assert opened["validation_receipt_id"] == release["validation_receipt_id"]
    assert opened["data_authorization"] is None and opened["actual_forward"] is False and opened["sessions"] == 0
    assert set(opened["accounts"]) == {"candidate", "benchmark", "buy_hold"}
    for book in opened["accounts"].values():
        assert book["cash"] == opened["cost_rules"]["initial_cash"] == book["nav"]
        assert not book["positions"] and not book["pending_orders"] and not book["fills"]
    assert console("prajna-shadow", "open-account", *request, "--confirm", allowed=set()) == opened
    assert console("prajna-shadow", "account-report", *approved, allowed=set()) == opened
    stopped = console("prajna-shadow", "pause-account", *approved, allowed=set())
    assert stopped["status"] == "paused"
    assert console("prajna-shadow", "account-report", *approved, allowed=set()) == stopped
    assert console("prajna-shadow", "resume-account", *approved, allowed=set()) == opened
    assert console("prajna-shadow", "step-account", *approved, expect=2, allowed=set())["status"] == "error"
    assert console("prajna-shadow", "account-report", *approved, allowed=set()) == opened
    return approved


def test_named_package_restore_never_accepts_unknown_release(tmp_path):
    from prajna_core.governance.named_validation import restore_named_package
    from prajna_core.governance.observed_store import ObservedStore

    roots = workspace(tmp_path)
    ObservedStore(roots.data)
    with pytest.raises(ValueError, match="Unknown approved release"):
        restore_named_package(roots, R, C)
    assert not (roots.data / "shadow_named_accounts").exists()
