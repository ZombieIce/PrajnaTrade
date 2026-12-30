"""Private market object reads shared by capture and version validation."""

import fcntl
import json
import os
import stat
import sys
from hashlib import sha256
from pathlib import Path

from prajna_core.contracts.schema import sha256_text
from prajna_core.workspace.storage import validate_private_directory
from prajna_core.workspace.upgrade import safe_directory


def validate_market_path(data_root: Path) -> None:
    """Path-only guard; operators additionally validate configured workspace roots."""
    data = data_root.absolute()
    reserved = {".prajna", "prajnastrategies", "prajnatrade", ".venv", ".."}
    if any(part.casefold() in reserved for part in data.parts):
        raise ValueError("Expected a direct data root outside workspace metadata and reserved assets")
    lake = data / "market_data"
    safe_directory(lake)
    validate_private_directory(data)
    validate_private_directory(lake)


def validate_market_file(path: Path, *, missing_ok: bool = False) -> None:
    """Same object boundary on publish, read, reuse and storage maintenance."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing_ok:
            return
        raise
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        raise ValueError("Expected a private, unlinked ordinary market file")


def market_lake(data_root: Path, *, create: bool = False) -> Path:
    """Resolve the private daily store before any trusted operator access."""
    from prajna_core.adapters import legacy_v1

    validate_market_path(data_root)
    data = legacy_v1.store_root(data_root, create=create)
    lake = legacy_v1.store_root(data / "market_data", create=create)
    validate_market_file(lake / ".writer.lock", missing_ok=True)
    return lake


def _key(group: str, fingerprint: str) -> str:
    sha256_text(fingerprint, group)
    return f"{group}/{fingerprint[:2]}/{fingerprint}"


class MarketObjectPathError(ValueError):
    """An individual market object's location failed the existing storage guards."""


class MarketObjectIOError(OSError):
    """I/O failed while locating or writing an individual market object."""

    def __init__(self, error: OSError):
        super().__init__(*error.args)
        self.filename = error.filename
        self.filename2 = error.filename2


def _object(lake: Path, key: str) -> Path:
    path = lake / key
    try:
        safe_directory(path.parent)
        validate_market_file(path, missing_ok=True)
    except ValueError as error:
        raise MarketObjectPathError(str(error)) from error
    except OSError as error:
        raise MarketObjectIOError(error) from error
    return path


def file_identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns,
            info.st_uid, info.st_mode, info.st_nlink)


def read_pinned_market_object(lake, group, fingerprint, pin):
    """Compare the opened file itself before accessing a physically bound object."""
    def check(info):
        if file_identity(info) != tuple(pin):
            raise ValueError("Market object physical binding changed")

    target = _object(lake, _key(group, fingerprint))
    descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(descriptor)
        check(info)
        raw = stream.read(info.st_size)
        check(os.fstat(descriptor))
        check(target.lstat())
    if len(raw) != info.st_size or sha256(raw).hexdigest() != fingerprint:
        raise ValueError("Market object digest mismatch")
    return raw


def _checked(lake: Path, group: str, fingerprint: str) -> bytes:
    from prajna_core.adapters import legacy_v1

    target = _object(lake, _key(group, fingerprint))
    return legacy_v1.checked_bytes(target, fingerprint, group)


def _version_header(lake: Path, version_id: str, *, pin=None) -> dict:
    raw = (_checked(lake, "daily_versions", version_id) if pin is None
           else read_pinned_market_object(lake, "daily_versions", version_id, pin))
    manifest = json.loads(raw)
    if (not isinstance(manifest, dict) or manifest.get("scope") != "market_data_version"
            or manifest.get("schema") not in {"cn-daily-v1", "cn-fields-v1"}):
        raise ValueError("Expected a daily market data version")
    return manifest


def read_version_header(data_root: Path, version_id: str) -> dict:
    """Read the immutable manifest without dereferencing any of its objects."""
    return _version_header(market_lake(data_root), version_id)


def read_daily_version_header(data_root: Path, version_id: str, *, pin=None) -> dict:
    """Read only daily metadata for authorization; never read a bound payload."""
    manifest = (_version_header(market_lake(data_root), version_id, pin=pin) if pin is not None
                else read_version_header(data_root, version_id))
    if manifest["schema"] != "cn-daily-v1" or {"share_approval_id", "share_directory_version"} & manifest.keys():
        raise ValueError("Expected a daily market data version")
    return manifest


def archived_pack(data_root: Path, package_sha256: str) -> bytes | None:
    from prajna_core.adapters import legacy_v1

    lake = market_lake(data_root, create=True)
    path = _object(lake, _key("daily_sources", package_sha256))
    return legacy_v1.checked_bytes(path, package_sha256, "pack source") if path.exists() else None


def read_pack_receipt(data_root: Path, receipt_id: str, *, pin=None) -> dict:
    lake = market_lake(data_root)
    raw = (_checked(lake, "pack_receipts", receipt_id) if pin is None
           else read_pinned_market_object(lake, "pack_receipts", receipt_id, pin))
    return json.loads(raw)


market_object = _object
market_key = _key
read_market_object = _checked
version_header_at = _version_header


def disable_readahead(fd):
    if sys.platform == "darwin":
        # Darwin sys/fcntl.h defines F_RDAHEAD even when Python omits it.
        fcntl.fcntl(fd, getattr(fcntl, "F_RDAHEAD", 45), 0)
    elif hasattr(os, "posix_fadvise"):
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
    else:
        raise ValueError("Cannot disable object read-ahead")


def direct_identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PermissionError("Expected a direct local file")
    return file_identity(info)
