"""Owner-private synthetic Shadow observation storage, no account authority or B1 imports."""
import fcntl
import json
import os
import stat
from contextlib import contextmanager
from uuid import uuid4

from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.local_evidence import read_local_packet_at
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.workspace.setup import owner_workspace_reference
from prajna_core.workspace.storage import open_existing_directory

_NAMESPACE = "etf-shadow-replay"


def _require_private(fd):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("Expected owner-only independent Shadow Data storage")


def _open_child(parent, name, *, create=False):
    if create:
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent)
        except FileExistsError:
            pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        _require_private(fd)
        if create:
            os.fsync(parent)
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextmanager
def _namespace(roots, *, write=False, namespace=_NAMESPACE):
    validate_market_roots(roots)
    owner = owner_workspace_reference(roots)
    data = open_existing_directory(roots.data)
    try:
        _require_private(data)
        trusted = _open_child(data, "trusted_store")
        try:
            fd = _open_child(trusted, namespace, create=write)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
                def identity(handle):
                    info = os.fstat(handle)
                    return info.st_dev, info.st_ino

                anchor = tuple(identity(handle) for handle in (data, trusted, fd))

                def current():
                    _require_private(fd)
                    # Rebind the held descriptor to the actual configured root,
                    # not merely a still-open, possibly detached directory.
                    actual = open_existing_directory(roots.data)
                    try:
                        actual_trusted = _open_child(actual, "trusted_store")
                        try:
                            actual_store = _open_child(actual_trusted, namespace)
                            try:
                                observed = tuple(identity(handle) for handle in (actual, actual_trusted, actual_store))
                            finally:
                                os.close(actual_store)
                        finally:
                            os.close(actual_trusted)
                    finally:
                        os.close(actual)
                    if observed != anchor or owner_workspace_reference(roots) != owner:
                        raise ValueError("Independent Shadow Data workspace changed")

                current()
                yield fd, owner, current
            finally:
                os.close(fd)
        finally:
            os.close(trusted)
    finally:
        os.close(data)


def _exists(fd, name):
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _read(fd, name):
    try:
        return json.loads(read_local_packet_at(fd, name, "synthetic Shadow observation", private=True))
    except (OSError, ValueError) as exc:
        raise ValueError("Missing or invalid independent Shadow Data object") from exc


def _publish(fd, name, body):
    """Owner lock held; durable atomic publish, never replace an existing object."""
    if _exists(fd, name):
        if _read(fd, name) != body:
            raise ValueError("Conflicting independent Shadow Data object")
        os.fsync(fd)
        return
    temp = ".staging-" + uuid4().hex
    try:
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(handle, "wb") as stream:
            stream.write(canonical_json(body).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        if _exists(fd, name):
            raise ValueError("Independent Shadow Data object appeared during publication")
        os.rename(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        if _exists(fd, temp):
            os.unlink(temp, dir_fd=fd)


def _source_name(key):
    return "source-" + sha256_text(key, "independent Shadow source") + ".json"


def _day_name(key):
    return "day-" + sha256_text(key, "independent Shadow day") + ".json"


def _withdrawal(key):
    return "withdrawn-" + sha256_text(key, "independent Shadow source") + ".json"


def _require_day_object(fd, key):
    """Metadata only: an authorized day's direct, private object still exists."""
    try:
        info = os.stat(_day_name(key), dir_fd=fd, follow_symlinks=False)
    except OSError as exc:
        raise ValueError("Missing independent Shadow day object") from exc
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid() or info.st_nlink != 1):
        raise ValueError("Invalid independent Shadow day object")


def _read_day(fd, key):
    packet = _read(fd, _day_name(key))
    if digest(packet) != key:
        raise ValueError("Synthetic observation day digest changed")
    return packet


# Reuse the original owner-only directory lock, durable publication and
# checked content-addressed read without providing any new grant mechanism.
observation_namespace = _namespace
observation_exists = _exists
read_observation = _read
publish_observation = _publish
source_object_name = _source_name
day_object_name = _day_name
withdrawal_object_name = _withdrawal
require_day_object = _require_day_object
read_day_object = _read_day
