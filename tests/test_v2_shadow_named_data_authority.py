"""Independent authority persistence and refusal contracts; no real or signed release fixture."""
from datetime import UTC, datetime, timedelta

import pytest

from prajna_core.shadow.ledger import ShadowLedger
from prajna_core.shadow.named_data_authority import (
    authorize_named_shadow_data,
    require_named_shadow_data_grant,
)
from prajna_core.workspace import resolve_workspace


def test_explicit_data_approval_distinct_from_release_and_account(tmp_path):
    (tmp_path / "PrajnaData").mkdir()
    (tmp_path / "PrajnaStrategies").mkdir()
    roots = resolve_workspace(str(tmp_path))
    options = {"account_id": "example", "data_authorization_id": "fixture-data", "source_digest": "a" * 64,
               "approved_by": "invented operator", "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat()}
    with pytest.raises(ValueError, match="Explicit independent"):
        authorize_named_shadow_data(roots, "b" * 64, "c" * 64, "replay", **options, confirm=False)
    from prajna_core.governance.observed_store import ObservedStore
    ObservedStore(roots.data)
    with pytest.raises(ValueError, match="Unknown approved release"):
        authorize_named_shadow_data(roots, "b" * 64, "c" * 64, "replay", **options, confirm=True)
    with pytest.raises(ValueError, match="Unknown approved release"):
        require_named_shadow_data_grant(roots, "b" * 64, "c" * 64, "replay", account_id="example",
                                        data_authorization_id="fixture-data")
    assert not (roots.data / "shadow_named_accounts").exists()


def test_internal_revocation_rollback_and_immutable_data_grant(tmp_path):
    # Only a test of the ledger seam; no authority, release or economic run.
    ledger = ShadowLedger.for_named_account(tmp_path, {"strategy_id": "nothing", "account_id": "test", "mode": "replay",
                                                      "data_kind": "synthetic"}, create=True)
    approval = {"id": "invented"}
    ledger.record_account_approval(approval)
    grant = {"data_authorization_id": "test", "source_digest": "a" * 64, "approved_at": "invented"}
    ledger.record_named_data_grant(grant, approval=approval)
    assert ledger.record_named_data_grant({**grant, "approved_at": "later"}, approval=approval) == grant
    with pytest.raises(ValueError, match="immutable data grant"):
        ledger.record_named_data_grant({**grant, "source_digest": "b" * 64}, approval=approval)
    days, head = ledger.days()
    row = {"date": "2030-01-01", "snapshot": {"date": "2030-01-01"},
           "authority": {"prior_head": head, **grant}}
    def deny():
        raise ValueError("checkpoint denied")
    with pytest.raises(ValueError, match="checkpoint denied"):
        ledger.commit_named_session(head, row, approval=approval, checkpoint=deny)
    assert ledger.days() == (days, head)
    ledger.revoke_named_data_grant("test", {"revoked_at": "invented"}, approval=approval)
    with pytest.raises(ValueError, match="revoked"):
        ledger.named_data_grant(approval=approval)
    with pytest.raises(ValueError, match="revoked"):
        ledger.commit_named_session(head, row, approval=approval, checkpoint=lambda: pytest.fail("revoked"))
    assert ledger.days() == (days, head)


@pytest.mark.parametrize("fault", ["wrong_source", "wrong_head", "wrong_prefix", "before_validation", "actual_forward"])
def test_consumer_rejects_incompatible_reader_metadata(tmp_path, fault):
    from prajna_core.contracts.schema import digest
    from prajna_core.shadow.named_step import check_shadow_projection

    identity = {"account_id": "a", "release_id": "b" * 64, "candidate_digest": "c" * 64,
                "validation_receipt_id": "d" * 64, "warmup_sessions": 1,
                "validation_scoring_sessions": ["2030-01-01"], "clock": {"signal_cutoff": "15:31"}}
    approval = {"id": "separate"}
    calendar = ["2030-01-02", "2030-01-03"]
    grant = {"data_authorization_id": "independent", "source_digest": "e" * 64, "calendar": calendar}
    projection = {"scope": "native_etf_shadow_replay_projection_v1", "purpose": "historical_shadow_replay",
                  "data_kind": "synthetic", "clock": identity["clock"], "status": "completed",
                  "formal_validation_eligible": False, "shadow_eligible": False, "warmup": calendar[:1],
                  "dev_calendar": calendar[1:]}
    descriptor = {"scope": "named_shadow_replay_authority_v1", "data_kind": "synthetic", "mode": "replay",
                  "purpose": "historical_shadow_replay", "data_authorization_id": "independent",
                  "source_digest": grant["source_digest"], "account_approval_id": approval["id"],
                  "prior_head": "f" * 64, "projection_digest": digest(projection),
                  **{k: identity[k] for k in ("account_id", "release_id", "candidate_digest", "validation_receipt_id")},
                  "sessions": calendar[1:], "session_refs": dict.fromkeys(calendar, "a" * 64),
                  "timing": {d: {"data_mode": "historical_replay", "actual_forward": False,
                                 "receipt_digest": "b" * 64} for d in calendar}}
    if fault == "wrong_source":
        descriptor["source_digest"] = "a" * 64
    elif fault == "wrong_head":
        descriptor["prior_head"] = "a" * 64
    elif fault == "wrong_prefix":
        descriptor["sessions"] = calendar[:1]
    elif fault == "before_validation":
        identity["validation_scoring_sessions"] = ["2030-01-03"]
    else:
        descriptor["timing"][calendar[1]]["actual_forward"] = True
    with pytest.raises(ValueError):
        check_shadow_projection(identity, approval, [], "f" * 64, grant, projection, descriptor)


@pytest.mark.parametrize("writer", ["revoke", "pause"])
def test_named_account_commit_serializes_account_authority_writer(tmp_path, writer):
    """Actual SQLite locking and rollback seam; invented storage values, not an admitted account."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    identity = {"strategy_id": "none", "account_id": "lock-test", "mode": "replay", "data_kind": "synthetic"}
    ledger = ShadowLedger.for_named_account(tmp_path, identity, create=True)
    approval = {"id": "fixture"}
    ledger.record_account_approval(approval)
    grant = {"data_authorization_id": "grant", "source_digest": "a" * 64}
    ledger.record_named_data_grant(grant, approval=approval)
    _, head = ledger.days()
    row = {"date": "2030-01-01", "snapshot": {"date": "2030-01-01"},
           "authority": {"prior_head": head, **grant}}
    committed_check, writer_entered, release = Event(), Event(), Event()

    def checkpoint():
        other = ShadowLedger.for_named_account(tmp_path, identity, create=False)
        assert other.days() == ([], head)  # staged insert is invisible
        assert other.named_data_grant(approval=approval) == grant
        committed_check.set()
        assert release.wait(3)

    def mutate():
        writer_entered.set()
        second = ShadowLedger.for_named_account(tmp_path, identity, create=False)
        if writer == "revoke":
            second.revoke_named_data_grant("grant", {"revoked_at": "synthetic"}, approval=approval)
        else:
            second.set_paused(True)

    with ThreadPoolExecutor(2) as pool:
        advancing = pool.submit(ledger.commit_named_session, head, row, approval=approval, checkpoint=checkpoint)
        try:
            assert committed_check.wait(3)
            changing = pool.submit(mutate)
            assert writer_entered.wait(3)
            from concurrent.futures import TimeoutError
            with pytest.raises(TimeoutError):
                changing.result(timeout=0.1)
        finally:
            release.set()
        advanced = advancing.result(timeout=3)
        changing.result(timeout=3)
    assert ledger.days() == ([row], advanced)
    next_row = {"date": "2030-01-02", "snapshot": {"date": "2030-01-02"},
                "authority": {"prior_head": advanced, **grant}}
    with pytest.raises(ValueError, match="revoked" if writer == "revoke" else "paused"):
        ledger.commit_named_session(advanced, next_row, approval=approval, checkpoint=lambda: pytest.fail("blocked"))
    assert ledger.days() == ([row], advanced)


def test_named_account_duplicate_stale_or_failed_checkpoint_cannot_rebook(tmp_path):
    ledger = ShadowLedger.for_named_account(tmp_path, {"strategy_id": "none", "account_id": "stale", "mode": "replay",
                                                      "data_kind": "synthetic"}, create=True)
    approval, grant = {"id": "fixture"}, {"data_authorization_id": "grant", "source_digest": "a" * 64}
    ledger.record_account_approval(approval)
    ledger.record_named_data_grant(grant, approval=approval)
    _, head = ledger.days()
    row = {"date": "2030-01-01", "snapshot": {"date": "2030-01-01"},
           "authority": {"prior_head": head, **grant}}
    new_head = ledger.commit_named_session(head, row, approval=approval, checkpoint=lambda: None)
    with pytest.raises(ValueError, match="Another Shadow update"):
        ledger.commit_named_session(head, row, approval=approval, checkpoint=lambda: pytest.fail("stale"))
    later = {"date": "2030-01-02", "snapshot": {"date": "2030-01-02"},
             "authority": {"prior_head": new_head, **grant}}
    def fail():
        raise ValueError("failed current checkpoint")
    with pytest.raises(ValueError, match="failed current checkpoint"):
        ledger.commit_named_session(new_head, later, approval=approval, checkpoint=fail)
    assert ShadowLedger.for_named_account(tmp_path, ledger.identity, create=False).days() == ([row], new_head)


def test_replace_cannot_override_any_immutable_named_ledger_record(tmp_path):
    import sqlite3

    from prajna_core.contracts.schema import canonical_json, digest

    ledger = ShadowLedger.for_named_account(tmp_path, {"strategy_id": "example", "account_id": "replace",
                                                      "mode": "replay", "data_kind": "synthetic"}, create=True)
    approval = {"id": "fixture"}
    ledger.record_account_approval(approval)
    grant = {"data_authorization_id": "fixture-data", "source_digest": "a" * 64}
    ledger.record_named_data_grant(grant, approval=approval)
    _, head = ledger.days()
    day = {"date": "2030-01-01", "snapshot": {"date": "2030-01-01"},
           "authority": {"prior_head": head, **grant}}
    last = ledger.commit_named_session(head, day, approval=approval, checkpoint=lambda: None)
    ledger.revoke_named_data_grant("fixture-data", {"revoked_at": "original"}, approval=approval)
    forged = {"id": "replacement"}
    changed_grant = {**grant, "source_digest": "b" * 64}
    changed_day = {**day, "snapshot": {"date": day["date"], "replacement": True}}
    with ledger.open() as db:
        for statement, args in [
            ("INSERT OR REPLACE INTO account_approval VALUES (1,?,?)",
             (digest([ledger.identity, forged]), canonical_json(forged))),
            ("INSERT OR REPLACE INTO named_account_identity VALUES (1,?,?)",
             (digest({"replacement": True}), canonical_json({"replacement": True}))),
            ("INSERT OR REPLACE INTO named_shadow_grant VALUES (1,?,?)",
             (digest([ledger.identity, approval, changed_grant]), canonical_json(changed_grant))),
            ("INSERT OR REPLACE INTO named_shadow_grant_revoked VALUES (1,?)",
             (canonical_json({"revoked_at": "changed"}),)),
            ("INSERT OR REPLACE INTO sessions VALUES (?,?,?)",
             (day["date"], digest([head, changed_day]), canonical_json(changed_day))),
        ]:
            with pytest.raises(sqlite3.IntegrityError, match="Immutable Shadow"):
                db.execute(statement, args)
    assert ledger.account_approval() == approval
    assert ledger.named_data_grant_status(approval=approval)["grant"] == grant
    assert ledger.days() == ([day], last)


def test_historical_revoke_while_paused_and_expired_does_not_grant_permission(tmp_path):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.shadow.named_data_authority import revoke_named_shadow_data
    from prajna_core.shadow.named_data_grant_check import data_grant_binding

    for name in ("PrajnaData", "PrajnaStrategies", "PrajnaTrade", ".venv"):
        (tmp_path / name).mkdir(mode=0o700)
    record_workspace(tmp_path)
    roots = resolve_workspace(str(tmp_path))
    # An invented persistence record, with no governance store, exercises the
    # narrowing-only operation, not a signed opening or replay.
    identity = {"strategy_id": "example", "account_id": "historical", "mode": "replay", "data_kind": "synthetic",
                "release_id": "a" * 64, "candidate_digest": "b" * 64, "validation_receipt_id": "c" * 64,
                "warmup_sessions": 0}
    ledger = ShadowLedger.for_named_account(roots.data, identity, create=True)
    approval = {"id": "expired-account", "expires_at": "2000-01-01T00:00:00+00:00"}
    ledger.record_account_approval(approval)
    grant = {**data_grant_binding(roots, identity, approval), "data_authorization_id": "expired-data",
             "source_digest": "d" * 64, "expires_at": "2000-01-01T00:00:00+00:00"}
    ledger.record_named_data_grant(grant, approval=approval)
    ledger.set_paused(True)
    before = ledger.days()
    result = revoke_named_shadow_data(roots, identity["release_id"], identity["candidate_digest"], "replay",
                                      account_id=identity["account_id"], data_authorization_id="expired-data",
                                      revoked_by="fixture operator", confirm=True)
    assert result["status"] == "revoked" and ledger.is_paused()
    ledger.set_paused(False)  # storage only; actual operator resume still requires a valid R
    with pytest.raises(ValueError, match="revoked"):
        ledger.named_data_grant(approval=approval)
    assert before == ledger.days()
