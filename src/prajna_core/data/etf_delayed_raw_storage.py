"""Raw Data-only bounded, exclusive physical storage; no source or account authority."""
import json
import os
import stat
from uuid import uuid4

from prajna_core.contracts.schema import canonical_json
from prajna_core.data.etf_shadow_observation_store import observation_exists

_LIMIT = 32 * 1024 * 1024

def file_pin(info, *, links=1):
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid()
            or info.st_nlink != links or not 0 < info.st_size <= _LIMIT):
        raise ValueError('Unsafe independent raw Data object')
    return (info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns, info.st_uid, info.st_mode, info.st_nlink)


def named_pin(fd, name, *, links=1):
    try:
        return file_pin(os.stat(name, dir_fd=fd, follow_symlinks=False), links=links)
    except OSError:
        raise ValueError('Missing independent raw Data object') from None

def same_inode(fd, name, opened):
    try:
        physical = os.stat(name, dir_fd=fd, follow_symlinks=False)
        own = os.fstat(opened)
        return (physical.st_dev, physical.st_ino) == (own.st_dev, own.st_ino)
    except OSError:
        return False


def publish_exclusive(fd, name, raw, checkpoint):
    """Keep write FD until final physical name verifies; never replace any preexisting object."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= _LIMIT:
        raise ValueError('Invalid independent raw Data byte count')
    if observation_exists(fd, name):
        raise ValueError('Unbound existing raw Data object; do not read or overwrite')
    temp = '.staging-'+uuid4().hex
    opened = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(opened, 'wb', closefd=False) as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        initial = file_pin(os.fstat(opened))
        if named_pin(fd, temp) != initial:
            raise ValueError('Independent raw Data staging inode changed')
        checkpoint()
        try:
            os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        except FileExistsError:
            raise ValueError('Independent raw Data publication conflicts; no overwrite') from None
        # The link changes ctime and nlink, but not raw contents or inode.
        linked = file_pin(os.fstat(opened), links=2)
        if (linked[:3] != initial[:3] or linked[4:7] != initial[4:7]
                or named_pin(fd, temp, links=2) != linked or named_pin(fd, name, links=2) != linked):
            raise ValueError('Independent raw Data linked publication inode differs')
        os.unlink(temp, dir_fd=fd)
        os.fsync(fd)
        final = file_pin(os.fstat(opened))
        if final[:3] != initial[:3] or final[4:8] != initial[4:8] or named_pin(fd, name) != final:
            raise ValueError('Independent raw Data final publication inode differs')
        checkpoint()
        if file_pin(os.fstat(opened)) != final or named_pin(fd, name) != final:
            raise ValueError('Independent raw Data final publication pin changed')
        return final
    finally:
        # Do not delete a foreign file substituted at either path.
        if same_inode(fd, temp, opened):
            os.unlink(temp, dir_fd=fd)
        os.close(opened)


def read_named(fd, name, expected, checkpoint):
    checkpoint()
    if named_pin(fd, name) != expected:
        raise ValueError('Raw Data physical publication pin differs before body')
    try:
        opened = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except OSError:
        raise ValueError('Missing or unsafe independent raw Data object') from None
    try:
        if file_pin(os.fstat(opened)) != expected:
            raise ValueError('Raw Data descriptor differs before body')
        size = expected[2]
        chunks = bytearray()
        while len(chunks) < size:
            chunk = os.read(opened, min(65536, size-len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
        raw = bytes(chunks)
        if len(raw) != size or file_pin(os.fstat(opened)) != expected or named_pin(fd, name) != expected:
            raise ValueError('Independent raw Data original bytes or identity changed')
        checkpoint()
        return raw
    finally:
        os.close(opened)


def read_meta(fd, name):
    raw = read_named(fd, name, named_pin(fd, name), lambda: None)
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ValueError('Invalid independent raw Data metadata') from None
    if not isinstance(body, dict) or raw != canonical_json(body).encode('ascii'):
        raise ValueError('Independent raw Data metadata is not canonical')
    return body


def publish_meta(fd, name, body, checkpoint):
    checkpoint()
    raw = canonical_json(body).encode('ascii')
    if observation_exists(fd, name):
        if read_meta(fd, name) != body:
            raise ValueError('Conflicting independent raw Data metadata; no overwrite')
        return
    pin = publish_exclusive(fd, name, raw, checkpoint)
    if read_named(fd, name, pin, checkpoint) != raw:
        raise ValueError('Independent raw Data metadata same-content readback differs')
