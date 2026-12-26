"""Bounded, durable publication of immutable private ETF income objects."""

import fcntl
import json
import os
import re
import stat
from contextlib import contextmanager
from uuid import uuid4

from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.local_evidence import read_local_packet_at
from prajna_core.workspace.storage import open_existing_directory


class IncomeScopeError(ValueError):
    """Operator-safe diagnostic; never disclose another scope or its files."""


class IncompletePublication(ValueError):
    """Crash before an exclusive ready witness; not a published or selectable version."""


def _require_private(fd):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("Expected owner-only PrajnaData trusted storage; check prajna-setup verify")


def _private_child(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        _require_private(fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _mkdir(parent, name):
    try:
        os.mkdir(name, mode=0o700, dir_fd=parent)
    except FileExistsError:
        pass


@contextmanager
def _directory(roots, scope, *, create=False):
    """Pin trusted_store and its private descendants, including the final publication parent."""
    fd = open_existing_directory(roots.data)
    try:
        _require_private(fd)
        for name in ("trusted_store", "etf-income-research", digest(scope)):
            if create and name != "trusted_store":
                _mkdir(fd, name)
            child = _private_child(fd, name)
            try:
                if create:
                    # Ensure each child entry is durable under the actual parent.
                    # Retry must repeat the barrier even if the entry now exists.
                    os.fsync(fd)
            except BaseException:
                os.close(child)
                raise
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _snapshot_lock(parent, *, write=False):
    # As with the workspace state lock, serialize on the already validated
    # directory inode. No separately created lock file can race first intake.
    fcntl.flock(parent, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
    try:
        yield
    finally:
        fcntl.flock(parent, fcntl.LOCK_UN)


def _ready_snapshot(slot):
    markers = [name for name in os.listdir(slot) if name.startswith(".ready-")]
    if not markers:
        return None
    if len(markers) != 1 or not re.fullmatch(r"\.ready-[a-f0-9]{32}", markers[0]):
        raise ValueError("Invalid ETF income snapshot readiness")
    ready = _private_child(slot, markers[0])
    try:
        if os.listdir(ready):
            raise ValueError("Invalid ETF income snapshot readiness")
    finally:
        os.close(ready)
    generation = _private_child(slot, ".generation-" + markers[0].removeprefix(".ready-"))
    try:
        return read_local_packet_at(generation, "snapshot.json", "ETF research income", private=True)
    finally:
        os.close(generation)


def _publish_snapshot(parent, key, snapshot):
    """Write an unlinked generation, then atomically publish an exclusive ready witness."""
    _mkdir(parent, key)
    slot = _private_child(parent, key)
    try:
        os.fsync(parent)
        existing = _ready_snapshot(slot)
        if existing is None:
            generation_id = uuid4().hex
            name = ".generation-" + generation_id
            os.mkdir(name, mode=0o700, dir_fd=slot)
            generation = _private_child(slot, name)
            try:
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                fd = os.open("snapshot.json", flags, 0o600, dir_fd=generation)
                with os.fdopen(fd, "wb") as f:
                    f.write(snapshot)
                    f.flush()
                    os.fsync(f.fileno())
                os.fsync(generation)
            finally:
                os.close(generation)
            os.fsync(slot)
            # The immutable slot is reserved by digest. Its scoped lock
            # serializes cooperative writers. Without a ready witness, a
            # stopped generation is invisible; a retry may publish a new one.
            os.mkdir(".ready-" + generation_id, mode=0o700, dir_fd=slot)
            existing = _ready_snapshot(slot)
        os.fsync(slot)
        if existing != snapshot:
            raise ValueError("Conflicting income evidence snapshot")
    finally:
        os.close(slot)


def _read_snapshot(parent, version):
    slot = _private_child(parent, version)
    try:
        ready = _ready_snapshot(slot)
        if ready is None:
            raise IncompletePublication("ETF income snapshot publication not complete")
        try:
            # A previous writer can stop after creating the witness but
            # before its final sync. A reader must finish that barrier on the
            # same directory inode before exposing the immutable version.
            os.fsync(slot)
        except OSError:
            raise ValueError("ETF income snapshot readiness could not be synchronized") from None
        return json.loads(ready)
    finally:
        os.close(slot)


class _Store:
    def __init__(self, fd, writable):
        self.fd, self.writable = fd, writable

    def publish(self, body):
        if not self.writable:
            raise IncomeScopeError("Read-only ETF income store")
        key = digest(body)
        _publish_snapshot(self.fd, key, canonical_json(body).encode("ascii"))
        return key

    def read(self, key):
        body = _read_snapshot(self.fd, sha256_text(key, "income object"))
        if digest(body) != key:
            raise IncomeScopeError("Prepared ETF income object changed; cannot verify private evidence")
        return body

    def versions(self):
        """Iterate only committed manifests under this locked private scope."""
        for key in sorted(os.listdir(self.fd)):
            try:
                body = self.read(key)
            except IncompletePublication:
                continue  # The same bytes may be safely republished at this key.
            yield key, body


@contextmanager
def income_store(roots, scope, *, write=False):
    """Hold the verified directory and its inter-process lock for the entire capability lifetime."""
    with _directory(roots, scope, create=write) as directory, _snapshot_lock(directory, write=write):
        yield _Store(directory, write)
