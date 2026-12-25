"""Independent private synthetic-observation custody; no Validation data grant.

Source preparation is not a grant. Only the current operator-recorded Shadow
authorization and account state can open these independently observed packets.
No market-data or ordinary Discovery reader is invoked by this module.
"""

import os
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.etf_shadow_fixture import (
    fixture_day_refs_digest,
    fixture_metadata,
    fixture_packet,
    verify_fixture_day,
)
from prajna_core.data.etf_shadow_forward_fixture import (
    decode_forward_drill_fixture_packet as _forward_row,
)
from prajna_core.data.etf_shadow_observation_store import day_object_name as _day_name
from prajna_core.data.etf_shadow_observation_store import observation_exists as _exists
from prajna_core.data.etf_shadow_observation_store import observation_namespace as _namespace
from prajna_core.data.etf_shadow_observation_store import publish_observation as _publish
from prajna_core.data.etf_shadow_observation_store import read_day_object as _read_day
from prajna_core.data.etf_shadow_observation_store import read_observation as _read
from prajna_core.data.etf_shadow_observation_store import require_day_object as _require_day_object
from prajna_core.data.etf_shadow_observation_store import source_object_name as _source_name
from prajna_core.data.etf_shadow_observation_store import withdrawal_object_name as _withdrawal
from prajna_core.data.etf_shadow_replay_scope import replay_prefix
from prajna_core.workspace.setup import owner_workspace_reference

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


# Forward rehearsal is an independent source and authority. Reuse the fixed
# invented event producer/decoder, never the historical replay store or grant.
_FORWARD_NAMESPACE = "etf-shadow-forward-drill"
_FORWARD_PURPOSE = "synthetic_forward_drill_economic_rehearsal"
_FORWARD_REFS = {
    "shadow-forward-drill-timely-v1": "79df48d8067ca6f88ebaf811ee721af0ea9c14627e97da30647d6dcc3187c7c5",
    "shadow-forward-drill-halt-v1": "b67d698058502bb2374f19d2fdf150c57724bb6b8f69c569cbb604afa13f6635",
    "shadow-forward-drill-late-query-v1": "34a5a475b8f582d2f14614167edd99fc8babf91c703ba7437fff7d94540575f7",
    "shadow-forward-drill-missing-query-v1": "a864a82c38398ba096c1f030d7641d69588dab3e51253d33114a9bb505170356",
    "shadow-forward-drill-late-receipt-v1": "36b4b7ecd3ff239b66a662da1e0a0ca57c03e1e0eac92c6c1ec6f9b6fe22ba5e",
}


def _forward_account_state(roots, release_id, candidate_id, account_id):
    try:
        from prajna_core.shadow.forward_drill_state import verified_forward_drill_state
    except ImportError as exc:
        raise ValueError("No independent current synthetic forward drill account verifier") from exc
    return verified_forward_drill_state(roots, release_id, candidate_id, account_id=account_id)


def _forward_data_grant(roots, release_id, candidate_id, account_id, data_authorization_id):
    try:
        from prajna_core.shadow.named_data_grant_check import require_named_forward_drill_data_grant
    except ImportError as exc:
        raise ValueError("No independent synthetic forward drill Data grant verifier") from exc
    return require_named_forward_drill_data_grant(roots, release_id, candidate_id, account_id=account_id,
                                                  data_authorization_id=data_authorization_id)


def _forward_metadata(recipe):
    if recipe not in _FORWARD_REFS:
        raise ValueError("Unknown fixed synthetic forward drill source recipe")
    inner = recipe.replace("shadow-forward-drill-", "shadow-replay-")
    return {**fixture_metadata(inner), "scope": "synthetic_shadow_forward_drill_source_v1", "mode": "forward_drill",
            "purpose": _FORWARD_PURPOSE, "recipe": recipe, "fixture_recipe": inner, "actual_forward": False}


def _forward_packet(metadata, day):
    return {"scope": "synthetic_shadow_forward_drill_day_v1", "data_kind": "synthetic", "mode": "forward_drill",
            "recipe": metadata["recipe"], "packet": fixture_packet(metadata["fixture_recipe"], day)}


def _forward_binding(state, owner):
    identity, approval, _, _ = state
    if (identity["scope"] != "named_synthetic_forward_drill_account_v1" or identity["mode"] != "forward_drill"
            or identity["data_kind"] != "synthetic" or identity.get("validation_mode") != "personal_validation"
            or approval["purpose"] != "synthetic_forward_drill_account_only"):
        raise ValueError("Expected an independently approved synthetic forward drill account")
    expiry = datetime.fromisoformat(approval["expires_at"])
    if expiry.utcoffset() is None or expiry <= datetime.now(UTC):
        raise ValueError("Synthetic forward drill account approval expired")
    return {**{key: identity[key] for key in ("account_id", "release_id", "candidate_digest", "validation_receipt_id")},
            "account_approval_id": approval["id"], "account_identity_digest": digest(identity),
            "account_approval_digest": digest(approval), "workspace_ref": owner, "owner_uid": os.geteuid()}


def _forward_state(roots, release_id, candidate_id, account_id):
    state = deepcopy(_forward_account_state(roots, release_id, candidate_id, account_id))
    binding = _forward_binding(state, owner_workspace_reference(roots))
    if (binding["account_id"], binding["release_id"], binding["candidate_digest"]) != (account_id, release_id, candidate_id):
        raise ValueError("Synthetic forward drill authority differs from requested account or release")
    for key in ("release_id", "candidate_digest", "validation_receipt_id"):
        sha256_text(binding[key], key)
    sha256_text(state[3], "synthetic forward drill account head")
    return state


def _forward_prefix(metadata, state):
    from prajna_core.contracts.schema import session

    identity, _, committed_dates, _ = state
    calendar, members = metadata["calendar"], metadata["symbols"]
    roles = identity["account_roles"]
    if (identity["clock"] != metadata["clock"] or set(roles) != {"candidate", "benchmark", "buy_hold"}
            or roles["candidate"]["members"] != members
            or roles["benchmark"]["members"] not in (members, [*members, "CASH"])
            or roles["buy_hold"]["members"] != roles["benchmark"]["members"]):
        raise ValueError("Expected exact independently observed forward drill fields, clock and admitted basket")
    validation = list(identity["validation_scoring_sessions"])
    if (not validation or validation != sorted(set(validation))
            or any(session(day, "original Validation session") != day for day in validation)
            or validation[-1] >= calendar[0]):
        raise ValueError("Independent forward drill must follow the complete original Validation window")
    count = identity["warmup_sessions"]
    if type(count) is not int or not 0 <= count < len(calendar):
        raise ValueError("Independent forward drill has insufficient original strategy warmup")
    warmup, scoring = calendar[:count], calendar[count:]
    previous = list(committed_dates)
    if len(previous) >= len(scoring) or previous != scoring[:len(previous)]:
        raise ValueError("Expected the exact next independent synthetic forward drill session")
    return warmup, scoring[:len(previous) + 1]


def _forward_manifest(fd, key, owner, state=None, *, allow_withdrawn=False):
    if not allow_withdrawn and _exists(fd, _withdrawal(key)):
        raise ValueError("Independent synthetic forward drill source withdrawn")
    source = _read(fd, _source_name(key))
    if (digest(source) != key or set(source) != {"scope", "binding", "metadata", "day_refs"}
            or source["scope"] != "named_shadow_forward_drill_source_v1"
            or source["binding"]["workspace_ref"] != owner or source["binding"]["owner_uid"] != os.geteuid()
            or source["metadata"] != _forward_metadata(source["metadata"]["recipe"])
            or set(source["day_refs"]) != set(source["metadata"]["calendar"])
            or digest(source["day_refs"]) != _FORWARD_REFS[source["metadata"]["recipe"]]):
        raise ValueError("Independent forward drill source digest, owner or exact fixed observation scope changed")
    if state is not None and source["binding"] != _forward_binding(state, owner):
        raise ValueError("Independent forward drill source belongs to another approved account")
    os.fsync(fd)
    return source


def _forward_reference(source, key, state):
    metadata, binding = source["metadata"], source["binding"]
    _forward_prefix(metadata, state)
    return {"scope": "named_shadow_forward_drill_source_reference_v1", "purpose": _FORWARD_PURPOSE,
            "data_kind": "synthetic", "mode": "forward_drill", "source_digest": key,
            "source_metadata_digest": digest(metadata), "warmup_sessions": state[0]["warmup_sessions"],
            "calendar": list(metadata["calendar"]), "symbols": list(metadata["symbols"]),
            **{k: binding[k] for k in ("account_id", "account_approval_id", "release_id", "candidate_digest",
                                      "validation_receipt_id", "workspace_ref", "owner_uid")}}


def _check_forward_grant(grant, reference, authorization_id, approval):
    from prajna_core.contracts.schema import text

    expected = {k: v for k, v in reference.items() if k not in ("scope", "symbols")}
    expected.update(scope="named_shadow_forward_drill_data_grant_v1", data_authorization_id=authorization_id)
    if (set(grant) != set(expected) | {"approved_by", "approved_at", "expires_at"}
            or any(grant.get(k) != v for k, v in expected.items())):
        raise ValueError("Independent forward drill Data grant differs from its exact source and account")
    text(grant["approved_by"], "independent forward drill Data approver")
    text(authorization_id, "independent forward drill Data authorization")
    approved, expires = (datetime.fromisoformat(grant[k]) for k in ("approved_at", "expires_at"))
    if (approved.utcoffset() is None or expires.utcoffset() is None or not approved <= datetime.now(UTC) < expires
            or expires > datetime.fromisoformat(approval["expires_at"])):
        raise ValueError("Independent forward drill Data approval expired or invalid")


def prepare_shadow_forward_drill_fixture(roots, release_id, candidate_id, *, account_id, recipe, confirm):
    """Prepare a fixed invented source in its own namespace; never issue a grant."""
    if confirm is not True:
        raise ValueError("Explicit synthetic forward drill source preparation requires confirm")
    metadata = _forward_metadata(recipe)
    state = _forward_state(roots, release_id, candidate_id, account_id)
    _forward_prefix(metadata, state)
    with _namespace(roots, write=True, namespace=_FORWARD_NAMESPACE) as (fd, owner, current):
        binding = _forward_binding(state, owner)
        refs = {}
        for day in metadata["calendar"]:
            current()
            packet = _forward_packet(metadata, day)
            key = digest(packet)
            original = packet["packet"]
            verify_fixture_day(fixture_metadata(metadata["fixture_recipe"]), day, original, digest(original))
            _publish(fd, _day_name(key), packet)
            refs[day] = key
        if _forward_state(roots, release_id, candidate_id, account_id) != state:
            raise ValueError("Synthetic forward drill account changed during source preparation")
        current()
        if digest(refs) != _FORWARD_REFS[recipe]:
            raise ValueError("Prepared forward drill references differ from the exact fixed fixture")
        source = {"scope": "named_shadow_forward_drill_source_v1", "binding": binding, "metadata": metadata, "day_refs": refs}
        key = digest(source)
        if _exists(fd, _withdrawal(key)):
            raise ValueError("Withdrawn forward drill source cannot be republished")
        _publish(fd, _source_name(key), source)
        return _forward_reference(source, key, state)


def inspect_shadow_forward_drill_source(roots, release_id, candidate_id, *, account_id, source_digest):
    """Metadata only for the independent account/Data authority owner."""
    state = _forward_state(roots, release_id, candidate_id, account_id)
    with _namespace(roots, namespace=_FORWARD_NAMESPACE) as (fd, owner, current):
        source = _forward_manifest(fd, source_digest, owner, state)
        if _forward_state(roots, release_id, candidate_id, account_id) != state:
            raise ValueError("Synthetic forward drill account changed during source inspection")
        current()
        return _forward_reference(source, source_digest, state)


def withdraw_shadow_forward_drill_source(roots, source_digest, *, confirm):
    """Data owner narrowing; no receipt, account or replay object is removed."""
    if confirm is not True:
        raise ValueError("Explicit synthetic forward drill source withdrawal requires confirm")
    with _namespace(roots, write=True, namespace=_FORWARD_NAMESPACE) as (fd, owner, current):
        _forward_manifest(fd, source_digest, owner, allow_withdrawn=True)
        if not _exists(fd, _withdrawal(source_digest)):
            current()
            _publish(fd, _withdrawal(source_digest), {"source_digest": source_digest, "owner": owner,
                                                    "withdrawn_at": datetime.now(UTC).isoformat()})
    return {"status": "withdrawn", "source_digest": source_digest}


@contextmanager
def read_forward_drill_projection(roots, release_id, candidate_id, *, account_id, data_authorization_id):
    """Consume the independently granted exact next invented prefix; no actual data or clock input.

    A missing/late target returns a metadata-only missed descriptor and ``None``
    instead of an economic projection. The account owner persists its terminal
    state under the same final checkpoint; this reader cannot book a day.
    """
    state = _forward_state(roots, release_id, candidate_id, account_id)
    grant = deepcopy(_forward_data_grant(roots, release_id, candidate_id, account_id, data_authorization_id))
    if (grant.get("mode"), grant.get("data_kind"), grant.get("purpose"), grant.get("scope")) != (
            "forward_drill", "synthetic", _FORWARD_PURPOSE, "named_shadow_forward_drill_data_grant_v1"):
        raise ValueError("Expected an independent synthetic forward drill Data grant")
    key = sha256_text(grant["source_digest"], "independent forward drill source")
    with _namespace(roots, namespace=_FORWARD_NAMESPACE) as (fd, owner, current):
        source = _forward_manifest(fd, key, owner, state)
        reference = _forward_reference(source, key, state)
        _check_forward_grant(grant, reference, data_authorization_id, state[1])
        warmup, days = _forward_prefix(source["metadata"], state)
        live, seen = [True], []

        def scope_checkpoint():
            if not live:
                raise ValueError("Independent forward drill Data read context is closed")
            current()
            if (_forward_state(roots, release_id, candidate_id, account_id) != state
                    or _forward_data_grant(roots, release_id, candidate_id, account_id, data_authorization_id) != grant):
                raise ValueError("Synthetic forward drill account or Data approval changed")
            _check_forward_grant(grant, reference, data_authorization_id, state[1])
            if _forward_manifest(fd, key, owner, state) != source:
                raise ValueError("Independent forward drill source changed")

        def check_current():
            scope_checkpoint()
            for day in seen:
                _require_day_object(fd, source["day_refs"][day])
            scope_checkpoint()

        def checkpoint():
            scope_checkpoint()
            for day in seen:
                scope_checkpoint()
                _read_day(fd, source["day_refs"][day])
                scope_checkpoint()

        checkpoint.check_current = check_current
        rows, timing = [], {}
        for day in [*warmup, *days]:
            scope_checkpoint()
            day_ref = source["day_refs"][day]
            packet = _read_day(fd, day_ref)
            row, proof = _forward_row(source["metadata"], day, packet, day_ref, key)
            scope_checkpoint()
            rows.append(row)
            timing[day] = proof
            seen.append(day)
            if row["status"] != "ready" and day != days[-1]:
                raise ValueError("Independent forward drill warmup or committed prefix observations not ready")
        ready = rows[-1]["status"] == "ready"
        projection = ({**_projection(source["metadata"], key, warmup, days, *rows),
                       "scope": "native_etf_shadow_forward_drill_projection_v1", "purpose": _FORWARD_PURPOSE,
                       "actual_forward": False} if ready else None)
        descriptor = {"scope": "named_shadow_forward_drill_authority_v1", "purpose": _FORWARD_PURPOSE,
                      "data_kind": "synthetic", "mode": "forward_drill", "actual_forward": False,
                      "status": "ready" if ready else "missed", "reasons": rows[-1]["reasons"],
                      **{k: grant[k] for k in ("data_authorization_id", "account_approval_id", "account_id", "release_id",
                                              "candidate_digest", "validation_receipt_id", "source_digest")},
                      "projection_digest": digest(projection) if ready else None, "prior_head": state[3], "sessions": days,
                      "session_refs": {day: source["day_refs"][day] for day in seen}, "timing": timing}
        try:
            scope_checkpoint()
            yield deepcopy(projection), checkpoint, deepcopy(descriptor)
        finally:
            live.clear()
