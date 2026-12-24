"""Operator-recorded, exact and revocable named Validation uses. No client assertion grants access."""

import json
import os
from contextlib import closing, contextmanager, nullcontext
from datetime import UTC, datetime

from prajna_core.contracts.schema import canonical_json, digest, sha256_text, text
from prajna_core.workspace.setup import owner_workspace_reference

from .named_grant_check import NamedValidationAuthority as NamedValidationAuthority
from .named_grant_check import (
    check_operator_source,
    check_record,
    named_validation_profile,
    requires_current_source,
)
from .observed_store import ObservedStore


def _now():
    return datetime.now(UTC)


def _expiry(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Authorization expiry requires a timezone")
    return parsed.astimezone(UTC)


def _schema(store):
    with closing(store.connect()) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS named_authorizations (
                authorization_id TEXT PRIMARY KEY, candidate_digest TEXT NOT NULL REFERENCES frozen(candidate_digest),
                fingerprint TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS named_attempt_events (
                event_id INTEGER PRIMARY KEY, authorization_id TEXT NOT NULL REFERENCES uses(authorization_id),
                attempt INTEGER NOT NULL, state TEXT NOT NULL, occurred_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS named_revocations (
                authorization_id TEXT PRIMARY KEY REFERENCES named_authorizations(authorization_id),
                revoked_at TEXT NOT NULL
            );
        """)
        for table in ("named_authorizations", "named_revocations", "named_attempt_events"):
            for action in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{action}
                               BEFORE {action} ON {table}
                               BEGIN SELECT RAISE(ABORT, 'Immutable named Validation authorization'); END;""")


def _source_scope(roots, bundle, *, finalize=None):
    """Personal Validation requires the verified current Data lease before the DB transaction."""
    if not requires_current_source(bundle, owner_workspace_reference(roots)):
        return nullcontext()
    from prajna_core.data.etf_personal_dataset import checked_personal_validation_reference

    return checked_personal_validation_reference(roots, bundle["named_reference"], finalize=finalize)


@contextmanager
def _operator_write(roots, store, bundle, checkpoint):
    """Finish a personal write at the final Data check, not after its custody exits."""
    with closing(store.connect()) as db:
        if not requires_current_source(bundle, owner_workspace_reference(roots)):
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
            return

        def finalize():
            checkpoint(db)
            db.execute("PRAGMA busy_timeout=0")
            db.commit()

        try:
            with _source_scope(roots, bundle, finalize=finalize):
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            if db.in_transaction:
                db.rollback()


def grant_named(roots, store, identity, authorization_id, *, approved_by, expires_at, confirm, acknowledge_unknown,
                personal_validation=False):
    if confirm is not True or acknowledge_unknown is not True:
        raise ValueError("Explicit use approval and acknowledgement of unknown historical independence required")
    bundle = store.bundle(identity)
    runtime = bundle["candidate"]["runtime_identity"]
    mode, kind, purpose = named_validation_profile(bundle)
    if (mode == "personal_validation") != personal_validation:
        raise ValueError("Explicit personal Validation mode must match the frozen candidate")
    expires = _expiry(expires_at)
    if expires <= _now():
        raise ValueError("Authorization expiry must be in the future")
    _schema(store)
    fields = {
        "authorization_id": text(authorization_id, "authorization_id"), "candidate_digest": identity,
        "approved_by": text(approved_by, "approved_by"), "expires_at": expires.isoformat(),
        "owner": owner_workspace_reference(roots), "operator_uid": os.geteuid(),
        "reference_digest": digest(bundle["named_reference"]), "data_kind": kind,
        "usage_history": "unknown", "purpose": purpose,
        **({"validation_mode": mode} if personal_validation else {}),
    }
    def checkpoint(_db):
        if (owner_workspace_reference(roots) != fields["owner"]
                or runtime["workspace_ref"] != fields["owner"] or expires <= _now()):
            raise ValueError("Candidate and current operator owner or authorization expiry differ")
        check_operator_source(roots, bundle, fields["owner"])

    with _operator_write(roots, store, bundle, checkpoint) as db:
        checkpoint(db)
        row = db.execute("SELECT payload FROM named_authorizations WHERE authorization_id=?", (authorization_id,)).fetchone()
        if row:
            if db.execute("SELECT 1 FROM named_revocations WHERE authorization_id=?", (authorization_id,)).fetchone():
                raise ValueError("Revoked authorization cannot be reissued")
            record = json.loads(row[0])
            if any(record[key] != value for key, value in fields.items()):
                raise ValueError("Authorization ID is already bound to another scope")
            checkpoint(db)
            return {"status": "authorized", **record}
        record = {**fields, "approved_at": _now().isoformat()}
        db.execute("INSERT INTO named_authorizations VALUES (?,?,?,?)",
                   (authorization_id, identity, digest(record), canonical_json(record)))
        checkpoint(db)
    return {"status": "authorized", **record}


def revoke_named(store, authorization_id):
    _schema(store)
    with closing(store.connect()) as db, db:
        if not db.execute("SELECT 1 FROM named_authorizations WHERE authorization_id=?", (authorization_id,)).fetchone():
            raise ValueError("Unknown named Validation authorization")
        db.execute("INSERT OR IGNORE INTO named_revocations VALUES (?,?)", (authorization_id, _now().isoformat()))
    return {"status": "revoked", "authorization_id": authorization_id}




def check_named_authority(roots, authority, *, reserved=True):
    if type(authority) is not NamedValidationAuthority:
        raise ValueError("Expected a reserved named Validation authority")
    identity = sha256_text(authority.candidate_digest, "named Validation candidate")
    store = ObservedStore(roots.data, read_only=True)
    bundle = store.bundle(identity)
    with _source_scope(roots, bundle), closing(store.connect()) as db, db:
        # One snapshot for grant, revoke, prior-use and report state.
        db.execute("BEGIN")
        check_record(db, roots, authority, bundle, reserved=reserved)
    return bundle


def require_named_authority(roots, authority):
    """Revalidate through the actual immutable operator grant and reserve before revealing scoped dates."""
    bundle = check_named_authority(roots, authority)
    ref = bundle["named_reference"]
    mode, _, _ = named_validation_profile(bundle)
    count = bundle["candidate"]["execution_rules"]["warmup_sessions"]
    prior = ref["warmup"] + ref["development"]
    with closing(ObservedStore(roots.data, read_only=True).connect()) as db:
        raw, = db.execute("SELECT payload FROM named_authorizations WHERE authorization_id=?", (authority.authorization_id,)).fetchone()
    return {
        "reference": ref, "warmup": prior[-count:] if count else [], "validation": ref["validation"],
        "candidate_digest": authority.candidate_digest, "authorization_id": authority.authorization_id,
        "operator": json.loads(raw)["approved_by"], "mode": mode, "data_kind": ref["data_kind"],
    }


def record_attempt(db, authorization_id, attempt, state):
    if state not in {"started", "failed", "interrupted", "completed", "blocked"}:
        raise ValueError("Invalid named Validation attempt state")
    db.execute("INSERT INTO named_attempt_events(authorization_id,attempt,state,occurred_at) VALUES (?,?,?,?)",
               (authorization_id, attempt, state, _now().isoformat()))


def begin_attempt(roots, store, authority, bundle):
    def checkpoint(db):
        check_record(db, roots, authority, bundle, reserved=True)

    with _operator_write(roots, store, bundle, checkpoint) as db:
        checkpoint(db)
        row = db.execute("SELECT attempt,state FROM named_attempt_events WHERE authorization_id=? ORDER BY event_id DESC LIMIT 1",
                         (authority.authorization_id,)).fetchone()
        if row and row[1] == "started":
            record_attempt(db, authority.authorization_id, row[0], "interrupted")
        attempt = row[0] + 1 if row else 1
        record_attempt(db, authority.authorization_id, attempt, "started")
        checkpoint(db)
    return attempt


def record_failure(store, authority, attempt):
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT candidate_digest FROM uses WHERE authorization_id=?", (authority.authorization_id,)).fetchone() != (
                authority.candidate_digest,):
            raise ValueError("Failure attempt has no matching original reservation")
        record_attempt(db, authority.authorization_id, attempt, "failed")
