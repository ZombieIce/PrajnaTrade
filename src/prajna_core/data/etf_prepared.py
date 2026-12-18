"""Exact, private Discovery values; the prepared packet confers no authority."""

import json
import os
import stat
from hashlib import sha256

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE
from prajna_core.data.etf_research_grants import ResearchBuildError
from prajna_core.data.etf_threshold_reports import seal_trial
from prajna_core.workspace.setup import owner_workspace_reference
from prajna_core.workspace.storage import open_existing_directory, validate_private_directory
from prajna_core.workspace.upgrade import safe_directory

_SCHEMA = "native_etf_prepared_values_v1"
# Bound the optional retained sidecar below the generic sealed-packet limit.
_MAX_VALUES_BYTES = 8 * 1024 * 1024
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _may_retain(access):
    """An exact live research grant is necessary, not proof of retention by itself."""
    grant = access.grant
    if grant["purpose"] != "historical_discovery" or not access.headers:
        return False
    expected = {
        ("synthetic", "fixture-v1"): "synthetic-baostock-sdk",
        ("real", PERSONAL_ARCHIVE): "baostock-public-daily",
    }
    reference = grant["archive_reference"]
    data_kind = grant["data_kind"]
    source = expected.get((data_kind, reference))
    return source is not None and all(
        h["data_kind"] == data_kind and h["source"] == source
        and h["license"] == {"reference": reference, "scope": "private_research_and_archive"}
        for h in access.headers.values()
    )


def _restore(raw, facts):
    if (type(raw) is not dict or raw.keys() != {"values"} or type(raw["values"]) is not list
            or len(raw["values"]) != len(facts)):
        raise ResearchBuildError("Prepared ETF values do not match current Discovery coverage")
    observations = []
    for value, fact in zip(raw["values"], facts, strict=True):
        if (value is None or type(value) not in (str, int, float, bool)
                or digest({"value": value, "unit": fact["unit"]}) != fact["value_sha256"]):
            raise ResearchBuildError("Prepared ETF value does not match its verified source evidence")
        observations.append({**fact, "value": value})
    return observations


def _identity(info):
    return info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink


def _binding(fd, name, *, parent=None, directory=False):
    observed = os.fstat(fd)
    named = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if (_identity(observed) != _identity(named) or observed.st_uid != os.geteuid()
            or (directory and (not stat.S_ISDIR(observed.st_mode) or stat.S_IMODE(observed.st_mode) != 0o700))
            or (not directory and (not stat.S_ISREG(observed.st_mode) or observed.st_nlink != 1
                                   or stat.S_IMODE(observed.st_mode) != 0o600))):
        raise ResearchBuildError("Prepared ETF evidence is not directly owner bound")


def _packet(fd, name, limit, before_bytes):
    with os.fdopen(os.open(name, _FILE, dir_fd=fd), "rb") as stream:
        before_bytes()
        _binding(stream.fileno(), name, parent=fd)
        raw = stream.read(limit + 1)
        _binding(stream.fileno(), name, parent=fd)
        if len(raw) > limit:
            raise ResearchBuildError("Prepared ETF packet exceeds its bound")
        return raw


def _open(marker, path, exact, checkpoint):
    checkpoint()
    cycle = open_existing_directory(path.parent)
    try:
        def cycle_live():
            checkpoint()
            _binding(cycle, path.parent, directory=True)

        commit = json.loads(_packet(cycle, marker.name, 16384, cycle_live))
        if (type(commit) is not dict or commit.keys() != {"binding", "checksum"}
                or commit["binding"] != exact):
            raise ResearchBuildError("Prepared ETF readiness differs from its current scope")
        prepared = os.open(path.name, _FILE | os.O_DIRECTORY, dir_fd=cycle)
        try:
            def before_read():
                cycle_live()
                _binding(prepared, path.name, parent=cycle, directory=True)

            pin = json.loads(_packet(prepared, "authority.json", 16384, before_read))
            if pin != {"schema": _SCHEMA, "binding": exact, "checksum": commit["checksum"], "name": path.name}:
                raise ResearchBuildError("Prepared ETF authority does not match its readiness record")
            raw = _packet(prepared, "comparison.json", _MAX_VALUES_BYTES, before_read)
            if sha256(raw).hexdigest() != commit["checksum"]:
                raise ResearchBuildError("Prepared ETF bytes differ from their readiness record")
            before_read()
        finally:
            os.close(prepared)
    finally:
        os.close(cycle)
    packet = json.loads(raw)
    if raw != (canonical_json(packet) + "\n").encode("ascii"):
        raise ResearchBuildError("Prepared ETF values are not a canonical record")
    return packet


def _seal_ready(marker, exact, raw, checkpoint):
    """Publish the completed payload witness atomically, without replacement."""
    parent = open_existing_directory(marker.parent)
    staged = f".pending-ready-{os.urandom(16).hex()}"
    try:
        _binding(parent, marker.parent, directory=True)
        with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                              0o600, dir_fd=parent), "wb") as output:
            try:
                output.write(canonical_json({"binding": exact, "checksum": sha256(raw).hexdigest()}).encode("ascii"))
                output.flush()
                os.fsync(output.fileno())
                checkpoint()
                _binding(parent, marker.parent, directory=True)
                _binding(output.fileno(), staged, parent=parent)
                os.link(staged, marker.name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                if _identity(os.fstat(output.fileno())) != _identity(
                    os.stat(marker.name, dir_fd=parent, follow_symlinks=False)
                ):
                    raise ResearchBuildError("Prepared ETF readiness changed during publication")
            finally:
                os.unlink(staged, dir_fd=parent)
        os.fsync(parent)
    finally:
        os.close(parent)


def observations(access, projection, admitted, objects, events):
    """Caller still holds the original freeze/grant locks and verified metadata.

    On an exact hit we authenticate only Development plus authorized warmup values
    from this packet, not the current health of originals on disk. The current
    license, owner, scope and source evidence continue to gate every reuse.
    """
    def acquire():
        return sorted(access.materialize(objects), key=lambda item: (item["session"], item["symbol"], item["field"]))

    if not _may_retain(access):
        return acquire()

    access.checkpoint()
    facts = sorted(admitted, key=lambda item: (item["session"], item["symbol"], item["field"]))
    exact = {
        "owner": owner_workspace_reference(access.roots),
        "grant": access.key,
        "projection": digest(projection),
        "evidence": digest(facts),
        "events": digest(events),
    }
    metadata = access.roots.state_path.parent
    prepared = metadata / "etf-prepared"
    parent = prepared / projection["cycle_id"]
    path = parent / digest(exact)
    marker = path.with_suffix(".ready")
    safe_directory(parent)
    for directory in (metadata, prepared, parent):
        validate_private_directory(directory)
    if marker.is_symlink() or marker.exists() or path.is_symlink() or path.exists():
        values = _restore(_open(marker, path, exact, access.checkpoint), facts)
        access.checkpoint()
        return values

    acquired = acquire()
    packet = {"values": [item["value"] for item in acquired]}
    raw = (canonical_json(packet) + "\n").encode("ascii")
    if len(raw) <= _MAX_VALUES_BYTES:
        # Check correspondence independently of writer order, before sealing.
        if _restore(packet, facts) != acquired:
            raise ResearchBuildError("Prepared ETF values do not match the live projection")
        seal_trial(path, packet, exact, access.checkpoint, schema=_SCHEMA)
        _seal_ready(marker, exact, raw, access.checkpoint)
    return acquired
