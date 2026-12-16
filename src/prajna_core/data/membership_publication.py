"""Operator-only typed references to verified whole snapshots. No as-of selection or Build."""

from prajna_core.contracts.schema import digest
from prajna_core.data.daily_package import check_publication_origin
from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt
from prajna_core.data.membership_snapshots import INDEX_SIZE, load_snapshots

_SCOPE = "membership_publication_v1"
_FIELDS = {"industry": "industry", "index": "index_members"}


def _summary(series, rows):
    # Rows are unique and sorted by series/query; update_date cannot regress.
    summary = {
        "snapshots": len(rows), "first_query": rows[0]["query_date"], "last_query": rows[-1]["query_date"],
        "first_update": rows[0]["update_date"], "last_update": rows[-1]["update_date"],
        "unknown_effective": sum(r["effective_date"] is None for r in rows),
        "unknown_availability": sum(r["available_at"] is None for r in rows),
        "date_only_availability": sum(len(r["available_at"] or "") == 10 for r in rows),
    }
    if series == "industry":
        summary["unknown_taxonomy_version"] = sum(r["taxonomy_version"] is None for r in rows)
    else:
        summary["short_rosters"] = sum(len(r["members"]) < INDEX_SIZE[series] for r in rows)
    return summary


def _inspect(root, pack, snapshot, source, grant, kind):
    if pack not in _FIELDS:
        raise ValueError("Select one index or industry pack")
    plan = {"scope": _SCOPE, "pack": pack, "snapshot_id": snapshot, "data_kind": kind,
            "source": source, "license_reference": grant}
    try:
        history = load_snapshots(root, snapshot, kind)
        check_publication_origin(history, kind, plan)
    except (TypeError, RecursionError, OverflowError, KeyError) as exc:
        raise ValueError("Malformed membership evidence") from exc
    names = {"industry"} if pack == "industry" else set(INDEX_SIZE)
    rows = [r for r in history["snapshots"] if r["series"] in names]
    if not rows:
        raise ValueError("Snapshot has no evidence for the requested pack")
    present = {r["series"] for r in rows}
    summary = {s: _summary(s, [r for r in rows if r["series"] == s]) for s in sorted(present)}
    evidence = {
        "scope": _SCOPE, "pack": pack, "field": _FIELDS[pack], "data_kind": kind, "snapshot_id": snapshot,
        "source": source, "source_assurance": "declaration_only", "license": history["license"],
        "collected_at": history["collected_at"], "plan_id": digest(plan), "requests": 0,
        "series": summary, "missing_series": sorted(names - present), "coverage_verified": False,
        "reliable_start": None, "profile_complete": False, "decision_ready": False,
        "formal_validation_eligible": False, "status": "recorded",
        "recovery": "Restore missing evidence from the verified backup or approve a new whole snapshot",
    }
    return evidence, plan, {**history, "snapshots": rows}


def read_membership_publication(root, version, *, pack):
    """Trusted read: verify immutable original bytes, expose only the approved pack."""
    stored = read_pack_receipt(root, version)
    try:
        if stored["scope"] != _SCOPE or stored["pack"] != pack:
            raise ValueError("Wrong membership publication type")
        evidence, _, selected = _inspect(
            root, pack, stored["snapshot_id"], stored["source"], stored["license"]["reference"], stored["data_kind"],
        )
        if digest(evidence) != version:
            raise ValueError("Membership publication does not match its inputs")
        return {**evidence, "membership_version": version}, selected
    except (KeyError, TypeError, RecursionError) as exc:
        raise ValueError("Invalid membership publication") from exc


def publish_membership(root, args, emit):
    if args.pack not in (["index"], ["industry"]) or any(v is not None for v in (
        args.market, args.start, args.end, args.synthetic_sdk, args.synthetic_sha256, args.timeout,
        args.collector_port, args.directory_version, args.reported_version, args.sha256,
    )):
        raise ValueError("Select only one index or industry snapshot")
    pack = args.pack[0]
    pins = args.input_source, args.archive_reference, args.expect_data_kind
    if args.membership_version is not None:
        if not args.offline or any(v is not None for v in (*pins, args.confirm_private_archive)):
            raise ValueError("Use only the selected pack, --membership-version and --offline")
        return read_membership_publication(root, args.membership_version, pack=pack)[0]
    if not all(pins) or not (args.preview or args.execute):
        raise ValueError("Pin the source, private license, data kind and exact snapshot")
    evidence, plan, _ = _inspect(root, pack, args.membership_snapshot, *pins)
    if args.confirm_private_archive != (None if args.preview else evidence["plan_id"]):
        raise ValueError("Confirm the exact membership publication plan")
    estimate = {"requests": 0, "new_source_bytes": 0, "snapshots": sum(s["snapshots"] for s in evidence["series"].values())}
    if args.preview:
        return {**evidence, "status": "planned", "plan": plan, "estimate": estimate}
    context = {"scope": _SCOPE, "data_kind": args.expect_data_kind, "plan_id": evidence["plan_id"], "pack": pack}
    emit({**context, "event": "estimate", **estimate})
    version = archive_pack_receipt(root, evidence)
    emit({**context, "event": "pack", "status": "recorded", "membership_version": version})
    return {**evidence, "membership_version": version}


def diagnose_membership(root, version, names, package, symbols, purpose, start, end):
    """No directory to support a per-stock or point-in-time judgment."""
    from prajna_core.data.field_catalog import catalog

    if (purpose != "review" or package not in (None, "universe") or not names or len(names) != 1
            or names[0] not in _FIELDS.values() or any(v is not None for v in (symbols, start, end))):
        raise ValueError("Use --purpose review and one of --fields industry or index_members only")
    pack = next(k for k, field in _FIELDS.items() if field == names[0])
    publication, _ = read_membership_publication(root, version, pack=pack)
    return {
        **catalog(names, "universe"), "quality_scope": "whole_snapshot_inventory_only",
        "status": "completed", "data_kind": publication["data_kind"], "publication": publication,
        "membership_version": version, "decision_ready": False, "formal_validation_eligible": False,
    }
