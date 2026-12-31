"""Physical column access primitives shared by market readers."""

import fcntl
import os
import sys

PRICE_FIELDS = ("etf_open", "etf_close", "suspended")


def disable_readahead(fd):
    if sys.platform == "darwin":
        # Darwin sys/fcntl.h defines F_RDAHEAD even when Python omits it.
        fcntl.fcntl(fd, getattr(fcntl, "F_RDAHEAD", 45), 0)
    elif hasattr(os, "posix_fadvise"):
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
    else:
        raise ValueError("Cannot disable object read-ahead")
