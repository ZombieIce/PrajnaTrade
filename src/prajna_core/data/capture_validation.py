"""Reproduce capture normalization without invoking acquisition or version publication."""

from hashlib import sha256

from prajna_core.adapters.baostock_daily import normalize_sdk
from prajna_core.contracts.acquisition import AcquisitionIssue, AcquisitionRejected
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.daily_package import (
    DailyValidationError,
    check_local_origin,
    recorded_precision_policy,
    transient_daily_rows,
)
from prajna_core.data.etf_field_evidence import (
    personal_field_cells,
    personal_field_scope,
    personal_metadata,
)
from prajna_core.data.market_objects import archived_pack


def inspect_capture(plan, raw, collected, *, normalize=normalize_sdk, successful_requests=None,
                    board_range=None, personal=False, precision=False):
    try:
        return normalize(plan, raw, collected, successful_requests=successful_requests, board_range=board_range,
                         **({"personal": True} if personal else {}), **({"precision": precision} if precision else {}))
    except AcquisitionRejected:
        raise
    except ValueError as error:
        if personal and isinstance(error, DailyValidationError):
            raise AcquisitionRejected(error.issue) from None
        raise AcquisitionRejected(AcquisitionIssue.NORMALIZATION_REJECTED) from None
    except Exception as error:
        if plan["asset"] == "stock":
            raise AcquisitionRejected(AcquisitionIssue.UNKNOWN) from None
        if isinstance(error, (KeyError, TypeError, RecursionError, OverflowError)):
            raise AcquisitionRejected(AcquisitionIssue.NORMALIZATION_REJECTED) from None
        raise


def personal_cells(candidate, coverage, capture, *, volume=False):
    rows = transient_daily_rows(candidate, precision_warnings=coverage.get("precision_warnings", ()))
    return personal_field_cells(rows, candidate, capture, coverage.get("quarantined", ()), volume=volume)


def normalized_input(report, license_info, request_id, raw, candidate, coverage, *, precision_origin=None, volume=False):
    plan = report["plan"]
    candidate.update(source=plan["source"], data_kind=plan["data_kind"], license=license_info)
    check_local_origin(candidate, plan["source"], license_info["reference"], plan["data_kind"])
    normalized = canonical_json(candidate).encode("ascii")
    fingerprint = sha256(normalized).hexdigest()
    binding = {
        "plan": plan,
        "request_id": request_id,
        "plan_id": report["plan_id"],
        "capture_bytes": len(raw),
        "capture_sha256": sha256(raw).hexdigest(),
        "coverage": coverage,
        "normalized_bytes": len(normalized),
    }
    if precision_origin is not None:
        binding.update(precision_replay_of=precision_origin["version_id"],
                       precision_parent_receipt=precision_origin["receipt_id"])
    if personal_field_scope(plan, license_info["reference"]):
        cells = personal_cells(candidate, coverage, binding["capture_sha256"], volume=volume)
        metadata = personal_metadata(candidate, cells)
        if volume:
            metadata["development_fields"] = ["etf_close", "etf_open", "etf_volume", "suspended"]
        binding["coverage"] = {**coverage, "personal_daily": metadata}
    return normalized, fingerprint, binding


def verify_minimal_capture(data_root, manifest):
    """Authenticate the package from the permitted SDK capture; return its optional synthetic field facts."""
    bound = manifest["acquisition"]
    raw = archived_pack(data_root, bound["capture_sha256"])
    if not raw or len(raw) != bound["capture_bytes"]:
        raise AcquisitionRejected(AcquisitionIssue.ARCHIVE_REJECTED)
    personal = personal_field_scope(bound["plan"], manifest["license"]["reference"])
    if personal:
        from prajna_core.data.etf_history_components import verify_components

        verify_components(data_root, bound["plan"], raw)
    candidate, coverage, _, cells = inspect_capture(
        bound["plan"], raw, manifest["collected_at"], personal=personal,
        precision=recorded_precision_policy(bound["coverage"].get("precision_warnings")),
    )
    volume = "development_fields" in bound["coverage"].get("personal_daily", {})
    _, fingerprint, expected = normalized_input(
        bound, manifest["license"], bound["request_id"], raw, candidate, coverage,
        precision_origin={"version_id": bound["precision_replay_of"], "receipt_id": bound["precision_parent_receipt"]}
        if "precision_replay_of" in bound else None, volume=volume,
    )
    if digest(expected) != digest(bound) or fingerprint != manifest["package_sha256"]:
        raise AcquisitionRejected(AcquisitionIssue.ARCHIVE_REJECTED)
    return personal_cells(candidate, coverage, bound["capture_sha256"], volume=volume) if personal else cells
