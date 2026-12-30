"""Read-only native ETF references, never a research grant or a source adapter."""

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_field_evidence import (
    PERSONAL_ARCHIVE,
    field_contract,
    personal_field_scope,
    synthetic_field_scope,
    verify_field_readback,
)
from prajna_core.data.etf_personal_fixture import (
    FIXTURE_ARCHIVE,
    FIXTURE_EVIDENCE_PURPOSE,
    FIXTURE_NAMES,
    fixture_shards,
    fixture_symbols,
    fixture_windows,
    is_fixture_plan,
    verify_fixture_windows,
)
from prajna_core.data.market_versions import (
    ACQUISITION_BINDINGS,
    acquisition_link,
    read_daily_version_header,
    read_pack_receipt,
)

SCOPE = "etf_field_evidence_handoff_v1"
PURPOSE = "field_evidence_review"
_KEYS = ("version_id", "receipt_id", "field_evidence_id")


class FieldEvidencePermissionError(ValueError):
    """A bound synthetic evidence-use permission is not current."""


def require_evidence_scope(purpose, selection):
    if (purpose == FIXTURE_EVIDENCE_PURPOSE and selection["data_kind"] == "synthetic"
            and selection["archive_reference"] == FIXTURE_ARCHIVE):
        for recipe in FIXTURE_NAMES:
            windows = fixture_windows(recipe)
            if (selection["etf_symbols"] == list(fixture_symbols(recipe))
                    and selection["interval"] == {"start": windows[0][0], "end": windows[-1][1]}
                    and len(selection.get("versions", ())) == len(fixture_shards(recipe))):
                return
    if (purpose != PURPOSE or (selection["data_kind"], selection["archive_reference"]) not in (
            ("synthetic", "fixture-v1"), ("real", PERSONAL_ARCHIVE))
            or (selection["data_kind"] == "synthetic" and selection["etf_symbols"] != ["511260", "513300", "518880"])):
        raise ValueError("Field evidence requires native ETF review authority")


def evidence_plan(base, purpose, refs):
    require_evidence_scope(purpose, base)
    if not isinstance(refs, list) or len(refs) != len(base["versions"]):
        raise ValueError("Supply one native acquisition and field evidence reference per version")
    pins = []
    for ref in refs:
        if isinstance(ref, str):
            ref = dict(zip(_KEYS, ref.split(":"), strict=True))
        if not isinstance(ref, dict) or ref.keys() != set(_KEYS):
            raise ValueError("Expected a version, receipt and field evidence triple")
        pins.append({key: sha256_text(ref[key], key) for key in _KEYS})
    pins.sort(key=lambda ref: ref["version_id"])
    if [ref["version_id"] for ref in pins] != base["versions"]:
        raise ValueError("Field evidence references must match the exact native versions")
    return {**base, "scope": SCOPE, "evidence_purpose": purpose, "field_references": pins}


def _source_report(meta, ref, purpose=PURPOSE):
    binding = meta["acquisition"]
    kind, license_info = meta["data_kind"], meta["license"]
    if purpose == FIXTURE_EVIDENCE_PURPOSE:
        valid = (kind == "synthetic" and license_info["reference"] == FIXTURE_ARCHIVE
                 and is_fixture_plan(binding["plan"]))
    else:
        valid = purpose == PURPOSE and (
            (kind == "synthetic" and license_info["reference"] == "fixture-v1"
             and synthetic_field_scope(binding["plan"]))
            or (kind == "real" and personal_field_scope(binding["plan"], license_info["reference"]))
        )
    if not valid:
        raise ValueError("Expected native ETF evidence; no import fallback")
    return {
        **binding, "scope": "daily_acquisition", "status": "recorded", "data_kind": kind, "retention": license_info,
        "collected_at": meta["collected_at"], "package_sha256": meta["package_sha256"], "version_id": ref["version_id"],
    }


def checked_evidence_receipt(meta, ref, receipt, instant, *, purpose=PURPOSE):
    """Check trusted operator receipt pins, independently of research or payload access."""
    expected = _source_report(meta, ref, purpose)
    if (not isinstance(receipt, dict) or any(receipt.get(k) != v for k, v in expected.items())
            or type(receipt.get("requests")) is not int or receipt["requests"] < 0
            or (expected["data_kind"] == "synthetic" and receipt["requests"] != 0)
            or ("precision_replay_of" in expected and (receipt["requests"] != 0 or receipt.get("reused") is not True))
            or receipt.get("formal_validation_eligible") is not False):
        raise ValueError("Field receipt does not bind the exact native source version and permission")
    verify_field_readback(expected, receipt, ref["field_evidence_id"], instant)
    require_current_evidence(evidence_deadline((receipt,)), instant)
    return receipt


def verify_precision_parent(root, meta):
    """A precision successor is only valid while its exact original custody is recoverable."""
    bound = meta["acquisition"]
    parent = sha256_text(bound["precision_replay_of"], "precision predecessor")
    receipt_id = sha256_text(bound["precision_parent_receipt"], "precision predecessor receipt")
    prior = read_daily_version_header(root, parent)
    original = prior["acquisition"]
    identity = ("schema", "data_kind", "source", "license", "collected_at", "units", "interval", "price_basis")
    if ("precision_replay_of" in original or not original["coverage"].get("quarantined")
            or original["plan"] != bound["plan"] or not bound["coverage"].get("precision_warnings")
            or any(prior[k] != meta[k] for k in identity)
            or any(bound[k] != original[k] for k in ("capture_sha256", "capture_bytes"))):
        raise ValueError("ETF precision replay does not match its original captured result")
    links = {version for group in ACQUISITION_BINDINGS
             if (version := acquisition_link(root, group, original["request_id"])) is not None}
    if links != {parent}:
        raise ValueError("Restore the original ETF precision acquisition binding")
    receipt = read_pack_receipt(root, receipt_id)
    ref = {"version_id": parent, "receipt_id": receipt_id, "field_evidence_id": receipt["field_evidence_id"]}
    checked_evidence_receipt(prior, ref, receipt, datetime.now(UTC))
    return parent


def evidence_deadline(receipts):
    """Earliest synthetic evidence-use expiry/revocation across the bound field receipts."""
    return min((
        package_instant(row[key], key)
        for receipt in receipts
        for row in receipt["field_evidence"]["cells"]
        for key in ("revoked_at", "expires_at")
        if row.get(key) is not None
    ), default=None)


def require_current_evidence(deadline, instant=None):
    if deadline is not None and deadline <= (datetime.now(UTC) if instant is None else instant):
        raise FieldEvidencePermissionError("Synthetic fixture evidence permission revoked or expired")


_READBACKS = ContextVar("etf_field_readbacks", default=None)


@contextmanager
def field_read_scope():
    """Only digest-bound readback facts, never receipts, handles or live permissions."""
    checked = {}
    token = _READBACKS.set(checked)
    try:
        yield
    finally:
        checked.clear()
        _READBACKS.reset(token)


def _read_receipt(root, header, ref, now, purpose):
    # Always read the current object and authenticate its bytes against receipt_id.
    receipt = read_pack_receipt(root, ref["receipt_id"])
    checked = _READBACKS.get()
    if checked is None:
        return checked_evidence_receipt(header, ref, receipt, now, purpose=purpose)
    key = root, purpose, digest(ref), digest(_source_report(header, ref, purpose))
    if key not in checked:
        checked_evidence_receipt(header, ref, receipt, now, purpose=purpose)
        stamp = receipt["field_evidence_observation"]["system"]["queryable_observed_by"]
        checked[key] = package_instant(stamp, "readback observation"), evidence_deadline((receipt,))
    else:
        observed, deadline = checked[key]
        if observed > now:
            raise ValueError("Inconsistent actual field evidence receipt clocks")
        require_current_evidence(deadline, now)
    return receipt


def evidence_receipts(root, plan, headers, before_read=None):
    """Bind all receipt metadata and present scope/liveness before opening a capture."""
    if "field_references" not in plan:
        return {}
    if plan["evidence_purpose"] == FIXTURE_EVIDENCE_PURPOSE:
        plans = [header["acquisition"]["plan"] for header in headers.values()]
        if not any(verify_fixture_windows(recipe, plans) for recipe in FIXTURE_NAMES):
            raise ValueError("Expected all fixed personal ETF fixture windows exactly once")
    now = datetime.now(UTC)
    receipts = {}
    for ref in plan["field_references"]:
        version = ref["version_id"]
        if before_read is not None:
            before_read()
        receipts[version] = _read_receipt(root, headers[version], ref, now, plan["evidence_purpose"])
    return receipts


def evidence_summary(meta, ref, receipt, cells, *, purpose=PURPOSE):
    expected = _source_report(meta, ref, purpose)
    if cells is None or digest(field_contract(expected, cells)) != ref["field_evidence_id"]:
        raise ValueError("Field evidence no longer matches the exact native capture")
    return _summary(meta, ref, receipt, cells)


def recorded_evidence(root, plan, headers, before_read):
    """Use the exact cells just authenticated, never a caller's reconstructed capture."""
    receipts = evidence_receipts(root, plan, headers, before_read)
    refs = {ref["version_id"]: ref for ref in plan["field_references"]}
    summaries = [_summary(meta, refs[key], receipts[key], receipts[key]["field_evidence"]["cells"])
                 for key, meta in headers.items()]
    return receipts, summaries


def _summary(meta, ref, receipt, cells):
    observation = receipt["field_evidence_observation"]
    telemetry = {}
    if meta["data_kind"] == "real":
        telemetry = {"source_requests": receipt["requests"], "source_rows": receipt["coverage"]["upstream_daily_rows"],
                     "reused": receipt["reused"]}
    return {
        **telemetry,
        **ref, "source": meta["source"], "license": meta["license"],
        "rule": receipt["field_evidence"]["rule"], "clock": receipt["field_evidence"]["clock"],
        "system": observation["system"], "same_session_system_replay": False,
        "presence_counts": dict(Counter(row["presence"] for row in cells)),
        "grade_counts": dict(Counter(row["historical"]["grade"] for row in cells if row["historical"]["grade"])),
        "present_unqualified_reasons": dict(Counter(
            row["historical"]["reason"] for row in cells
            if row["presence"] in ("present", "zero")
            and row["historical"]["grade"] in (None, "L4")
        )),
    }
