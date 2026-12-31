"""Immutable objects shared by the terms reader and snapshot backup."""

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from prajna_core.contracts.schema import digest
from prajna_core.data.daily_parquet import file_digest, require_object


def term_digest(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("Missing cash evidence")
    return value


def folder_path(lake):
    return lake.data / "main" / "stock_terms_objects"


def store_term(lake, data, suffix, inspect):
    from hashlib import sha256

    sha = sha256(data).hexdigest()
    target = folder_path(lake) / (sha + suffix)
    with TemporaryDirectory(dir=lake.root) as tmp:
        incoming = Path(tmp) / "payload"
        incoming.write_bytes(data)
        _, index = lake.store_object(target, incoming, len(data), sha, inspect)
    return sha, index


def checked_index(key, raw):
    info = json.loads(raw)
    if digest(info) != key:
        raise ValueError("Changed stock terms index")
    return info


def audit(lake, c, permit):
    """Append-only index includes all superseded sets. Require current access on both copies."""
    folder = folder_path(lake)
    if "stock_terms" not in {r[0] for r in c.execute("show tables").fetchall()}:
        return folder, set(), set()
    files = {}
    rights = set()
    for key, raw in c.execute("select id,metadata from stock_terms").fetchall():
        info = checked_index(key, raw)
        for s, token in info["coverage"].items():
            rights.add(("cash-coverage", s, token))
        for h, fields in info["entries"].items():
            rights.add(("issuer_announcement", fields[0], fields[-2]))
            files[term_digest(h)] = (".json", fields[-1])
        for s, (h, n, *_) in info["bands"].items():
            rights.add(("price_limits", s, info["evidence"]))
            files[term_digest(h)] = (".parquet", n)

    def verify():
        if permit is None or not all(permit(*r) is True for r in rights):
            raise PermissionError("Stock terms access revoked")

    verify()
    for h, (suffix, size) in files.items():
        path = folder / (h + suffix)
        require_object(path, size)
        if file_digest(path) != h:
            raise ValueError("Changed stock term object")
    verify()
    return folder, set(files), rights
