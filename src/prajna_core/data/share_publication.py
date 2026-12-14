"""Version only licensed share-event input, separately from optional reported values."""

from hashlib import sha256

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_package import check_local_origin
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.market_versions import (
    archive_membership,
    archive_pack_receipt,
    membership_source,
    read_field_version,
    read_market_version,
    read_pack_receipt,
    version_report,
)
from prajna_core.data.share_events import decode_share_events
from prajna_core.workspace.roots import contains_root

_SCOPE = "share_event_publication_v1"


def _reference(root, version, kind, members, calendar):
    version_report(root, version)
    meta, rows = read_field_version(root, version, dimensions_only=True)
    if (meta["data_kind"] != kind or meta["pack"] != "universe"
            or meta["convention"] != "reported-total-v1" or meta["price_basis"] != "reported_snapshot"):
        raise ValueError("Expected a separately reported universe reference")
    for row in rows["securities"]:
        member = members.get(row["symbol"])
        if not member or any(member[k] != row[k] for k in ("exchange", "listing", "board", "security_type")):
            raise ValueError("Reported identity does not match the directory")
    if any(calendar.get(c["date"]) != c["open_exchanges"] for c in rows["calendar"]):
        raise ValueError("Reported dates are not in the pinned calendar")
    return {
        "version_id": version, "basis": "reported_snapshot", "decision_input": False,
        "source": meta["source"], "license": meta["license"], "collected_at": meta["collected_at"],
    }


def _checked(root, raw, plan):
    if sha256(raw).hexdigest() != sha256_text(plan["sha256"], "share-event digest"):
        raise ValueError("Invalid share-event digest")
    kind = plan["data_kind"]
    version_report(root, plan["directory_version"])
    manifest, rows = read_market_version(
        root, plan["directory_version"], columns={"securities": None, "calendar": None},
    )
    if manifest["data_kind"] != kind:
        raise ValueError("Inconsistent event and directory data kind")
    members = {r["symbol"]: r for r in rows["securities"] if r["security_type"] == "stock" and r["board"] == "main"}
    packet, groups = decode_share_events(raw, kind, members)
    check_local_origin(packet, plan["source"], plan["license_reference"], kind)
    if kind != "synthetic" and packet["source"].casefold() == "prajna-invented-events":
        raise ValueError("Synthetic example cannot provide real share events")
    if not groups:
        raise ValueError("No versioned share events")
    # An optional reference never changes event identity or fills absent events.
    evidence = {
        "scope": _SCOPE, "status": "recorded", "data_kind": kind,
        "schema": packet["schema"], "source": packet["source"], "source_assurance": "declaration_only",
        "license": packet["license"], "units": packet["units"], "collected_at": packet["collected_at"],
        "event_sha256": plan["sha256"], "directory_version": plan["directory_version"],
        "original_events": len(groups), "revisions": sum(len(chain) - 1 for chain in groups.values()),
        "retrospective_rows": sum(1 for row in packet["events"] if row["basis"] == "retrospective"),
        "first_effective": min(key[2] for key in groups), "last_effective": max(key[2] for key in groups),
        "missing_total_share_identities": len(members.keys() - {s for s, f, _ in groups if f == "total_shares"}),
        "decision_ready": False, "event_coverage_verified": False, "formal_validation_eligible": False,
    }
    reference = {}
    if plan["reported_version"] is not None:
        calendar = {r["date"]: r["open_exchanges"] for r in rows["calendar"]}
        reference["reported_reference"] = _reference(root, plan["reported_version"], kind, members, calendar)
    return evidence, reference, packet


def read_share_publication(root, event_version, *, reported_version=None):
    """Trusted operator read only. Unpack the original evidence, not a daily or PIT projection."""
    stored = read_pack_receipt(root, event_version)
    if not isinstance(stored, dict) or stored.get("scope") != _SCOPE:
        raise ValueError("Not a share-event version")
    try:
        plan = {
            "sha256": stored["event_sha256"], "directory_version": stored["directory_version"],
            "source": stored["source"], "license_reference": stored["license"]["reference"],
            "data_kind": stored["data_kind"], "reported_version": reported_version,
        }
        raw = membership_source(root, plan["sha256"])
        evidence, reference, packet = _checked(root, raw, plan)
        if digest(evidence) != event_version:
            raise ValueError("Share-event version mismatch")
        return {**evidence, "event_version": event_version, **reference}, packet
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid share-event evidence") from exc


def initialize_events(roots, args, emit):
    if args.pack != ["universe"] or any(v is not None for v in (
        args.market, args.start, args.end, args.synthetic_sdk, args.synthetic_sha256,
        args.timeout, args.collector_port,
    )):
        raise ValueError("Select only the local universe event package")
    pins = (args.sha256, args.event_source, args.expect_data_kind, args.directory_version, args.archive_reference)
    if args.event_version is not None:
        if not args.offline or any(v is not None for v in (*pins, args.confirm_private_archive)):
            raise ValueError("Use --offline with a pinned event version")
        report, _ = read_share_publication(roots.data, args.event_version, reported_version=args.reported_version)
        return report
    if not all(pins) or not (args.preview or args.execute):
        raise ValueError("Supply the directory, source, kind, digest and archival license")
    plan = {
        "scope": _SCOPE, "directory_version": args.directory_version, "reported_version": args.reported_version,
        "source": args.event_source, "license_reference": args.archive_reference,
        "data_kind": args.expect_data_kind, "sha256": args.sha256,
    }
    if args.confirm_private_archive != (None if args.preview else digest(plan)):
        raise ValueError("Confirm the exact share-event plan")
    protected = (roots.data, roots.strategies, roots.environment, roots.state_path.parent, roots.root / "PrajnaUniverse")
    if any(contains_root(root, args.local_share_events) for root in protected):
        raise ValueError("Supply a licensed share-event file outside managed assets")
    raw = read_local_packet(args.local_share_events, "share-event")
    evidence, reference, _ = _checked(roots.data, raw, plan)
    preview = {
        "scope": _SCOPE, "data_kind": args.expect_data_kind, "status": "planned",
        "plan": plan, "plan_id": digest(plan), "input_bytes": len(raw), "requests": 0,
        "original_events": evidence["original_events"], "revisions": evidence["revisions"],
        "formal_validation_eligible": False,
    }
    if args.preview:
        return preview
    emit({"event": "estimate", **preview})
    archive_membership(roots.data, raw)
    version = archive_pack_receipt(roots.data, evidence)
    emit({"event": "pack", "scope": _SCOPE, "data_kind": args.expect_data_kind, "status": "recorded"})
    return {**evidence, "event_version": version, **reference}
