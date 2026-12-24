"""Independent private synthetic-observation custody; no Validation data grant.

Source preparation is not a grant. Only the current operator-recorded Shadow
authorization and account state can open these independently observed packets.
No market-data or ordinary Discovery reader is invoked by this module.
"""

import fcntl
import json
import os
import stat
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.etf_shadow_fixture import (
    fixture_day_refs_digest,
    fixture_metadata,
    fixture_packet,
    verify_fixture_day,
)
from prajna_core.data.etf_shadow_replay_scope import replay_prefix
from prajna_core.data.local_evidence import read_local_packet_at
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.workspace.setup import owner_workspace_reference
from prajna_core.workspace.storage import open_existing_directory

_PURPOSE = "historical_shadow_replay"
_NAMESPACE = "etf-shadow-replay"


def _account_state(roots, release_id, candidate_id, account_id):
    try:
        from prajna_core.shadow.named_account_state import verified_named_account_state
    except ImportError as exc:
        raise ValueError("No independent current named Shadow account verifier") from exc
    return verified_named_account_state(roots, release_id, candidate_id, "replay", account_id=account_id)


def _data_grant(roots, release_id, candidate_id, account_id, data_authorization_id):
    try:
        from prajna_core.shadow.named_data_grant_check import require_named_shadow_data_grant
    except ImportError as exc:
        raise ValueError("No independent named Shadow Data grant verifier") from exc
    return require_named_shadow_data_grant(roots, release_id, candidate_id, "replay",
                                           account_id=account_id, data_authorization_id=data_authorization_id)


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
def _namespace(roots, *, write=False):
    validate_market_roots(roots)
    owner = owner_workspace_reference(roots)
    data = open_existing_directory(roots.data)
    try:
        _require_private(data)
        trusted = _open_child(data, "trusted_store")
        try:
            fd = _open_child(trusted, _NAMESPACE, create=write)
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
                            actual_store = _open_child(actual_trusted, _NAMESPACE)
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


def _identity_binding(state, owner):
    identity, approval, _, _ = state
    if (identity["data_kind"] != "synthetic" or identity["mode"] != "replay"
            or approval["purpose"] != "synthetic_cash_account_replay_only"):
        raise ValueError("Independent Shadow data requires a separately approved synthetic replay account")
    return {
        **{key: identity[key] for key in ("account_id", "release_id", "candidate_digest", "validation_receipt_id")},
        "account_approval_id": approval["id"], "account_identity_digest": digest(identity),
        "account_approval_digest": digest(approval), "workspace_ref": owner, "owner_uid": os.geteuid(),
    }


def _source_manifest(fd, key, owner, state=None, *, allow_withdrawn=False):
    if not allow_withdrawn and _exists(fd, _withdrawal(key)):
        raise ValueError("Independent synthetic Shadow observation source withdrawn")
    body = _read(fd, _source_name(key))
    if (digest(body) != key or set(body) != {"scope", "binding", "metadata", "day_refs"}
            or body["scope"] != "named_shadow_replay_source_v1"
            or body["binding"]["workspace_ref"] != owner or body["binding"]["owner_uid"] != os.geteuid()
            or body["metadata"] != fixture_metadata(body["metadata"]["recipe"])
            or set(body["day_refs"]) != set(body["metadata"]["calendar"])):
        raise ValueError("Independent Shadow source digest, owner or declared observation window changed")
    if state is not None and body["binding"] != _identity_binding(state, owner):
        raise ValueError("Independent Shadow source belongs to another approved account")
    if digest(body["day_refs"]) != fixture_day_refs_digest(body["metadata"]["recipe"]):
        raise ValueError("Independent Shadow observation references differ from the fixed synthetic fixture")
    for day_ref in body["day_refs"].values():
        sha256_text(day_ref, "independent Shadow observation day")
    os.fsync(fd)
    return body


def _source_reference(source, key, state):
    metadata, binding = source["metadata"], source["binding"]
    # This metadata-only verifier refuses incompatible parent windows, not
    # merely mismatched price payloads. No original Validation object is read.
    replay_prefix(metadata, state[0], state[2])
    return {
        "scope": "named_shadow_replay_source_reference_v1", "purpose": _PURPOSE,
        "data_kind": "synthetic", "mode": "replay", "source_digest": key,
        "source_metadata_digest": digest(metadata), "warmup_sessions": state[0]["warmup_sessions"],
        "calendar": list(metadata["calendar"]), "symbols": list(metadata["symbols"]),
        **{k: binding[k] for k in ("account_id", "account_approval_id", "release_id", "candidate_digest",
                                  "validation_receipt_id", "workspace_ref", "owner_uid")},
    }


def prepare_shadow_replay_fixture(roots, release_id, candidate_id, *, account_id, recipe, confirm):
    """Operator's explicit fixed synthetic source preparation. Does not authorize reading."""
    if confirm is not True:
        raise ValueError("Explicit synthetic Shadow source preparation requires confirm")
    metadata = fixture_metadata(recipe)
    state = deepcopy(_account_state(roots, release_id, candidate_id, account_id))
    replay_prefix(metadata, state[0], state[2])
    with _namespace(roots, write=True) as (fd, owner, current):
        binding = _identity_binding(state, owner)
        refs = {}
        for day in metadata["calendar"]:
            current()
            packet = fixture_packet(recipe, day)
            key = digest(packet)
            # Verify the recorded evidence even for missing/late cases. A HOLD
            # day is retained as an observation, never a successful price day.
            verify_fixture_day(metadata, day, packet, key)
            _publish(fd, _day_name(key), packet)
            refs[day] = key
        if _account_state(roots, release_id, candidate_id, account_id) != state:
            raise ValueError("Named Shadow account changed during source preparation")
        current()
        if digest(refs) != fixture_day_refs_digest(recipe):
            raise ValueError("Prepared Shadow observation references differ from the fixed synthetic fixture")
        source = {"scope": "named_shadow_replay_source_v1", "binding": binding, "metadata": metadata, "day_refs": refs}
        key = digest(source)
        if _exists(fd, _withdrawal(key)):
            raise ValueError("Withdrawn Shadow observation source cannot be republished")
        _publish(fd, _source_name(key), source)
        return _source_reference(source, key, state)


def inspect_shadow_replay_source(roots, release_id, candidate_id, *, account_id, source_digest):
    """The independent grant issuer's metadata-only source reference; no day objects."""
    state = deepcopy(_account_state(roots, release_id, candidate_id, account_id))
    with _namespace(roots) as (fd, owner, current):
        source = _source_manifest(fd, source_digest, owner, state)
        if _account_state(roots, release_id, candidate_id, account_id) != state:
            raise ValueError("Named Shadow account changed during source inspection")
        current()
        return _source_reference(source, source_digest, state)


def withdraw_shadow_replay_source(roots, source_digest, *, confirm):
    """Explicit Data owner withdrawal; never remove prior receipts or account records."""
    if confirm is not True:
        raise ValueError("Explicit synthetic Shadow source withdrawal requires confirm")
    with _namespace(roots, write=True) as (fd, owner, current):
        _source_manifest(fd, source_digest, owner, allow_withdrawn=True)
        if _exists(fd, _withdrawal(source_digest)):
            return {"status": "withdrawn", "source_digest": source_digest}
        current()
        _publish(fd, _withdrawal(source_digest), {"source_digest": source_digest, "owner": owner,
                                                 "withdrawn_at": datetime.now(UTC).isoformat()})
    return {"status": "withdrawn", "source_digest": source_digest}


def _check_grant(grant, reference, authorization_id):
    expected = {k: v for k, v in reference.items() if k not in ("scope", "symbols")}
    expected.update(scope="named_shadow_replay_data_grant_v1", data_authorization_id=authorization_id)
    if (set(grant) != set(expected) | {"approved_by", "approved_at", "expires_at"}
            or any(grant.get(key) != value for key, value in expected.items())):
        raise ValueError("Independent Shadow data authorization differs from the source and account")
    approved, expires = (datetime.fromisoformat(grant[k]) for k in ("approved_at", "expires_at"))
    if (approved.utcoffset() is None or expires.utcoffset() is None
            or not approved <= datetime.now(UTC) < expires):
        raise ValueError("Independent Shadow data approval expired or invalid")


def _projection(metadata, source, warmup, days, *rows):
    return {
        "scope": "native_etf_shadow_replay_projection_v1", "status": "completed", "purpose": _PURPOSE,
        "data_kind": "synthetic", "clock": metadata["clock"], "selection": {
            "symbols": metadata["symbols"], "fields": metadata["fields"]},
        "warmup": warmup, "dev_calendar": days, "observations": [cell for row in rows for cell in row["observations"]],
        "gaps": [gap for row in rows for gap in row["gaps"]], "share_events": [],
        "source_digest": source, "formal_validation_eligible": False, "shadow_eligible": False,
    }


@contextmanager
def read_personal_shadow_projection(roots, release_id, candidate_id, *, account_id, data_authorization_id):
    """Only current independently approved account, source and exact next-day replay prefix.

    The authority owner must call the returned full checkpoint immediately
    before atomic ledger publication. Only the in-memory calculation can use
    checkpoint.check_current() (current rights and presence, no day bodies). This private source lease serializes with
    Data withdrawal. It neither consumes nor accesses a Validation data grant.
    """
    state = deepcopy(_account_state(roots, release_id, candidate_id, account_id))
    grant = deepcopy(_data_grant(roots, release_id, candidate_id, account_id, data_authorization_id))
    key = sha256_text(grant["source_digest"], "independent Shadow source")
    with _namespace(roots) as (fd, owner, current):
        source = _source_manifest(fd, key, owner, state)
        reference = _source_reference(source, key, state)
        _check_grant(grant, reference, data_authorization_id)
        warmup, days = replay_prefix(source["metadata"], state[0], state[2])
        live, seen = [True], []

        def scope_checkpoint():
            if not live:
                raise ValueError("Independent Shadow Data read context is closed")
            current()
            if (_account_state(roots, release_id, candidate_id, account_id) != state
                    or _data_grant(roots, release_id, candidate_id, account_id, data_authorization_id) != grant):
                raise ValueError("Named Shadow account or data approval changed")
            _check_grant(grant, reference, data_authorization_id)
            if _source_manifest(fd, key, owner, state) != source:
                raise ValueError("Independent Shadow source changed")

        def check_current():
            # Calculation consumes an already materialized, digest-verified
            # in-memory prefix. Do not repeatedly open its day packet bodies.
            scope_checkpoint()
            for day in seen:
                _require_day_object(fd, source["day_refs"][day])
            scope_checkpoint()

        def checkpoint():
            # Required at publication: re-verify every used day body, not
            # merely the continued presence of its content-addressed file.
            scope_checkpoint()
            for day in seen:
                scope_checkpoint()
                _read_day(fd, source["day_refs"][day])
                scope_checkpoint()

        checkpoint.check_current = check_current
        rows = []
        for day in [*warmup, *days]:
            scope_checkpoint()
            day_ref = source["day_refs"][day]
            packet = _read_day(fd, day_ref)
            row = verify_fixture_day(source["metadata"], day, packet, day_ref)
            scope_checkpoint()
            if row["status"] != "ready":
                raise ValueError("Independent Shadow observations not ready: " + ", ".join(row["reasons"]))
            rows.append(row)
            seen.append(day)
        projection = _projection(source["metadata"], key, warmup, days, *rows)
        timing = {row["date"]: {"cutoff": row["cutoff"], "job_at": row["job_at"], "data_mode": row["data_mode"],
                               "actual_forward": row["actual_forward"], "input_status": row["timing"],
                               "receipt_digest": source["day_refs"][row["date"]]} for row in rows}
        descriptor = {
            "scope": "named_shadow_replay_authority_v1", "purpose": _PURPOSE, "data_kind": "synthetic", "mode": "replay",
            **{k: grant[k] for k in ("data_authorization_id", "account_approval_id", "account_id", "release_id",
                                    "candidate_digest", "validation_receipt_id", "source_digest")},
            "projection_digest": digest(projection), "prior_head": state[3], "sessions": days,
            "session_refs": {day: source["day_refs"][day] for day in seen}, "timing": timing,
        }
        try:
            scope_checkpoint()
            # Independent copies, never a handle or original packet. The
            # caller owns ledger staging and its final pre-commit checkpoint.
            yield deepcopy(projection), checkpoint, deepcopy(descriptor)
        finally:
            live.clear()
