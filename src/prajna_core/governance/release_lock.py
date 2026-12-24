"""Owner-scoped advisory revocation lock without creating a read-side file."""

import fcntl
import os
import stat
from contextlib import contextmanager


@contextmanager
def named_release_guard(directory, *, exclusive=False):
    """Serialize normal release revocation against short source/consumer leases."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode != stat.S_IFDIR | 0o700:
            raise ValueError("Expected the current private owner-managed governance directory")
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)
