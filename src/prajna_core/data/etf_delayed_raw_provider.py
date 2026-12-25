"""Independent real raw provider authority and same-transfer provenance.

No general license string, file, caller clock or market callback supplies
provider authority. Until an independently reviewed rights verifier is
installed, real requests fail before opening a raw store or collector.
"""

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from threading import get_ident
from zoneinfo import ZoneInfo

from prajna_core.adapters.baostock_collector import collect_sdk
from prajna_core.adapters.baostock_daily import COLUMNS
from prajna_core.contracts.schema import canonical_json, digest, session, sha256_text, text
from prajna_core.data.daily_package import daily_units, package_instant
from prajna_core.data.etf_shadow_observation_store import (
    observation_namespace,
    source_object_name,
)
from prajna_core.workspace.setup import owner_workspace_reference

from .etf_delayed_raw_attempt import require_live_real_raw_attempt
from .etf_delayed_raw_storage import publish_exclusive, read_named

MEMBERS = ("159980", "159981", "159985", "510360", "510880", "511010",
           "511260", "512100", "513300", "513500", "513520", "518880")
_PURPOSE = "personal_real_delayed_daily_raw_preparation_only"
_PROVIDER = "baostock-public-daily"
_ADAPTER = "baostock-sdk-0.9.4-v1"
_ENDPOINT = "public-api.baostock.com:10030"
_PROOF_NAMESPACE = "etf-delayed-raw-provider-proofs-v1"
_SH = ZoneInfo("Asia/Shanghai")
_RIGHTS = ContextVar("delayed_real_raw_rights", default=None)
_TRANSFERS = ContextVar("delayed_real_raw_transfer", default=None)
_LIVE_RIGHTS = {}
_LIVE_TRANSFERS = {}


class RealRawProviderUnavailable(ValueError):
    """Independent genuine provider permission or provenance is unavailable."""


def _now():
    return datetime.now(UTC)


def _clock():
    stamp = _now()
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise ValueError("Expected actual aware real raw host clock")
    return stamp.astimezone(_SH)


def _check_scope(roots, scope, plan):
    """Only the approved original 12-ETF one-day private raw preparation."""
    day = session(scope["session"], "settled raw day")
    if day >= _clock().date().isoformat():
        raise ValueError("Real raw capture must be a settled previous Shanghai day")
    expected_plan = {
        "source": _PROVIDER, "data_kind": "real", "fixture_sha256": None,
        "archive_scope": "private_research_and_archive", "policy": "sdk-result-and-daily-private-v1",
        "clock": "actual_receipt_only", "frequency": "1d",
        "columns": {key: COLUMNS[key] for key in ("calendar", "directory", "etf")},
        "endpoint": _ENDPOINT, "adapter": _ADAPTER, "asset": "etf", "profile": "minimal", "market": None,
        "codes": sorted(("sz." if member.startswith("1") else "sh.") + member for member in MEMBERS),
        "interval": {"start": day, "end": day}, "upstream": "exact_etfs", "units": daily_units({"etf"}),
        "price_basis": "unadjusted", "scope": "daily_shard_only", "timezone": "Asia/Shanghai",
    }
    expected_scope = {"scope": "delayed_raw_daily_scope_v1", "purpose": _PURPOSE, "data_kind": "real",
                      "owner": owner_workspace_reference(roots), "operator_uid": os.geteuid(),
                      "plan_id": digest(expected_plan), "symbols": list(MEMBERS), "session": day}
    if scope != expected_scope or plan != expected_plan:
        raise ValueError("Real raw provider requires the exact original 12-member settled-day scope")


@contextmanager
def _open_independently_reviewed_right(roots, scope, plan):
    """Trusted Data-owner integration point; intentionally absent today.

    A future installed verifier must independently authenticate official
    provider terms/contract and a current owner-specific permission record.
    Reading an untrusted local declaration or accepting a user-supplied hash
    would not discharge this missing authority.
    """
    raise RealRawProviderUnavailable("Real raw HOLD: independently reviewed provider rights verifier not installed")
    yield  # pragma: no cover


def _right_permission(roots, scope, plan, record, at):
    _check_scope(roots, scope, plan)
    expected = {"scope": "reviewed_baostock_raw_provider_right_v1", "data_kind": "real",
                "raw_scope_digest": digest(scope), "owner": scope["owner"], "operator_uid": os.geteuid(),
                "provider": _PROVIDER, "adapter": _ADAPTER, "endpoint": _ENDPOINT, "plan_id": scope["plan_id"],
                "day": scope["session"], "symbols": list(MEMBERS), "purpose": _PURPOSE,
                "rights": {"programmatic_daily": True, "private_original_retention": True,
                           "private_normalized_reuse": True, "no_redistribution": True, "personal_only": True}}
    if (not isinstance(record, dict) or set(record) != set(expected) | {
            "authority_reference", "evidence_digest", "reviewed_by", "reviewed_at", "expires_at"}
            or any(record[key] != value for key, value in expected.items())):
        raise RealRawProviderUnavailable("Real raw HOLD: independently verified source permission does not cover this scope")
    text(record["authority_reference"], "independently verified official terms or contract reference")
    text(record["reviewed_by"], "independent provider-right reviewer")
    sha256_text(record["evidence_digest"], "independently verified provider evidence")
    reviewed, expires = (package_instant(record[key], key) for key in ("reviewed_at", "expires_at"))
    if not reviewed <= at < expires:
        raise RealRawProviderUnavailable("Real raw HOLD: reviewed provider permission not current")
    return {"scope_digest": digest(scope), "data_kind": "real",
            "provider_reference_digest": digest([_PROVIDER, _ADAPTER, _ENDPOINT, record["authority_reference"], record["evidence_digest"]]),
            "permission_digest": digest(record), "permission_expires_at": expires.isoformat(),
            "license_reference": "reviewed-baostock-raw-right-v1:" + digest(record)}


def _live_rights(roots, scope, plan):
    key = _RIGHTS.get()
    active = _LIVE_RIGHTS.get(key) if type(key) is object else None
    if (active is None or active["roots"] is not roots or active["thread"] != get_ident()
            or active["scope"] != scope or active["plan"] != plan):
        raise RealRawProviderUnavailable("Real raw HOLD: no live independently verified provider right")
    active["checkpoint"]()
    return active


@contextmanager
def open_real_raw_entitlement(roots, scope, plan):
    if _RIGHTS.get() is not None:
        raise ValueError("Real raw provider right cannot be reentered")
    _check_scope(roots, scope, plan)
    with _open_independently_reviewed_right(roots, scope, plan) as (record, verified_current):
        if not callable(verified_current):
            raise ValueError("Missing independent provider evidence checkpoint")
        baseline = deepcopy(record)
        permission = _right_permission(roots, scope, plan, baseline, _clock())
        key = object()
        token = _RIGHTS.set(key)

        def checkpoint():
            if _RIGHTS.get() is not key or key not in _LIVE_RIGHTS or get_ident() != owner_thread:
                raise RealRawProviderUnavailable("Real raw provider permission no longer live")
            verified_current()
            if record != baseline or _right_permission(roots, scope, plan, record, _clock()) != permission:
                raise RealRawProviderUnavailable("Real raw provider permission changed")

        owner_thread = get_ident()
        _LIVE_RIGHTS[key] = {"roots": roots, "thread": owner_thread, "scope": deepcopy(scope), "plan": deepcopy(plan),
                             "permission": permission, "checkpoint": checkpoint}
        try:
            checkpoint()
            yield deepcopy(permission), checkpoint
        finally:
            _LIVE_RIGHTS.pop(key, None)
            _RIGHTS.reset(token)


def _live_transfer(roots, scope, plan):
    right = _live_rights(roots, scope, plan)
    key = _TRANSFERS.get()
    active = _LIVE_TRANSFERS.get(key) if type(key) is object else None
    if active is None or active["right"] is not right:
        raise RealRawProviderUnavailable("Real raw HOLD: no live provider provenance transaction")
    return active


def _proof_name(proof):
    return source_object_name(proof)



def _read_proof_pinned(fd, name, pin, checkpoint):
    if not isinstance(pin, list) or len(pin) != 8 or any(type(value) is not int for value in pin):
        raise ValueError("Invalid real raw transfer proof pin")
    raw = read_named(fd, name, tuple(pin), checkpoint)
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ValueError("Invalid real raw transfer proof metadata") from None
    if raw != canonical_json(body).encode("ascii"):
        raise ValueError("Real raw transfer proof is not canonical")
    return body


def _record_proof(roots, scope, proof, checkpoint):
    proof_id = digest(proof)
    with observation_namespace(roots, namespace=_PROOF_NAMESPACE, write=True) as (fd, owner, current):
        if owner != scope["owner"]:
            raise ValueError("Real raw transfer proof owner differs")

        def checked():
            checkpoint()
            current()

        pin = list(publish_exclusive(fd, _proof_name(proof_id), canonical_json(proof).encode("ascii"), checked))
        if _read_proof_pinned(fd, _proof_name(proof_id), pin, checked) != proof:
            raise ValueError("Real raw transfer proof readback differs")
    return {"proof_digest": proof_id, "proof_pin": pin}


def _verify_retained_proof(roots, scope, permission, receipt, checkpoint):
    proof_id = sha256_text(receipt["transfer_provenance_digest"], "original collector transfer proof")
    with observation_namespace(roots, namespace=_PROOF_NAMESPACE) as (fd, owner, current):
        if owner != scope["owner"]:
            raise ValueError("Real raw retained proof owner differs")
        checkpoint()
        proof = _read_proof_pinned(fd, _proof_name(proof_id), receipt.get("transfer_provenance_pin"), checkpoint)
        expected = {"scope": "real_delayed_raw_transfer_proof_v1", "data_kind": "real",
                    "raw_scope_digest": digest(scope), "plan_id": scope["plan_id"],
                    "provider_permission_digest": digest(permission), "capture_sha256": receipt["capture"]["sha256"],
                    "request_count": 25, "request_started_at": receipt["request_started_at"], "received_at": receipt["received_at"],
                    "raw_grant_digest": receipt["grant_digest"], "raw_attempt_digest": digest(receipt["attempt"])}
        if (not isinstance(proof, dict) or set(proof) != set(expected) | {
                "collector_started_at", "collector_finished_at", "collector_outcome_digest"}
                or digest(proof) != proof_id or any(proof[k] != v for k, v in expected.items())
                or receipt.get("data_kind") != "real" or receipt.get("raw_scope_digest") != digest(scope)
                or receipt.get("provider_permission_digest") != digest(permission)
                or receipt.get("request_count") != 25 or receipt.get("plan_id") != scope["plan_id"]):
            raise ValueError("Real raw retained receipt does not match its original collector proof")
        sha256_text(proof["collector_outcome_digest"], "actual collector outcome digest")
        t = [package_instant(proof[key], key) for key in (
            "request_started_at", "collector_started_at", "collector_finished_at", "received_at")]
        if not t[0] <= t[1] <= t[2] <= t[3] <= _clock():
            raise ValueError("Real raw retained collector times differ")
        checkpoint()
        current()


@contextmanager
def open_real_raw_provenance(roots, scope, plan, permission):
    right = _live_rights(roots, scope, plan)
    if permission != right["permission"] or _TRANSFERS.get() is not None:
        raise ValueError("Real raw provenance differs from current independent provider right")
    key = object()
    token = _TRANSFERS.set(key)
    active = {"right": right, "attempted": False, "verified": False, "transfer": None}
    _LIVE_TRANSFERS[key] = active

    def checkpoint():
        if _live_transfer(roots, scope, plan) is not active:
            raise ValueError("Real raw provenance is no longer live")

    def verify_transfer(actual_plan, raw, count, started, received):
        checkpoint()
        transfer = active["transfer"]
        if (active["verified"] or transfer is None or actual_plan != plan or not isinstance(raw, bytes)
                or count != 25 or sha256(raw).hexdigest() != transfer["capture_sha256"]):
            raise ValueError("Real raw bytes do not belong to the sole original collector transfer")
        times = (package_instant(started, "request start"), package_instant(transfer["collector_started_at"], "collector start"),
                 package_instant(transfer["collector_finished_at"], "collector finish"), package_instant(received, "actual receipt"))
        if not times[0] <= times[1] <= times[2] <= times[3] <= _clock():
            raise ValueError("Real raw collector transfer chronology differs")
        attempt_ref = active["attempt_ref"]
        if require_live_real_raw_attempt(roots, scope, plan, permission) != attempt_ref:
            raise ValueError("Real raw actual attempt witness changed")
        active["verified"] = True
        proof = {"scope": "real_delayed_raw_transfer_proof_v1", "data_kind": "real",
                 "raw_scope_digest": digest(scope), "plan_id": scope["plan_id"], "provider_permission_digest": digest(permission),
                 "request_started_at": started, "received_at": received, "request_count": count,
                 "raw_grant_digest": attempt_ref["grant_digest"], "raw_attempt_digest": attempt_ref["attempt_digest"], **transfer}

        def checked_attempt():
            checkpoint()
            if require_live_real_raw_attempt(roots, scope, plan, permission) != attempt_ref:
                raise ValueError("Real raw actual attempt witness changed")

        return _record_proof(roots, scope, proof, checked_attempt)

    def verify_retained(receipt):
        checkpoint()
        _verify_retained_proof(roots, scope, permission, receipt, checkpoint)

    try:
        checkpoint()
        yield verify_transfer, verify_retained, checkpoint
    finally:
        _LIVE_TRANSFERS.pop(key, None)
        _TRANSFERS.reset(token)


def collect_real_raw(roots, report):
    """Invoke the fixed private-pipe collector once under actual live rights."""
    scope, plan = report["raw_scope"], report["plan"]
    active = _live_transfer(roots, scope, plan)
    if (active["attempted"] or report["data_kind"] != "real" or report["plan_id"] != digest(plan)
            or report["estimate"]["attempt_limit"] != 1 or report["estimate"]["queries"] != 25
            or report["estimate"]["max_pages_per_attempt"] != 25
            or report.get("requests") != 0 or report.get("_verified_components") or report.get("closed_calendar")):
        raise ValueError("Real raw collector requires the exact one-attempt 25-query plan")
    permission = active["right"]["permission"]
    attempt_ref = require_live_real_raw_attempt(roots, scope, plan, permission, consume=True)
    active["attempted"] = True
    active["attempt_ref"] = deepcopy(attempt_ref)
    started = _clock()
    result = collect_sdk(roots, report)
    finished = _clock()
    _live_transfer(roots, scope, plan)
    if require_live_real_raw_attempt(roots, scope, plan, permission) != attempt_ref:
        raise ValueError("Real raw actual attempt witness changed")
    if finished < started:
        raise ValueError("Real raw collector host clock regressed")
    if result is None:
        return None
    raw, count, _ = result
    progress = report.get("source_progress")
    if (not isinstance(raw, bytes) or not 0 < len(raw) <= 32 * 1024 * 1024 or type(count) is not int or count != 25
            or report.get("attempts") != 1 or report.get("requests") != count
            or not isinstance(progress, list) or len(progress) != 1 or progress[0].get("outcome") != "transferred"):
        raise ValueError("Real raw original collector did not provide a complete verified one-attempt transfer")
    active["transfer"] = {"capture_sha256": sha256(raw).hexdigest(), "collector_started_at": started.isoformat(),
                          "collector_finished_at": finished.isoformat(),
                          "collector_outcome_digest": digest({"attempts": 1, "requests": count, "source_progress": progress})}
    return result
