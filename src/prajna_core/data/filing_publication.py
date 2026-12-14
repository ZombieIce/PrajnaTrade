"""Publish an exact local ordinary filing packet, without selecting an as-of version."""

from hashlib import sha256

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_package import check_publication_origin, snapshot_header
from prajna_core.data.filing_evidence import STATEMENTS, validate_filings
from prajna_core.data.local_evidence import read_local_packet, require_external_original
from prajna_core.data.market_versions import archive_original, membership_source, read_pack_receipt
from prajna_core.workspace.roots import contains_root

_SCOPE = "filing_publication_v1"


def _approval(plan):
    return {"scope": "filing_input_approval_v1", "status": "prepared", "plan": plan,
            "plan_id": digest(plan), "data_kind": plan["data_kind"]}


def _inventory(versions):
    """Count each statement at most once per version. Declared units alone are not data."""
    counts = dict.fromkeys(sorted(set(STATEMENTS.values())), 0)
    fields = {basis: set() for basis in ("instant", "ytd", "quarter")}
    for version in versions:
        present = set()
        for basis, names in fields.items():
            names.update(version[basis])
            present.update(STATEMENTS[k] for k in version[basis])
        for name in present:
            counts[name] += 1
    return {"statement_counts": counts, "basis_fields": {k: sorted(names) for k, names in fields.items()}}


def _inspect(raw, plan):
    try:
        meta, collected, interval = snapshot_header(raw, fields=True)
        check_publication_origin(meta, plan["data_kind"], plan)
        if meta["source"] == "eastmoney-dividend":
            raise ValueError("Dividend capture is not a filing source")
        validate_filings(meta, collected)
    except (TypeError, RecursionError, OverflowError, KeyError) as exc:
        raise ValueError("Malformed filing packet") from exc
    rows = meta["observations"]
    originals = [row["versions"][0] for row in rows]
    if any(v["version"] is None for v in originals):
        raise ValueError("Current snapshots are not originals; use financials for retrospective review")
    changes = [v for row in rows for v in row["versions"][1:]]
    return {
        "scope": _SCOPE, "pack": "financial", "data_kind": meta["data_kind"], "convention": meta["convention"],
        "source": meta["source"], "source_assurance": "declaration_only", "license": meta["license"],
        "collected_at": meta["collected_at"], "calendar_interval": interval, "filing_sha256": plan["sha256"],
        "plan_id": digest(plan), "approval_id": digest(_approval(plan)), "status": "recorded", "requests": 0,
        "original_filings": len(originals), "corrections": len(changes), "units": meta["units"],
        "companies": sorted({row["company"] for row in rows}), "first_period": min(r["period"] for r in rows),
        "last_period": max(r["period"] for r in rows), "without_audit": sum(r["audit"] is None for r in rows),
        "missing_receipts": sum(v["received_at"] is None for v in originals + changes),
        "date_only_disclosures": sum(len(r["announcement"]) == 10 for r in rows)
        + sum(len(v["revision"]) == 10 for v in changes),
        "originals": _inventory(originals), "revisions": _inventory(changes),
        "profile_complete": False, "revision_coverage_verified": False, "reliable_start": None,
        "formal_validation_eligible": False, "decision_ready": False,
        "recovery": "Restore exact evidence or publish a separately approved original and correction history",
    }


def read_filing_publication(root, version):
    """Trusted operator only. Return verified original bytes unchanged, never a reconstructed filing."""
    stored = read_pack_receipt(root, version)
    try:
        if stored["scope"] != _SCOPE:
            raise ValueError("Expected a filing publication")
        plan = {"scope": _SCOPE, "source": stored["source"], "license_reference": stored["license"]["reference"],
                "data_kind": stored["data_kind"], "sha256": stored["filing_sha256"]}
        if read_pack_receipt(root, stored["approval_id"]) != _approval(plan):
            raise ValueError("Mismatched filing approval")
        raw = membership_source(root, plan["sha256"])
        evidence = _inspect(raw, plan)
        if digest(evidence) != version:
            raise ValueError("Filing version does not match original evidence")
        return {**evidence, "filing_version": version}, raw
    except (KeyError, TypeError, RecursionError) as exc:
        raise ValueError("Invalid filing publication") from exc


def publish_filings(roots, args, emit):
    if args.pack != ["financial"] or any(v is not None for v in (
        args.market, args.start, args.end, args.synthetic_sdk, args.synthetic_sha256, args.timeout,
        args.collector_port, args.directory_version, args.reported_version,
    )):
        raise ValueError("Select the financial pack only")
    pins = args.input_source, args.archive_reference, args.expect_data_kind, args.sha256
    if args.filing_version is not None:
        if not args.offline or any(v is not None for v in (*pins, args.confirm_private_archive)):
            raise ValueError("Use only --pack financial, --filing-version and --offline")
        return read_filing_publication(roots.data, args.filing_version)[0]
    if not all(pins) or not (args.preview or args.execute):
        raise ValueError("Pin the source, private license, data kind and file digest")
    plan = {"scope": _SCOPE, "source": args.input_source, "license_reference": args.archive_reference,
            "data_kind": args.expect_data_kind, "sha256": args.sha256}
    if args.confirm_private_archive != (None if args.preview else digest(plan)):
        raise ValueError("Confirm the exact original filing plan")
    path = args.local_filings
    protected = (roots.data, roots.environment, roots.strategies, roots.state_path.parent, roots.root / "PrajnaUniverse")
    if any(contains_root(root, path) for root in protected):
        raise ValueError("Supply filing evidence outside managed assets")
    require_external_original(path)
    raw = read_local_packet(path, "filing")
    if sha256(raw).hexdigest() != sha256_text(args.sha256, "filing"):
        raise ValueError("Invalid filing digest")
    evidence = _inspect(raw, plan)
    estimate = {"input_bytes": len(raw), "requests": 0, "original_filings": evidence["original_filings"],
                "corrections": evidence["corrections"]}
    if args.preview:
        evidence.pop("approval_id")
        return {**evidence, "status": "planned", "plan": plan, "estimate": estimate}
    context = {"scope": _SCOPE, "data_kind": args.expect_data_kind, "plan_id": digest(plan), "pack": "financial"}
    emit({**context, "event": "estimate", **estimate})
    version = archive_original(roots.data, raw, evidence, _approval(plan), args.sha256)
    emit({**context, "event": "pack", "status": "recorded", "filing_version": version})
    return {**evidence, "filing_version": version}


def diagnose_filings(root, version, names, package, symbols, purpose, start, end):
    """Review actual original and revision field inventories, not a PIT value or completeness certificate."""
    if purpose != "review" or package not in (None, "financial") or any(
        option is not None for option in (names, symbols, start, end)
    ):
        raise ValueError("Use --filing-version with --purpose review for the whole inventory only")
    publication, _ = read_filing_publication(root, version)
    return {
        "scope": "filing_inventory", "quality_scope": "filing_inventory_only", "status": "completed",
        "data_kind": publication["data_kind"], "filing_version": version, "publication": publication,
        "decision_ready": False, "formal_validation_eligible": False,
    }
