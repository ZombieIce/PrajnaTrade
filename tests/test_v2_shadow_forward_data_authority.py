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


def attempt(ledger, *, status="committed", advance_id="day-one"):
    _, head = ledger.days()
    authority = {"prior_head": head, "data_authorization_id": "independent-data", "source_digest": S}
    day = "2030-01-03"
    session = ({"date": day, "snapshot": {"date": day}, "authority": authority, "advance_id": advance_id}
               if status == "committed" else None)
    return {"date": day, "advance_id": advance_id, "status": status, "data_kind": "synthetic",
            "actual_forward": False, "authority": authority, "session": session}


def test_forward_economic_transaction_reuses_only_actual_locked_prior_authority(account):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    roots, ledger, approval, _ = account
    grant = named_data_authority.authorize_named_forward_drill_data(roots, R, C, **options(), confirm=True)
    original = forward_drill_state.verified_forward_drill_state(roots, R, C, account_id="drill")
    row = attempt(ledger)
    _, head = ledger.days()
    checked = []

    def checkpoint():
        # Separate readonly API calls are backed by this exact EXCLUSIVE
        # transaction, not a new SQLite connection that deadlocks itself.
        assert forward_drill_state.verified_forward_drill_state(roots, R, C, account_id="drill") == original
        assert named_data_grant_check.require_named_forward_drill_data_grant(
            roots, R, C, account_id="drill", data_authorization_id="independent-data") == grant
        ctx = copy_context()
        checked.append(ctx)
        with ThreadPoolExecutor(max_workers=1) as worker:
            future = worker.submit(ctx.run, ledger.forward_drill_authority)
            with pytest.raises(ValueError, match="Active drill checkpoint"):
                future.result(timeout=3)

    ledger.commit_forward_drill_attempt(head, row, approval=approval, checkpoint=checkpoint)
    assert ledger.days()[0] == [row["session"]]
    assert ledger.forward_drill_authority()["attempts"] == [row]
    from prajna_core.shadow.forward_drill_step import advance_forward_drill_account
    assert advance_forward_drill_account(roots, ledger, approval, data_authorization_id="independent-data",
                                         advance_id="day-one") is None
    with pytest.raises(ValueError, match="Active drill checkpoint"):
        checked[0].run(ledger.forward_drill_authority)
    with pytest.raises(ValueError, match="no longer current"):
        ledger.commit_forward_drill_attempt(head, row, approval=approval, checkpoint=lambda: pytest.fail("duplicate"))
    assert ledger.days()[0] == [row["session"]]


def test_terminal_missed_attempt_is_durable_without_economic_session_and_failed_commit_rolls_back(account):
    roots, ledger, approval, _ = account
    named_data_authority.authorize_named_forward_drill_data(roots, R, C, **options(), confirm=True)
    row = attempt(ledger, status="missed")
    _, head = ledger.days()

    def denied():
        assert ledger.forward_drill_authority()["attempts"] == []
        raise ValueError("source revoked during final check")

    with pytest.raises(ValueError, match="source revoked"):
        ledger.commit_forward_drill_attempt(head, row, approval=approval, checkpoint=denied)
    assert ledger.days() == ([], head) and ledger.forward_drill_authority()["attempts"] == []
    ledger.commit_forward_drill_attempt(head, row, approval=approval, checkpoint=lambda: None)
    assert ledger.days() == ([], head) and ledger.forward_drill_authority()["attempts"] == [row]
    with pytest.raises(ValueError, match="terminal missed"):
        forward_drill_state.verified_forward_drill_state(roots, R, C, account_id="drill")
    from prajna_core.shadow.forward_drill_step import advance_forward_drill_account
    assert advance_forward_drill_account(roots, ledger, approval, data_authorization_id="independent-data",
                                         advance_id="day-one") is None
    with pytest.raises(ValueError, match="terminal missed"):
        advance_forward_drill_account(roots, ledger, approval, data_authorization_id="independent-data",
                                      advance_id="new-attempt")
    with pytest.raises(ValueError, match="no longer current"):
        ledger.commit_forward_drill_attempt(head, attempt(ledger), approval=approval,
                                            checkpoint=lambda: pytest.fail("missed cannot be recovered"))
    assert ledger.days() == ([], head)


def test_pure_timing_journal_is_never_economic_authority_or_promoted(account):
    roots, ledger, approval, _ = account
    ledger.record_synthetic_forward_timing(
        approval, advance_id="pure", calendar=["2030-01-03", "2030-01-04"], session="2030-01-03",
        source_version=S, required=["invented"], observations={}, scheduled_phase="primary_18",
        job_at=datetime.fromisoformat("2030-01-03T18:00:00+08:00"), checkpoint=lambda: None,
    )
    with pytest.raises(ValueError, match="cannot be promoted"):
        named_data_authority.authorize_named_forward_drill_data(roots, R, C, **options(), confirm=True)
    assert not ledger.days()[0] and ledger.named_data_grant_status(approval=approval) is None


def test_economic_account_cannot_accept_pure_caller_timing_metadata(account):
    roots, ledger, approval, _ = account
    named_data_authority.authorize_named_forward_drill_data(roots, R, C, **options(), confirm=True)
    with pytest.raises(ValueError, match="cannot accept pure caller"):
        ledger.record_synthetic_forward_timing(
            approval, advance_id="pure", calendar=["2030-01-03", "2030-01-04"], session="2030-01-03",
            source_version=S, required=["invented"], observations={}, scheduled_phase="primary_18",
            job_at=datetime.fromisoformat("2030-01-03T18:00:00+08:00"), checkpoint=lambda: None,
        )
    assert not ledger.days()[0] and ledger.forward_timing_attempts(approval) == []


@pytest.mark.parametrize("damage", ["pre_phase_schema", "prior_opening_schema", "previous_full_close_schema", "missing_phase_table", "existing_empty_file"])
def test_noncurrent_synthetic_schema_is_rejected_without_creation_or_migration(account, damage):
    import sqlite3
    from contextlib import closing

    roots, ledger, approval, _ = account
    head = ledger.days()[1]
    row = attempt(ledger)
    if damage == "existing_empty_file":
        ledger.path.write_bytes(b"")  # isolated test-only invalid file
    else:
        if damage == "pre_phase_schema":
            tables = ("synthetic_phase_data_grants", "synthetic_phase_data_revocations", "synthetic_phase_activation",
                      "synthetic_phase_openings", "synthetic_phase_closings")
        elif damage in ("prior_opening_schema", "previous_full_close_schema"):
            tables = ("synthetic_phase_closings",)
        else:
            tables = ("synthetic_phase_data_grants",)
        with closing(sqlite3.connect(ledger.path)) as db, db:
            for table in tables:
                db.execute(f"DROP TABLE {table}")  # exact pre-phase shape or one-table damage in test only
            if damage == "previous_full_close_schema":
                # Exact former complete-close table before continuation requirements.
                db.executescript("""CREATE TABLE IF NOT EXISTS synthetic_phase_closings (
                day TEXT PRIMARY KEY NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
            );
                CREATE TRIGGER IF NOT EXISTS no_synthetic_phase_closings_rewrite BEFORE UPDATE ON synthetic_phase_closings
                    BEGIN SELECT RAISE(ABORT, 'Immutable synthetic phase record'); END;
                    CREATE TRIGGER IF NOT EXISTS no_synthetic_phase_closings_erase BEFORE DELETE ON synthetic_phase_closings
                    BEGIN SELECT RAISE(ABORT, 'Immutable synthetic phase record'); END;
                """)
    before = ledger.path.read_bytes()
    with closing(sqlite3.connect(ledger.path.as_uri() + "?mode=ro", uri=True)) as db:
        schema_before = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        if damage == "pre_phase_schema":
            assert len(schema_before) == 26  # The independently verified original 8c schema.
        elif damage == "prior_opening_schema":
            assert len(schema_before) == 41  # 824 opening-only schema, no closing table.
    request = {k: v for k, v in approval.items() if k != "approved_at"}
    revoked = {"data_authorization_id": "old", "revoked_by": "fixture"}
    actions = (
        ledger.synthetic_phase_authority, ledger.synthetic_phase_activated, ledger.forward_drill_authority,
        ledger.days, ledger.account_approval, ledger.is_paused,
        lambda: ledger.record_forward_drill_opening(request, checkpoint=lambda *_: pytest.fail("invalid schema")),
        lambda: named_data_authority.authorize_named_forward_drill_data(roots, R, C, **options(), confirm=True),
        lambda: ledger.commit_forward_drill_attempt(head, row, approval=approval, checkpoint=lambda: pytest.fail("invalid schema")),
        lambda: ledger.set_paused(True),
        lambda: ledger.revoke_named_data_grant("old", revoked, approval=approval),
        lambda: ledger.record_synthetic_forward_timing(approval, advance_id="pure", calendar=["2030-01-03", "2030-01-04"],
            session="2030-01-03", source_version=S, required=["invented"], observations={}, scheduled_phase="primary_18",
            job_at=datetime.fromisoformat("2030-01-03T18:00:00+08:00"), checkpoint=lambda: pytest.fail("invalid schema")),
    )
    for action in actions:
        with pytest.raises(ValueError, match="schema"):
            action()
        assert ledger.path.read_bytes() == before
    with closing(sqlite3.connect(ledger.path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall() == schema_before



@pytest.mark.parametrize("payload", ["{}", '{"resume_state_digest":null}', '{"resume_state_digest":12}', "not-json"])
def test_new_close_schema_rejects_missing_or_malformed_continuation(account, payload):
    import sqlite3
    from contextlib import closing

    _, ledger, _, _ = account
    before = ledger.path.read_bytes()
    with closing(sqlite3.connect(ledger.path)) as db, db:
        with pytest.raises((sqlite3.IntegrityError, sqlite3.OperationalError)):
            db.execute("INSERT INTO synthetic_phase_closings VALUES (?,?,?)", ("2030-01-01", "0"*64, payload))
        assert db.execute("SELECT count(*) FROM synthetic_phase_closings").fetchone()[0] == 0
    assert ledger.path.read_bytes() == before
