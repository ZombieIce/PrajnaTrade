"""Private observed store path and immutable candidate read shared by operator seams."""

import json
import os
import sqlite3
import stat
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from prajna_core.contracts.schema import digest, sha256_text


def observed_store_path(data: Path, *, read_only):
    root = data.resolve(strict=True) / "trusted_store"
    if any((parent / ".git").exists() for parent in (root, *root.parents)):
        raise ValueError("Validation records must stay outside Git")
    if not read_only:
        root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if info.st_uid != os.geteuid() or info.st_mode != stat.S_IFDIR | 0o700:
        raise ValueError("Expected a direct private trusted_store; check prajna-setup verify")
    path = root / "observed-validation.sqlite3"
    if any(item.is_symlink() for item in root.glob(path.name + "*")):
        raise ValueError("Unsafe Validation store link")
    if read_only:
        if not path.is_file():
            raise ValueError("Named operator store unavailable")
    return path


def open_observed_store_connection(path, *, read_only):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30) if read_only else sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA recursive_triggers = ON")
    return db


_FROZEN_READ = ContextVar("observed_frozen_read", default=None)


@contextmanager
def frozen_read_scope():
    """Remember one immutable identity and its exact verified SQL values during replay only."""
    verified = []
    token = _FROZEN_READ.set(verified)
    try:
        yield
    finally:
        verified.clear()
        _FROZEN_READ.reset(token)


def read_frozen_bundle(db, identity):
    sha256_text(identity, "candidate_digest")
    row = db.execute("SELECT fingerprint, bundle FROM frozen WHERE candidate_digest = ?", (identity,)).fetchone()
    if row is None:
        raise ValueError("Unknown frozen candidate")
    bundle = json.loads(row[1])
    # Always re-read both columns and return a detached value. Neither a
    # mutable dict nor any grant, use, revocation or source state is shared.
    verified = _FROZEN_READ.get()
    if verified and verified[0] == (identity, row):
        return bundle
    candidate = dict(bundle["candidate"])
    if digest(bundle) != row[0] or candidate.pop("identity") != identity or digest(candidate) != identity:
        raise ValueError("Frozen candidate failed its identity check")
    if verified is not None:
        verified[:] = [(identity, row)]
    return bundle
