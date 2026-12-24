"""Synthetic persistence-contract tests only; no actual governance release or Data packet."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest

from prajna_core.data import etf_personal_shadow
from prajna_core.shadow import forward_drill_state, named_data_authority, named_data_grant_check
from prajna_core.shadow.ledger import ShadowLedger
from prajna_core.workspace import resolve_workspace

R, C, V, S = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)


@pytest.fixture
def account(tmp_path, monkeypatch):
    for name in ("PrajnaData", "PrajnaStrategies"):
        (tmp_path / name).mkdir(mode=0o700)
    roots = resolve_workspace(str(tmp_path))
    identity = {
        "scope": "named_synthetic_forward_drill_account_v1", "mode": "forward_drill", "data_kind": "synthetic",
        "account_id": "drill", "strategy_id": "invented", "release_id": R, "candidate_digest": C,
        "validation_receipt_id": V, "warmup_sessions": 1, "validation_scoring_sessions": ["2030-01-01"],
        "account_roles": {"candidate": {"members": ["510300", "510500"]}},
    }
    approval = {
        "id": "account-only", "approved_by": "fixture", "purpose": "synthetic_forward_drill_account_only",
        "approved_at": datetime.now(UTC).isoformat(), "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    }
    ledger = ShadowLedger.for_forward_drill(roots.data, identity, create=True)
    ledger.record_account_approval(approval)

    def exact_account(_, release, candidate, account_id):
        if (release, candidate, account_id) != (R, C, "drill"):
            raise ValueError("Unknown synthetic fixture account identity")
        return identity

    monkeypatch.setattr(forward_drill_state, "forward_drill_identity", exact_account)
    monkeypatch.setattr(named_data_grant_check, "owner_workspace_reference", lambda _: "invented-fixture-owner")
    ref = {
        **named_data_grant_check.forward_drill_grant_binding(roots, identity, approval),
        "scope": "named_shadow_forward_drill_source_reference_v1", "source_digest": S,
        "symbols": identity["account_roles"]["candidate"]["members"],
        "source_metadata_digest": "e" * 64, "calendar": ["2030-01-02", "2030-01-03", "2030-01-04"],
    }
    monkeypatch.setattr(etf_personal_shadow, "inspect_shadow_forward_drill_source", lambda *args, **kwargs: ref,
                        raising=False)

    @contextmanager
    def fixture_lease(*_):
        yield None, None, None, lambda: None
    monkeypatch.setattr(named_data_authority, "open_shadow_release_lease", fixture_lease)
    return roots, ledger, approval, ref


def options():
    return {"account_id": "drill", "data_authorization_id": "independent-data", "source_digest": S,
            "approved_by": "fixture", "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat()}


def test_forward_grant_requires_its_own_explicit_operator_approval_and_never_replay(account):
    roots, ledger, approval, _ = account
    opts = options()
    authorize = named_data_authority.authorize_named_forward_drill_data
    require = named_data_grant_check.require_named_forward_drill_data_grant
    with pytest.raises(ValueError, match="Explicit independent"):
        authorize(roots, R, C, **opts, confirm=False)
    with pytest.raises(ValueError, match="not recorded"):
        require(roots, R, C, account_id="drill", data_authorization_id=opts["data_authorization_id"])
    assert ledger.named_data_grant_status(approval=approval) is None
    grant = authorize(roots, R, C, **opts, confirm=True)
    assert grant["purpose"] == named_data_grant_check.FORWARD_DRILL_DATA_PURPOSE
    assert grant["mode"] == "forward_drill" and grant["data_kind"] == "synthetic"
    assert grant["account_approval_id"] == "account-only" and grant["source_digest"] == S
    assert grant == authorize(roots, R, C, **opts, confirm=True)
    assert require(roots, R, C, account_id="drill", data_authorization_id=opts["data_authorization_id"]) == grant
    with pytest.raises(ValueError, match="mismatched"):
        require(roots, R, C, account_id="drill", data_authorization_id="old-replay-grant")
    with pytest.raises(ValueError, match="forward drill Data grant"):
        ledger.record_named_data_grant(grant, approval=approval)
    assert not ledger.days()[0] and not (roots.data / "shadow_named_accounts").exists()


@pytest.mark.parametrize("fault", ["scope", "source_digest", "account_approval_id", "calendar", "mode", "symbols"])
def test_wrong_forward_source_contract_does_not_publish_a_data_grant(account, fault):
    roots, ledger, approval, ref = account
    ref[fault] = {
        "scope": "named_shadow_replay_source_reference_v1", "source_digest": "f" * 64,
        "account_approval_id": "wrong", "calendar": ["2030-01-01", "2030-01-02"],
        "mode": "replay", "symbols": ["510500"],
    }[fault]
    with pytest.raises(ValueError, match="forward drill source|independent observed Shadow calendar"):
        named_data_authority.authorize_named_forward_drill_data(roots, R, C, **options(), confirm=True)
    assert ledger.named_data_grant_status(approval=approval) is None and not ledger.days()[0]


def test_forward_grant_revoke_while_paused_never_reactivates(account):
    roots, ledger, approval, _ = account
    opts = options()
    grant = named_data_authority.authorize_named_forward_drill_data(roots, R, C, **opts, confirm=True)
    ledger.set_paused(True)
    revoke = named_data_authority.revoke_named_forward_drill_data
    with pytest.raises(ValueError, match="stored forward drill account version"):
        revoke(roots, R, "f" * 64, account_id="drill", data_authorization_id=opts["data_authorization_id"],
               revoked_by="fixture", confirm=True)
    result = revoke(roots, R, C, account_id="drill", data_authorization_id=opts["data_authorization_id"],
                    revoked_by="fixture", confirm=True)
    assert result["status"] == "revoked" and result["actual_forward"] is False and ledger.is_paused()
    assert ledger.named_data_grant_status(approval=approval)["grant"] == grant
    ledger.set_paused(False)
    with pytest.raises(ValueError, match="revoked"):
        named_data_grant_check.require_named_forward_drill_data_grant(
            roots, R, C, account_id="drill", data_authorization_id=opts["data_authorization_id"])
    assert not ledger.days()[0]


def test_forward_grant_final_checkpoint_failure_never_publishes(account, monkeypatch):
    roots, ledger, approval, _ = account

    @contextmanager
    def denied(*_):
        def checkpoint():
            raise ValueError("fixture release revoked during approval")
        yield None, None, None, checkpoint

    monkeypatch.setattr(named_data_authority, "open_shadow_release_lease", denied)
    with pytest.raises(ValueError, match="release revoked"):
        named_data_authority.authorize_named_forward_drill_data(roots, R, C, **options(), confirm=True)
    assert ledger.named_data_grant_status(approval=approval) is None and not ledger.days()[0]
