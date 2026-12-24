"""Explicitly disabled real path and separate synthetic forward-drill account boundaries."""
from datetime import UTC, datetime, timedelta

import pytest
from test_v2_shadow_named_gate import roots as workspace_roots

R, C = "a" * 64, "b" * 64


def expires():
    return (datetime.now(UTC) + timedelta(days=1)).isoformat()


def test_forward_drill_cannot_open_without_explicit_independent_approval(tmp_path):
    from prajna_core.shadow.forward_drill import open_forward_drill

    workspace = workspace_roots(tmp_path)
    with pytest.raises(ValueError, match="Explicit synthetic forward drill account"):
        open_forward_drill(workspace, R, C, account_id="new", approval_id="separate", approved_by="fixture",
                           expires_at=expires(), confirm=False)
    assert not (workspace.data / "shadow_named_forward_drills").exists()


def test_real_preflight_does_not_consume_synthetic_release_route(tmp_path, monkeypatch):
    from prajna_core.governance import named_validation
    from prajna_core.shadow.forward_release import inspect_forward_release

    workspace = workspace_roots(tmp_path)
    monkeypatch.setattr(named_validation, "named_release_validation_mode", lambda *_: "personal_validation")
    monkeypatch.setattr(named_validation, "verified_personal_named_release", lambda *_: pytest.fail("synthetic cannot go real"))
    with pytest.raises(ValueError, match="explicitly admitted real"):
        inspect_forward_release(workspace, R, C)
    assert not (workspace.data / "shadow_named_forward_drills").exists()


def test_forward_drill_journal_is_not_old_replay_or_real_account(tmp_path):
    from prajna_core.shadow.ledger import ShadowLedger

    identity = {"strategy_id": "invented", "account_id": "same-id", "scope": "named_synthetic_forward_drill_account_v1",
                "data_kind": "synthetic", "mode": "forward_drill", "release_id": R, "candidate_digest": C}
    drill = ShadowLedger.for_forward_drill(tmp_path, identity, create=True)
    approval = {"id": "separate"}
    drill.record_account_approval(approval)
    assert ShadowLedger.for_forward_drill(tmp_path, identity).account_approval() == approval
    assert not (tmp_path / "shadow_named_accounts").exists()
    assert not (tmp_path / "shadow_ledgers").exists()
    with pytest.raises(ValueError, match="synthetic"):
        ShadowLedger.for_forward_drill(tmp_path, {**identity, "data_kind": "real"}, create=True)
    with pytest.raises(ValueError, match="replay"):
        ShadowLedger.for_named_account(tmp_path, identity, create=True)
    assert drill.days()[0] == []


def test_real_route_missing_provider_never_downgrades(tmp_path, monkeypatch):
    from prajna_core.governance import named_validation
    from prajna_core.shadow.forward_release import inspect_forward_release

    workspace = workspace_roots(tmp_path)
    monkeypatch.setattr(named_validation, "named_release_validation_mode", lambda *_: "personal_real_market_simulation")
    monkeypatch.delattr(named_validation, "verified_named_forward_release", raising=False)
    monkeypatch.setattr(named_validation, "verified_personal_named_release", lambda *_: pytest.fail("no fallback"))
    with pytest.raises(ValueError, match="verification is not installed"):
        inspect_forward_release(workspace, R, C)
    assert not (workspace.data / "shadow_named_forward_drills").exists()


def test_forward_drill_cli_unknown_release_has_no_account(tmp_path, capsys):
    import json

    from prajna_core.governance.observed_store import ObservedStore
    from prajna_core.shadow.cli import main

    workspace = workspace_roots(tmp_path)
    ObservedStore(workspace.data)
    args = ["--workspace", str(workspace.root), "--release", R, "--candidate", C, "--account-id", "example"]
    request = [*args, "--approval-id", "independent", "--approved-by", "fixture", "--expires-at", expires()]
    assert main(["open-forward-drill", *request]) == 2
    assert "Explicit synthetic forward drill account" in json.loads(capsys.readouterr().out)["error"]
    assert main(["open-forward-drill", *request, "--confirm"]) == 2
    assert "Unknown approved release" in json.loads(capsys.readouterr().out)["error"]
    assert main(["forward-drill-report", *args]) == 2
    assert "Unknown approved release" in json.loads(capsys.readouterr().out)["error"]
    assert not (workspace.data / "shadow_named_forward_drills").exists()


def test_forward_drill_has_independent_immutable_approval_and_no_replay_data_right(tmp_path):
    from prajna_core.shadow.ledger import ShadowLedger

    ordinary = {"strategy_id": "example", "account_id": "same", "mode": "replay", "data_kind": "synthetic",
                "scope": "named_synthetic_shadow_account_v1"}
    replay = ShadowLedger.for_named_account(tmp_path, ordinary, create=True)
    replay.record_account_approval({"id": "ordinary"})
    forward = ShadowLedger.for_forward_drill(tmp_path, {
        **ordinary, "mode": "forward_drill", "scope": "named_synthetic_forward_drill_account_v1"}, create=True)
    approval = {"id": "independent-drill"}
    assert forward.record_account_approval(approval) == approval
    assert forward.record_account_approval(approval) == approval
    with pytest.raises(ValueError, match="immutable approval"):
        forward.record_account_approval({"id": "ordinary"})
    assert forward.path != replay.path and replay.account_approval() == {"id": "ordinary"}
    with pytest.raises(ValueError, match="forward drill Data grant"):
        forward.record_named_data_grant({"data_authorization_id": "replay-grant"}, approval=approval)
    with pytest.raises(ValueError, match="forward drill daily commit"):
        forward.commit_named_session(forward.days()[1], {}, approval=approval, checkpoint=lambda: pytest.fail("disabled"))
    assert not forward.days()[0] and not replay.days()[0]
    forward.set_paused(True)
    reopened = ShadowLedger.for_forward_drill(tmp_path, forward.identity)
    assert reopened.is_paused() and reopened.account_approval() == approval and not replay.is_paused()


def assert_installed_forward_drill_opening(console, release):
    """Opt-in native-installed acceptance helper after a genuine synthetic personal release."""
    assert release["data_kind"] == "synthetic"
    request = ("--release", release["release_id"], "--candidate", release["candidate_digest"])
    rejected = console("prajna-shadow", "inspect-forward-release", *request, expect=2, allowed=set())
    assert "explicitly admitted real" in rejected["error"]
    account = (*request, "--account-id", "independent-forward-drill")
    approval = (*account, "--approval-id", "independent-drill-opening", "--approved-by",
                "Synthetic fixture operator", "--expires-at", expires())
    assert console("prajna-shadow", "open-forward-drill", *approval, expect=2, allowed=set())["status"] == "error"
    opened = console("prajna-shadow", "open-forward-drill", *approval, "--confirm", allowed=set())
    assert opened["status"] == "awaiting_forward_drill_data_authorization"
    assert opened["mode"] == "forward_drill" and opened["data_kind"] == "synthetic"
    assert opened["actual_forward"] is False and opened["data_authorization"] is None
    assert opened["schedule_enabled"] is False and opened["sessions"] == 0
    for book in opened["accounts"].values():
        assert book["cash"] == book["nav"] == opened["cost_rules"]["initial_cash"]
        assert not book["positions"] and not book["pending_orders"] and not book["fills"]
    assert console("prajna-shadow", "open-forward-drill", *approval, "--confirm", allowed=set()) == opened
    assert console("prajna-shadow", "forward-drill-report", *account, allowed=set()) == opened
    assert console("prajna-shadow", "pause-forward-drill", *account, allowed=set())["status"] == "paused"
    assert console("prajna-shadow", "resume-forward-drill", *account, allowed=set()) == opened
    assert console("prajna-shadow", "step-forward-drill", *account, expect=2, allowed=set())["status"] == "error"
    assert console("prajna-shadow", "forward-drill-report", *account, allowed=set()) == opened
    return account


def test_synthetic_timing_journal_derives_missed_and_never_rebooks(tmp_path):
    from datetime import datetime

    from prajna_core.shadow.ledger import ShadowLedger

    ledger = ShadowLedger.for_forward_drill(tmp_path, {
        "strategy_id": "invented", "account_id": "clock", "scope": "named_synthetic_forward_drill_account_v1",
        "data_kind": "synthetic", "mode": "forward_drill"}, create=True)
    approval = ledger.record_account_approval({"id": "fixture"})
    day, next_day = "2030-02-01", "2030-02-04"
    source = "1" * 64
    key = "510300/etf_close"

    def input_at(query):
        return {key: {"source_version": source, "packet_digest": "2" * 64, "fact_digest": "3" * 64,
                      "receipt_digest": "4" * 64, "query_digest": "5" * 64,
                      "effective_at": f"{day}T15:00:00+08:00", "received_at": f"{day}T15:29:00+08:00",
                      "queryable_observed_by": f"{day}T{query}:00+08:00"}}

    def request(advance_id, phase, job, query):
        return ledger.record_synthetic_forward_timing(
            approval, advance_id=advance_id, calendar=[day, next_day], session=day,
            source_version=source, required=[key], observations=input_at(query), scheduled_phase=phase,
            job_at=datetime.fromisoformat(job), checkpoint=lambda: None,
        )
    late = request("primary", "primary_18", f"{day}T18:00:00+08:00", "15:32")
    assert late["decision_status"] == "missed" and late["authority_granted"] is False
    assert request("primary", "primary_18", f"{day}T18:00:00+08:00", "15:32") == late
    with pytest.raises(ValueError, match="Advance ID"):
        request("primary", "primary_18", f"{day}T18:00:00+08:00", "15:30")
    retry = request("retry", "recheck_21", f"{day}T21:00:00+08:00", "15:30")
    assert retry["decision_status"] == "missed" and retry["prior_status"] == "missed"
    recovered = request("recovery", "recovery_0830", f"{next_day}T08:30:00+08:00", "15:30")
    assert recovered["decision_status"] == "recovery_only" and not recovered["may_compute_decision"]
    # The original historical result remains idempotent even after a later
    # recovery; only a new ID can be refused as backdated.
    assert request("primary", "primary_18", f"{day}T18:00:00+08:00", "15:32") == late
    assert len(ledger.forward_timing_attempts(approval)) == 3
    assert not ledger.days()[0]
    assert all(not row["result"]["actual_forward"] for row in ledger.forward_timing_attempts(approval))
    ledger.set_paused(True)
    with pytest.raises(ValueError, match="paused"):
        request("paused", "recheck_21", f"{day}T21:30:00+08:00", "15:30")
    assert len(ledger.forward_timing_attempts(approval)) == 3


def test_timely_fixture_assessment_is_not_economic_authority_and_rolls_back(tmp_path):
    import sqlite3
    from datetime import datetime

    from prajna_core.shadow.ledger import ShadowLedger

    ledger = ShadowLedger.for_forward_drill(tmp_path, {
        "strategy_id": "invented", "account_id": "timely", "scope": "named_synthetic_forward_drill_account_v1",
        "data_kind": "synthetic", "mode": "forward_drill"}, create=True)
    approval = ledger.record_account_approval({"id": "fixture"})
    day, source, key = "2030-02-01", "1" * 64, "510300/etf_close"
    kwargs = dict(advance_id="timely", calendar=[day, "2030-02-04"], session=day, source_version=source,
                  required=[key], observations={key: {
                      "source_version": source, "packet_digest": "2" * 64, "fact_digest": "3" * 64,
                      "receipt_digest": "4" * 64, "query_digest": "5" * 64,
                      "effective_at": f"{day}T15:00:00+08:00", "received_at": f"{day}T15:29:00+08:00",
                      "queryable_observed_by": f"{day}T15:30:00+08:00",
                  }}, scheduled_phase="primary_18", job_at=datetime.fromisoformat(f"{day}T18:00:00+08:00"))
    def deny():
        raise ValueError("fixture approval checkpoint denied")
    with pytest.raises(ValueError, match="checkpoint denied"):
        ledger.record_synthetic_forward_timing(approval, **kwargs, checkpoint=deny)
    assert ledger.forward_timing_attempts(approval) == [] and not ledger.days()[0]
    ready = ledger.record_synthetic_forward_timing(approval, **kwargs, checkpoint=lambda: None)
    assert ready["status"] == "ready" and ready["may_compute_decision"] is True
    assert ready["authority_granted"] is False and ready["opening_eligibility_verified"] is False
    assert ready["actual_forward"] is False and not ledger.days()[0]
    with pytest.raises(ValueError, match="forward drill daily commit"):
        ledger.commit_named_session(ledger.days()[1], {}, approval=approval, checkpoint=lambda: pytest.fail("no authority"))
    with ledger.open() as db:
        with pytest.raises(sqlite3.IntegrityError, match="Immutable synthetic forward timing"):
            db.execute("INSERT OR REPLACE INTO forward_timing_attempts VALUES (1,?,?,?)", ("timely", "bad", "{}"))
    assert len(ledger.forward_timing_attempts(approval)) == 1


@pytest.mark.parametrize("recovery_time", ["08:30", "09:45"])
def test_recovery_first_cannot_backdate_a_new_timing_attempt(tmp_path, recovery_time):
    from prajna_core.shadow.ledger import ShadowLedger

    ledger = ShadowLedger.for_forward_drill(tmp_path, {
        "strategy_id": "invented", "account_id": "clock", "scope": "named_synthetic_forward_drill_account_v1",
        "data_kind": "synthetic", "mode": "forward_drill"}, create=True)
    approval = ledger.record_account_approval({"id": "fixture"})
    day, next_day, source, key = "2030-02-01", "2030-02-04", "1" * 64, "510300/etf_close"

    def request(advance_id, phase, job):
        return ledger.record_synthetic_forward_timing(
            approval, advance_id=advance_id, calendar=[day, next_day], session=day,
            source_version=source, required=[key], observations={key: {
                "source_version": source, "packet_digest": "2" * 64, "fact_digest": "3" * 64,
                "receipt_digest": "4" * 64, "query_digest": "5" * 64,
                "effective_at": f"{day}T15:00:00+08:00", "received_at": f"{day}T15:29:00+08:00",
                "queryable_observed_by": f"{day}T15:30:00+08:00",
            }}, scheduled_phase=phase, job_at=datetime.fromisoformat(job), checkpoint=lambda: None,
        )
    recovery = request("recovery", "recovery_0830", f"{next_day}T{recovery_time}:00+08:00")
    assert recovery["decision_status"] == "recovery_only" and recovery["may_compute_decision"] is False
    assert recovery["recovery_late"] is (recovery_time == "09:45")
    for phase, hour in (("primary_18", "18:00"), ("recheck_21", "21:00")):
        with pytest.raises(ValueError, match="clock.*regressed"):
            request("backdated-" + phase, phase, f"{day}T{hour}:00+08:00")
    assert request("recovery", "recovery_0830", f"{next_day}T{recovery_time}:00+08:00") == recovery
    assert len(ledger.forward_timing_attempts(approval)) == 1 and not ledger.days()[0]


@pytest.mark.parametrize("stage", ["final_lease_check", "waiting_for_transaction"])
def test_forward_drill_account_expiry_during_final_lease_check_rolls_back(tmp_path, monkeypatch, stage):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing, contextmanager
    from threading import Event

    from prajna_core.shadow import forward_drill, named_account_state
    from prajna_core.shadow.ledger import ShadowLedger

    workspace = workspace_roots(tmp_path)
    now = datetime.now(UTC)
    deadline = now + timedelta(seconds=20)
    clock = [now]

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    monkeypatch.setattr(named_account_state, "datetime", FixtureClock)
    monkeypatch.setattr(forward_drill, "datetime", FixtureClock)
    identity = {"strategy_id": "invented", "account_id": "clock", "scope": "named_synthetic_forward_drill_account_v1",
                "data_kind": "synthetic", "mode": "forward_drill"}
    identity["cost_rules"] = {"initial_cash": 100_000}
    monkeypatch.setattr(forward_drill, "_identity", lambda *_: identity)
    ledger = ShadowLedger.for_forward_drill(workspace.data, identity, create=True)
    approval = ledger.record_account_approval({
        "id": "fixture", "approved_by": "fixture", "purpose": "synthetic_forward_drill_account_only",
        "approved_at": (now - timedelta(seconds=20)).isoformat(), "expires_at": deadline.isoformat(),
    })

    @contextmanager
    def fixture_lease(*_):
        def checkpoint():
            # Governance check itself may take time; expiry must be checked
            # again after the last live authority check and before COMMIT.
            if stage == "final_lease_check":
                clock[0] = deadline
        yield None, None, None, checkpoint

    monkeypatch.setattr(forward_drill, "open_shadow_release_lease", fixture_lease)

    def record():
        return forward_drill.record_forward_drill_timing(
            workspace, R, C, account_id="clock", advance_id="recovery", calendar=["2030-02-01", "2030-02-04"],
            session="2030-02-01", source_version="1" * 64, required=["invented"], observations={},
            scheduled_phase="recovery_0830", job_at=datetime.fromisoformat("2030-02-04T08:30:00+08:00"),
        )

    if stage == "waiting_for_transaction":
        reached_writer = Event()
        original_open = ShadowLedger.open

        @contextmanager
        def observed_open(self, **kwargs):
            # _load passed before the worker reached the real SQLite writer.
            reached_writer.set()
            with original_open(self, **kwargs) as db:
                yield db

        monkeypatch.setattr(ShadowLedger, "open", observed_open)
        with ThreadPoolExecutor(max_workers=1) as worker, closing(sqlite3.connect(ledger.path)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            try:
                future = worker.submit(record)
                assert reached_writer.wait(timeout=5)
                assert not future.done()
                clock[0] = deadline
            finally:
                lock.rollback()
            with pytest.raises(ValueError, match="Account approval expired"):
                future.result(timeout=10)
    else:
        with pytest.raises(ValueError, match="Account approval expired"):
            record()
    assert ledger.forward_timing_attempts(approval) == [] and ledger.days()[0] == []


@pytest.mark.parametrize("operation", ["timing", "opening", "control"])
def test_drill_read_transaction_cannot_delay_commit_past_approval_expiry(tmp_path, monkeypatch, operation):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing, contextmanager
    from threading import Event

    from prajna_core.shadow import forward_drill, named_account_state
    from prajna_core.shadow.ledger import ShadowLedger

    workspace = workspace_roots(tmp_path)
    now = datetime.now(UTC)
    deadline = now + timedelta(seconds=20)
    clock = [now]

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    monkeypatch.setattr(named_account_state, "datetime", FixtureClock)
    monkeypatch.setattr(forward_drill, "datetime", FixtureClock)
    identity = {"strategy_id": "invented", "account_id": "clock", "scope": "named_synthetic_forward_drill_account_v1",
                "data_kind": "synthetic", "mode": "forward_drill", "cost_rules": {"initial_cash": 100_000}}
    monkeypatch.setattr(forward_drill, "_identity", lambda *_: identity)
    ledger = ShadowLedger.for_forward_drill(workspace.data, identity, create=True)
    approval = ledger.record_account_approval({
        "id": "fixture", "approved_by": "fixture", "purpose": "synthetic_forward_drill_account_only",
        "approved_at": (now - timedelta(seconds=20)).isoformat(), "expires_at": deadline.isoformat(),
    })
    reached_writer, final_checked = Event(), Event()
    original_open = ShadowLedger.open

    @contextmanager
    def observed_open(self, **kwargs):
        reached_writer.set()
        with original_open(self, **kwargs) as db:
            yield db

    @contextmanager
    def fixture_lease(*_):
        yield None, None, None, final_checked.set

    monkeypatch.setattr(ShadowLedger, "open", observed_open)
    monkeypatch.setattr(forward_drill, "open_shadow_release_lease", fixture_lease)

    def mutate():
        if operation == "opening":
            return forward_drill.open_forward_drill(
                workspace, R, C, account_id="clock", approval_id="fixture", approved_by="fixture",
                expires_at=deadline.isoformat(), confirm=True,
            )
        if operation == "control":
            return forward_drill.read_forward_drill(workspace, R, C, account_id="clock", action="pause")
        return forward_drill.record_forward_drill_timing(
            workspace, R, C, account_id="clock", advance_id="recovery", calendar=["2030-02-01", "2030-02-04"],
            session="2030-02-01", source_version="1" * 64, required=["invented"], observations={},
            scheduled_phase="recovery_0830", job_at=datetime.fromisoformat("2030-02-04T08:30:00+08:00"),
        )

    with ThreadPoolExecutor(max_workers=1) as worker, closing(sqlite3.connect(ledger.path)) as reader:
        assert reader.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM account_approval").fetchall()
        try:
            future = worker.submit(mutate)
            assert reached_writer.wait(timeout=5)
            # DELETE-mode COMMIT would wait for this reader *after* a
            # BEGIN IMMEDIATE and successful final check. EXCLUSIVE must
            # wait before that check, not after it.
            assert not final_checked.wait(timeout=0.2)
            assert not future.done()
            clock[0] = deadline
        finally:
            reader.rollback()
        with pytest.raises(ValueError, match="Account approval expired"):
            future.result(timeout=10)

    assert ledger.forward_timing_attempts(approval) == [] and ledger.days()[0] == []
    assert not ledger.is_paused() and ledger.account_approval() == approval


def test_forward_drill_rejects_different_sqlite_journal_lock_mode(tmp_path):
    import sqlite3
    from contextlib import closing

    from prajna_core.shadow.ledger import ShadowLedger

    ledger = ShadowLedger.for_forward_drill(tmp_path, {
        "strategy_id": "invented", "account_id": "clock", "scope": "named_synthetic_forward_drill_account_v1",
        "data_kind": "synthetic", "mode": "forward_drill"}, create=True)
    approval = ledger.record_account_approval({"id": "fixture"})
    with closing(sqlite3.connect(ledger.path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    with pytest.raises(ValueError, match="DELETE journal mode"):
        ledger.set_forward_drill_paused(True, approval=approval, checkpoint=lambda: pytest.fail("not checked"))
    assert not ledger.days()[0] and not ledger.is_paused()


def test_failed_first_drill_opening_can_retry_new_explicit_approval(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from prajna_core.shadow import forward_drill
    from prajna_core.shadow.ledger import ShadowLedger

    workspace = workspace_roots(tmp_path)
    identity = {"strategy_id": "invented", "account_id": "recoverable", "scope": "named_synthetic_forward_drill_account_v1",
                "data_kind": "synthetic", "mode": "forward_drill", "cost_rules": {"initial_cash": 100_000}}
    monkeypatch.setattr(forward_drill, "_identity", lambda *_: identity)
    denied = [True]

    @contextmanager
    def fixture_lease(*_):
        def checkpoint():
            if denied[0]:
                raise ValueError("fixture release revoked during first opening")
        yield None, None, None, checkpoint

    monkeypatch.setattr(forward_drill, "open_shadow_release_lease", fixture_lease)
    expiry = expires()

    def open_account(approval_id):
        return forward_drill.open_forward_drill(
            workspace, R, C, account_id="recoverable", approval_id=approval_id, approved_by="fixture",
            expires_at=expiry, confirm=True,
        )

    with pytest.raises(ValueError, match="fixture release revoked"):
        open_account("failed-opening")
    ledger = ShadowLedger.for_forward_drill(workspace.data, identity)
    assert not ledger.days()[0]
    with pytest.raises(ValueError, match="Missing account approval"):
        ledger.account_approval()
    denied[0] = False
    accepted = open_account("fresh-explicit-opening")
    assert accepted["account_approval"]["id"] == "fresh-explicit-opening"
    assert accepted["sessions"] == 0 and accepted["data_authorization"] is None
    assert open_account("fresh-explicit-opening") == accepted
    with pytest.raises(ValueError, match="immutable account approval"):
        open_account("different-again")


@pytest.mark.parametrize("damage", ["stray_control", "partial_identity", "missing_trigger", "missing_table", "extra_table", "extra_trigger"])
def test_empty_drill_recovery_never_repairs_or_claims_nonempty_or_damaged_schema(tmp_path, damage):
    from prajna_core.contracts.schema import canonical_json, digest
    from prajna_core.shadow.ledger import ShadowLedger

    identity = {"strategy_id": "invented", "account_id": "recoverable", "scope": "named_synthetic_forward_drill_account_v1",
                "data_kind": "synthetic", "mode": "forward_drill"}
    ledger = ShadowLedger.for_forward_drill(tmp_path, identity, create=True)
    with ledger.open() as db, db:
        if damage == "stray_control":
            db.execute("INSERT INTO control VALUES (1,0)")
        elif damage == "partial_identity":
            db.execute("INSERT INTO named_account_identity VALUES (1,?,?)", (digest(identity), canonical_json(identity)))
        elif damage == "missing_trigger":
            db.execute("DROP TRIGGER no_approval_rewrite")
        elif damage == "missing_table":
            db.execute("DROP TABLE forward_timing_attempts")
        elif damage == "extra_table":
            db.execute("CREATE TABLE sqliteXextra (value TEXT)")
        else:
            db.execute("CREATE TRIGGER sqliteXunexpected AFTER INSERT ON account_approval "
                       "BEGIN INSERT INTO control VALUES (1,1); END")
    request = {"id": "fresh", "approved_by": "fixture", "purpose": "synthetic_forward_drill_account_only",
               "expires_at": expires()}
    with pytest.raises(ValueError, match="not empty|incomplete|schema"):
        ledger.record_forward_drill_opening(request, checkpoint=lambda _: pytest.fail("damaged account admitted"))
    with ledger.open(initialize=False) as db:
        assert not db.execute("SELECT 1 FROM account_approval").fetchone()
        if damage == "missing_trigger":
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='no_approval_rewrite'").fetchone()
        if damage == "missing_table":
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='forward_timing_attempts'").fetchone()
        assert damage == "stray_control" or not db.execute("SELECT 1 FROM control").fetchone()


def test_two_concurrent_first_drill_openings_same_approval_are_idempotent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from prajna_core.shadow.ledger import ShadowLedger

    identity = {"strategy_id": "invented", "account_id": "concurrent", "scope": "named_synthetic_forward_drill_account_v1",
                "data_kind": "synthetic", "mode": "forward_drill"}
    request = {"id": "same-approved-opening", "approved_by": "fixture", "purpose": "synthetic_forward_drill_account_only",
               "expires_at": expires()}
    start = Barrier(2)

    def opening():
        ledger = ShadowLedger.for_forward_drill(tmp_path, identity, create=True)
        start.wait(timeout=5)
        return ledger.record_forward_drill_opening(request, checkpoint=lambda _: None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = pool.submit(opening), pool.submit(opening)
        a, b = one.result(timeout=10), two.result(timeout=10)
    assert a == b
    ledger = ShadowLedger.for_forward_drill(tmp_path, identity)
    assert ledger.account_approval() == a and not ledger.days()[0]


@pytest.mark.parametrize("replacement", ["symlink", "hardlink"])
def test_drill_first_open_rejects_another_account_file_after_initial_constructor(tmp_path, replacement):
    import os

    from prajna_core.shadow.ledger import ShadowLedger

    identity = {"strategy_id": "invented", "account_id": "target", "scope": "named_synthetic_forward_drill_account_v1",
                "data_kind": "synthetic", "mode": "forward_drill"}
    target = ShadowLedger.for_forward_drill(tmp_path, identity, create=True)
    other = ShadowLedger.for_forward_drill(tmp_path, {**identity, "account_id": "other"}, create=True)
    with other.open():
        pass
    assert not target.path.exists()
    if replacement == "symlink":
        target.path.symlink_to(other.path)
    else:
        os.link(other.path, target.path)
    request = {"id": "fresh", "approved_by": "fixture", "purpose": "synthetic_forward_drill_account_only",
               "expires_at": expires()}
    with pytest.raises(ValueError, match="Unsafe.*file"):
        target.record_forward_drill_opening(request, checkpoint=lambda _: pytest.fail("wrong account file admitted"))
    with other.open(initialize=False) as db:
        assert not db.execute("SELECT 1 FROM account_approval").fetchone()
        assert not db.execute("SELECT 1 FROM named_account_identity").fetchone()


def test_drill_open_rechecks_path_after_native_connection_before_writing(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from prajna_core.shadow.ledger import ShadowLedger

    identity = {"strategy_id": "invented", "account_id": "target", "scope": "named_synthetic_forward_drill_account_v1",
                "data_kind": "synthetic", "mode": "forward_drill"}
    target = ShadowLedger.for_forward_drill(tmp_path, identity, create=True)
    other = ShadowLedger.for_forward_drill(tmp_path, {**identity, "account_id": "other"}, create=True)
    with other.open():
        pass
    original_open = ShadowLedger.open
    replaced = target.path.with_name("original.sqlite")

    @contextmanager
    def swap_after_connection(self, **kwargs):
        with original_open(self, **kwargs) as db:
            if self.path == target.path:
                target.path.rename(replaced)
                target.path.symlink_to(other.path)
            yield db

    monkeypatch.setattr(ShadowLedger, "open", swap_after_connection)
    request = {"id": "fresh", "approved_by": "fixture", "purpose": "synthetic_forward_drill_account_only",
               "expires_at": expires()}
    with pytest.raises(ValueError, match="Unsafe.*file.*changed"):
        target.record_forward_drill_opening(request, checkpoint=lambda _: pytest.fail("changed account file admitted"))
    assert target.path.is_symlink() and replaced.exists()
    with other.open(initialize=False) as db:
        assert not db.execute("SELECT 1 FROM account_approval").fetchone()
