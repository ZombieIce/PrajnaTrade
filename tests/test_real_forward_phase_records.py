"""Invented real-shaped account phase schema and immutable chain only."""
import sqlite3
from datetime import datetime

import pytest

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.shadow import real_forward_phase_records as records
from prajna_core.shadow.ledger_schema import initialize_shadow_ledger_schema


def database():
    db = sqlite3.connect(":memory:")
    initialize_shadow_ledger_schema(db, pending_real=True, rehearsal_controls=False,
                                   named_controls=False, forward_drill=False)
    return db


def fixture():
    identity = {"scope": "named_real_pending_forward_account_v1", "data_kind": "real", "mode": "forward",
                "account_id": "invented"}
    approval = {"approved_at": "2030-01-01T09:00:00+08:00", "expires_at": "2030-01-10T00:00:00+08:00"}
    scope = {"account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
             "admitted_at": "2030-01-01T08:00:00+08:00", "validation_end": "2029-12-31", "warmup_sessions": 1,
             "clock": {"signal_cutoff": "15:31", "signal_timezone": "Asia/Shanghai"}}
    calendar = ["2030-01-01", "2030-01-02", "2030-01-03", "2030-01-04"]
    forward = {"scope": scope, "source": {"calendar": calendar, "calendar_digest": digest(calendar), "source_version": "a"*64},
               "grant": {"data_authorization_id": "forward", "approved_at": approval["approved_at"], "expires_at": approval["expires_at"]}}
    history = {"scope": scope, "source": {"sessions": [calendar[0]], "calendar_digest": digest(calendar), "source_version": "b"*64},
               "grant": {"data_authorization_id": "history", "approved_at": approval["approved_at"], "expires_at": approval["expires_at"]}}
    request = {"activation_id": "one", "approved_by": "invented", "expires_at": approval["expires_at"]}
    now = datetime.fromisoformat("2030-01-01T10:00:00+08:00")
    return identity, approval, history, forward, request, now


def insert(db, table, key, identity, approval, record):
    db.execute(f"INSERT INTO {table} VALUES (?,?,?)",
               (key, digest([identity, approval, record]), canonical_json(record)))


def test_pending_cannot_write_session_or_orphan_phase():
    db = database()
    identity, approval, *_ = fixture()
    assert records.read_real_phase_records(db, identity, approval)["activation"] is None
    with pytest.raises(sqlite3.IntegrityError, match="cannot execute"):
        db.execute("INSERT INTO sessions VALUES ('2030-01-02','invented','{}')")
    with pytest.raises(sqlite3.IntegrityError, match="activation"):
        db.execute("INSERT INTO real_forward_openings VALUES ('2030-01-02','invented','{}')")


def test_activation_is_pinned_to_current_grants_and_exact_first_day():
    identity, approval, history, forward, request, now = fixture()
    activation = records.build_real_activation(identity, approval, history, forward, request, now=now)
    assert activation["first_forward_day"] == "2030-01-02"
    assert activation["initial_warmup"] == ["2030-01-01"]
    assert activation["forward_grant_digest"] == digest(forward["grant"])
    assert activation["history_grant_digest"] == digest(history["grant"])
    with pytest.raises(ValueError, match="history"):
        records.build_real_activation(identity, approval, {**history, "source": {**history["source"], "sessions": ["2030-01-02"]}},
                                      forward, request, now=now)
    with pytest.raises(ValueError):
        records.build_real_activation({**identity, "data_kind": "synthetic"}, approval, history, forward, request, now=now)


def test_activated_pending_state_and_session_gate_are_immutable():
    db = database()
    identity, approval, history, forward, request, now = fixture()
    activation = records.build_real_activation(identity, approval, history, forward, request, now=now)
    insert(db, "real_forward_activation", 1, identity, approval, activation)
    state = records.read_real_phase_records(db, identity, approval)
    assert state["activation"] == activation and not state["rows"]
    with pytest.raises(sqlite3.IntegrityError, match="cannot execute"):
        db.execute("INSERT INTO sessions VALUES ('2030-01-02','invented','{}')")
    with pytest.raises(sqlite3.IntegrityError, match="Immutable"):
        db.execute("UPDATE real_forward_activation SET payload='{}'")
    with pytest.raises(sqlite3.IntegrityError, match="opening"):
        db.execute("INSERT INTO real_forward_closings VALUES ('2030-01-02','invented','{}')")


def test_chain_accepts_only_exact_day_open_close_and_bound_session():
    db = database()
    identity, approval, history, forward, request, now = fixture()
    activation = records.build_real_activation(identity, approval, history, forward, request, now=now)
    insert(db, "real_forward_activation", 1, identity, approval, activation)
    day = activation["first_forward_day"]
    opening = records.build_real_opening_record(activation, day, None, {"opening": "fake"}, {"date": day, "accounts": {"candidate": {}, "benchmark": {}, "buy_hold": {}}})
    insert(db, "real_forward_openings", day, identity, approval, opening)
    state = records.read_real_phase_records(db, identity, approval)
    assert state["opening"] == opening and not state["rows"]
    close = records.build_real_closing_record(activation, opening, {"closing": "fake"}, {"opening": "fake", "closing": "fake"},
                                               {"date": day, "accounts": {"candidate": {}, "benchmark": {}, "buy_hold": {}}},
                                               {"candidate": {}, "benchmark": {}, "buy_hold": {}})
    insert(db, "real_forward_closings", day, identity, approval, close)
    row = records.real_session_row(activation, close)
    head = digest([digest(identity), row])
    db.execute("INSERT INTO sessions VALUES (?,?,?)", (day, head, canonical_json(row)))
    state = records.read_real_phase_records(db, identity, approval)
    assert state["head"] == head and state["opening"] is None and state["rows"] == [row]
    assert state["closings"][day]["archive_digest"] == digest(close["archive"])
    with pytest.raises(sqlite3.IntegrityError, match="Immutable"):
        db.execute("UPDATE real_forward_closings SET payload='{}'")
    with pytest.raises(sqlite3.IntegrityError, match="cannot execute"):
        db.execute("INSERT INTO sessions VALUES ('2030-01-03','invented','{}')")


def test_old_pending_storage_cannot_auto_extend_or_read_as_current(tmp_path):
    from contextlib import closing

    from prajna_core.shadow.ledger import ShadowLedger

    identity, *_ = fixture()
    ledger = ShadowLedger.for_pending_forward_account(tmp_path, identity, create=True)
    with closing(sqlite3.connect(ledger.path)) as db:
        # Deliberately older/partial shape, no activation/phase records.
        db.execute("CREATE TABLE sessions (day TEXT PRIMARY KEY, fingerprint TEXT, payload TEXT)")
        db.commit()
    ledger.path.chmod(0o600)
    before = ledger.path.read_bytes()
    for initialize in (True, False):
        with pytest.raises(ValueError, match="checked account opening owner"):
            with ledger.open(initialize=initialize):
                pytest.fail("Old pending database must not expose a raw connection")
    with pytest.raises(ValueError, match="Invalid pending real forward account schema"):
        ledger.days()
    assert ledger.path.read_bytes() == before
    with closing(sqlite3.connect(ledger.path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("sessions",)]


def test_public_raw_pending_open_and_activated_days_do_not_authorize_records(tmp_path):
    from contextlib import closing

    from prajna_core.shadow.ledger import ShadowLedger

    identity, approval, history, forward, request, now = fixture()
    ledger = ShadowLedger.for_pending_forward_account(tmp_path, identity, create=True)
    # Deliberate test-only SQL fixture imagines a copied, shaped account.
    # There is no A/provider lease here; detached data cannot authorize it.
    with closing(sqlite3.connect(ledger.path)) as db:
        initialize_shadow_ledger_schema(db, pending_real=True, rehearsal_controls=False,
                                       named_controls=False, forward_drill=False)
        db.execute("INSERT INTO pending_forward_identity VALUES (1,?,?)",
                   (digest(identity), canonical_json(identity)))
        db.execute("INSERT INTO pending_forward_approval VALUES (1,?,?)",
                   (digest([identity, approval]), canonical_json(approval)))
        activation = records.build_real_activation(identity, approval, history, forward, request, now=now)
        insert(db, "real_forward_activation", 1, identity, approval, activation)
        db.commit()
    ledger.path.chmod(0o600)
    before = ledger.path.read_bytes()
    for initialize in (True, False):
        with pytest.raises(ValueError, match="raw connection is unavailable"):
            with ledger.open(initialize=initialize) as db:
                db.execute("INSERT INTO real_forward_openings VALUES ('2030-01-02','invented','{}')")
    with pytest.raises(ValueError, match="verified current account report"):
        ledger.days()
    with pytest.raises(ValueError, match="cannot advance"):
        ledger.append(digest(identity), {"date": "2030-01-02"})
    assert ledger.path.read_bytes() == before
