"""Actual A typed custody -> B account staging -> B2 HOLD with invented source views.

Reuse A's fixture: the recorded real provenance is wholly invented, with
source-view and installed-runtime checks simulated. A's source reference
scope/registration, release lease, stored receipt, B account storage and
finalizer, and the account-bound B2 scope are the real implementation.
"""
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from test_named_forward_account_lease import admitted  # noqa: F401
from test_named_personal_tracking_admission import counts, fixture, tracking  # noqa: F401

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_personal_dataset, etf_shadow_real_forward
from prajna_core.governance import named_validation
from prajna_core.shadow import pending_forward_account as account
from prajna_core.shadow import pending_forward_authority as authority


def _selectors(scenario, name="new"):
    _, _, release, _, _, _ = scenario
    return (release.release_id, release.candidate_digest), {
        "receipt_id": release.validation_receipt_id, "account_id": name,
    }


def _open(scenario, name="new", **overrides):
    roots, _, release, _, _, _ = scenario
    args, named = _selectors(scenario, name)
    options = {"approval_id": f"opening-{name}", "approved_by": "Invented fixture operator",
               "expires_at": release.admission_record["personal_tracking_policy"]["expires_at"], "confirm": True}
    return account.open_pending_forward_account(roots, *args, **named, **(options | overrides))


def _counts(roots, name):
    path = roots.data / "shadow_named_forward_accounts" / name / "authority" / "forward" / "shadow.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in (
            "pending_forward_identity", "pending_forward_approval", "pending_forward_revocation", "sessions",
        ))


def test_joint_actual_finalizer_empty_three_books_and_b2_hold(admitted, monkeypatch):  # noqa: F811
    roots, store, release, reference, report, state = admitted
    stage_checks = []
    real_check = authority._check_staged_opening

    def witness(active, staged):
        real_check(active, staged)
        assert state["locked"] and staged.db.in_transaction
        # Same A source capability at the exact B stage boundary.
        etf_personal_dataset.require_active_personal_validation_reference(roots, reference)
        stage_checks.append(state["checks"])

    monkeypatch.setattr(authority, "_check_staged_opening", witness)
    result = _open(admitted)
    assert len(stage_checks) == 2 and stage_checks[-1] == state["checks"] and not state["locked"]
    assert result["status"] == "awaiting_data_authorization" and result["sessions"] == 0
    assert result["validation_report_digest"] == digest(report)
    assert result["validation_receipt_id"] == release.validation_receipt_id
    assert all(result[key] is False for key in ("data_authorized", "schedule_enabled", "actual_forward"))
    assert set(result["accounts"]) == {"candidate", "benchmark", "buy_hold"}
    for book in result["accounts"].values():
        assert book["cash"] == book["nav"] == book["initial_cash"]
        assert not book["positions"] and not book["pending_orders"] and not book["fills"]
    assert _counts(roots, "new") == (1, 1, 0, 0)
    assert _open(admitted) == result
    args, named = _selectors(admitted)
    assert account.report_pending_forward_account(roots, *args, **named) == result
    identity, approval = account.verified_pending_forward_account(roots, *args, **named)
    status = etf_shadow_real_forward.inspect_pending_real_forward_data(roots, *args, **named)
    assert status["status"] == "hold" and not status["data_authorized"]
    assert status["reason"] == "lawful_real_forward_source_not_verified"
    assert status["scope"]["account_identity_digest"] == digest(identity)
    assert status["scope"]["account_approval_digest"] == digest(approval)
    assert status["scope"]["validation_report_digest"] == digest(report)

    def unexpected_source_access(*args, **kwargs):
        pytest.fail("An unregistered Data grant must be rejected before source access")

    monkeypatch.setattr(etf_shadow_real_forward, "open_verified_real_forward_source_lease", unexpected_source_access)
    with pytest.raises(ValueError, match="^Missing or mismatched independent pending Data grant$"):
        etf_shadow_real_forward.read_pending_real_forward_data(
            roots, *args, **named, data_authorization_id="invented-data"
        )
    assert counts(store) == (1, 1, 1, 1) and _counts(roots, "new") == (1, 1, 0, 0)
    assert account.revoke_pending_forward_account(
        roots, *args, **named, revoked_by="Invented fixture operator", confirm=True,
    )["status"] == "revoked"
    for action in (account.report_pending_forward_account, etf_shadow_real_forward.inspect_pending_real_forward_data):
        with pytest.raises(ValueError, match="revoked"):
            action(roots, *args, **named)
    with pytest.raises(ValueError, match="revoked"):
        etf_shadow_real_forward.read_pending_real_forward_data(
            roots, *args, **named, data_authorization_id="invented-data"
        )
    assert _counts(roots, "new") == (1, 1, 1, 0) and counts(store) == (1, 1, 1, 1)


def test_joint_actual_outer_source_last_check_rolls_back_account(admitted):  # noqa: F811
    roots, store, _, reference, _, state = admitted
    state["checks"] = 0
    assert _open(admitted, "control")["sessions"] == 0
    final_source_check = state["checks"]
    assert final_source_check > 0 and _counts(roots, "control") == (1, 1, 0, 0)
    state.update(checks=0, failure=final_source_check)
    with pytest.raises(ValueError, match="Invented final current source failed"):
        _open(admitted, "interrupted")
    # Error came after the actual account stage, not an earlier refusal.
    assert _counts(roots, "interrupted") == (0, 0, 0, 0)
    assert not state["locked"]
    etf_personal_dataset.require_no_personal_dataset_lease()
    with pytest.raises(ValueError, match="reference"):
        etf_personal_dataset.require_active_personal_validation_reference(roots, reference)
    state.update(checks=0, failure=None)
    args, named = _selectors(admitted, "interrupted")
    with pytest.raises(ValueError, match="Missing or mismatched"):
        account.report_pending_forward_account(roots, *args, **named)
    assert _open(admitted, "interrupted")["sessions"] == 0
    assert _counts(roots, "interrupted") == (1, 1, 0, 0) and counts(store) == (1, 1, 1, 1)


def test_joint_unavailable_finalizer_missing_approval_and_expiry_fail_closed(admitted, monkeypatch):  # noqa: F811
    roots, store, _, _, _, _ = admitted
    with pytest.raises(ValueError, match="Explicit independent"):
        _open(admitted, confirm=False)
    with pytest.raises(ValueError, match="Account approval expired"):
        _open(admitted, expires_at=(datetime.now(UTC) - timedelta(seconds=1)).isoformat())
    monkeypatch.delattr(named_validation, "open_named_forward_account_lease")
    with pytest.raises(ValueError, match="custody or package verification is not installed"):
        _open(admitted)
    assert not (roots.data / "shadow_named_forward_accounts").exists() and counts(store) == (1, 1, 1, 1)


def test_joint_real_release_revocation_blocks_pending_read_but_account_can_be_retired(admitted):  # noqa: F811
    roots, store, release, _, _, _ = admitted
    _open(admitted)
    args, named = _selectors(admitted)
    store.revoke_named_release(release.release_id)
    with pytest.raises(ValueError, match="revoked"):
        account.report_pending_forward_account(roots, *args, **named)
    with pytest.raises(ValueError, match="revoked"):
        _open(admitted, "not-approved")
    assert account.revoke_pending_forward_account(
        roots, *args, **named, revoked_by="Invented fixture operator", confirm=True,
    )["status"] == "revoked"
    assert _counts(roots, "new") == (1, 1, 1, 0) and counts(store) == (1, 1, 1, 1)
