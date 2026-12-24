"""Physical private ledger path shared by reader and writer."""

import os
import stat


def shadow_ledger_path(data, identity, namespace, key, *, create=True, owner=None):
    directory = data.resolve(strict=True)
    for name in (namespace, owner or identity["strategy_id"], key, identity["mode"]):
        if not name or "/" in name or name in (".", ".."):
            raise ValueError("Invalid Shadow ledger identity")
        directory /= name
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        elif not directory.exists():
            raise ValueError("Unknown named account")
        info = directory.lstat()
        if info.st_uid != os.geteuid() or info.st_mode != stat.S_IFDIR | 0o700:
            raise ValueError("Expected private Shadow directory; check prajna-setup verify")
    path = directory / "shadow.sqlite"
    if any(not item.is_file() or item.is_symlink() or item.stat().st_nlink != 1
           for item in directory.glob("shadow.sqlite*")):
        raise ValueError("Unsafe Shadow ledger file")

    return path
