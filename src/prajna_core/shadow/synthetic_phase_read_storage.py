"""One immutable synthetic ledger read implementation, no writer imports."""

import fcntl
import json
import os
import sqlite3
import stat
from contextlib import closing

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.workspace.storage import open_existing_directory

from .ledger_path import shadow_ledger_path
from .ledger_schema import require_forward_drill_schema


def read_drill_authority(db, identity, *, staged=None):
    bound = db.execute("SELECT fingerprint,payload FROM named_account_identity").fetchone()
    if bound != (digest(identity), canonical_json(identity)):
        raise ValueError("Synthetic forward drill identity differs from its actual account")
    row = db.execute("SELECT fingerprint,payload FROM account_approval").fetchone()
    if row is None:
        raise ValueError("Missing account approval")
    approval = json.loads(row[1])
    if row != (digest([identity, approval]), canonical_json(approval)):
        raise ValueError("Synthetic forward drill approval differs from the actual account")
    grant_row = db.execute("SELECT fingerprint,payload FROM named_shadow_grant").fetchone()
    grant = json.loads(grant_row[1]) if grant_row else None
    if grant_row and grant_row != (digest([identity, approval, grant]), canonical_json(grant)):
        raise ValueError("Invalid immutable synthetic forward drill Data grant")
    paused = bool(db.execute("SELECT 1 FROM control WHERE paused=1").fetchone())
    revocation_row = db.execute("SELECT payload FROM named_shadow_grant_revoked").fetchone()
    revocation = json.loads(revocation_row[0]) if revocation_row else None
    revoked = revocation is not None
    dates, head = [], digest(identity)
    seen_staged_day = False
    for date, fingerprint, payload in db.execute("SELECT * FROM sessions ORDER BY day"):
        item = json.loads(payload)
        if item["date"] != date or digest([head, item]) != fingerprint:
            raise ValueError("Invalid synthetic forward economic ledger chain")
        if staged and date == staged["date"]:
            if staged["status"] != "committed" or item != staged["session"]:
                raise ValueError("Unexpected staged synthetic forward session")
            seen_staged_day = True
            continue
        dates.append(date)
        head = fingerprint
    missed, attempts, seen_staged_attempt = False, [], False
    for date, advance_id, fingerprint, payload in db.execute("SELECT * FROM forward_economic_attempts ORDER BY day"):
        attempt = json.loads(payload)
        if (attempt["date"] != date or attempt["advance_id"] != advance_id
                or fingerprint != digest([identity, approval, attempt])):
            raise ValueError("Invalid immutable synthetic forward economic attempt")
        if staged and date == staged["date"]:
            if attempt != staged:
                raise ValueError("Unexpected staged synthetic forward economic attempt")
            seen_staged_attempt = True
            continue
        if missed:
            raise ValueError("Synthetic forward economic attempt after terminal missed day")
        missed = attempt["status"] == "missed"
        attempts.append(attempt)
    if staged and (not seen_staged_attempt or seen_staged_day != (staged["status"] == "committed")):
        raise ValueError("Synthetic forward economic staged records disappeared")
    if dates != [item["date"] for item in attempts if item["status"] == "committed"]:
        raise ValueError("Synthetic forward account sessions differ from immutable economic attempts")
    return {"approval": approval, "paused": paused, "revoked": revoked, "revocation": revocation, "grant": grant,
            "dates": tuple(dates), "head": head, "missed": missed, "attempts": attempts}

def read_synthetic_phase_authority(db, identity):
    if (identity.get("data_kind"), identity.get("mode"), identity.get("scope")) != (
            "synthetic", "forward_drill", "named_synthetic_forward_drill_account_v1"):
        raise ValueError("Expected isolated synthetic phase account")
    current = read_drill_authority(db, identity)
    approval = current["approval"]

    def verified(table, column):
        result = {}
        for key, fingerprint, payload in db.execute(f"SELECT {column},fingerprint,payload FROM {table}"):
            record = json.loads(payload)
            if fingerprint != digest([identity, approval, record]) or payload != canonical_json(record):
                raise ValueError("Synthetic phase record differs from its immutable account binding")
            result[key] = record
        return result

    grants = verified("synthetic_phase_data_grants", "purpose")
    revocations = verified("synthetic_phase_data_revocations", "purpose")
    activations = verified("synthetic_phase_activation", "singleton")
    openings = verified("synthetic_phase_openings", "day")
    closings = verified("synthetic_phase_closings", "day")
    if (set(revocations) - set(grants) or any(record.get("grant", {}).get("purpose") != purpose for purpose, record in grants.items())
            or any(record.get("purpose") != purpose or record.get("grant_digest") != digest(grants[purpose]["grant"])
                   or record.get("actual_forward") is not False for purpose, record in revocations.items())):
        raise ValueError("Synthetic phase Data grant purpose or revocation differs")
    activation = activations.get(1)
    if (openings or closings) and activation is None:
        raise ValueError("Synthetic phase opening lacks immutable activation")
    return {**current, "phase_grants": grants, "phase_revocations": revocations,
            "activation": activation, "openings": openings, "closings": closings,
            "timing_count": db.execute("SELECT count(*) FROM forward_timing_attempts").fetchone()[0]}


def _read_bound_account(data, identity):
    """Read the actual existing private database under an anchored account read lock.

    Share the writer's path, schema and immutable-chain checks; no create,
    repair, callback, active source reader or writer dependency is involved.
    """
    if (identity.get("data_kind"), identity.get("mode"), identity.get("scope")) != (
            "synthetic", "forward_drill", "named_synthetic_forward_drill_account_v1"):
        raise ValueError("Expected an isolated synthetic phase account")
    path = shadow_ledger_path(data, identity, "shadow_named_forward_drills", "authority", create=False,
                              owner=identity["account_id"])
    directory = open_existing_directory(path.parent)
    handle = None
    try:
        fcntl.flock(directory, fcntl.LOCK_SH)
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("Unsafe isolated synthetic phase account directory")
        try:
            handle = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
        except OSError as error:
            raise ValueError("Unknown or unsafe isolated synthetic phase account file") from error
        anchor = os.fstat(handle)

        def inode(item):
            return item.st_dev, item.st_ino

        def private_file(item):
            return stat.S_ISREG(item.st_mode) and item.st_uid == os.geteuid() and item.st_nlink == 1

        def current():
            actual = open_existing_directory(path.parent)
            try:
                observed = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
                if (inode(os.fstat(actual)) != inode(info) or not private_file(anchor) or not private_file(observed)
                        or inode(observed) != inode(anchor) or inode(os.fstat(handle)) != inode(anchor)):
                    raise ValueError("Unsafe isolated synthetic phase account path changed")
                for name in os.listdir(directory):
                    if name.startswith(path.name) and not private_file(os.stat(name, dir_fd=directory, follow_symlinks=False)):
                        raise ValueError("Unsafe isolated synthetic phase account file or journal")
            finally:
                os.close(actual)

        current()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            db.execute("BEGIN")
            current()
            require_forward_drill_schema(db)
            if (db.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                    or db.execute("PRAGMA journal_mode").fetchone() != ("delete",)):
                raise ValueError("Invalid isolated synthetic phase account schema")
            result = read_synthetic_phase_authority(db, identity)
            current()
            return result
    finally:
        if handle is not None:
            os.close(handle)
        os.close(directory)


def read_bound_synthetic_phase_account(data, identity):
    """Current schema only; never modify an existing unsupported account."""
    return _read_bound_account(data, identity)


def read_bound_drill_phase_activated(data, identity):
    """Require current complete schema before reading its phase marker."""
    return _read_bound_account(data, identity).get("activation") is not None
