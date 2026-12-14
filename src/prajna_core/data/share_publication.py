"""Licensed local evidence only. Original share events and reports never substitute for each other."""

from hashlib import sha256

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_package import check_local_origin, check_source_license, package_instant
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.market_versions import (
    archive_share_events,
    import_pack,
    membership_source,
    read_field_version,
    read_market_version,
    read_pack_receipt,
    share_approval,
    version_report,
)
from prajna_core.data.pack_snapshot import inspect_pack, snapshot_summary
from prajna_core.data.share_events import decode_share_events
from prajna_core.workspace.roots import contains_root

_EVENTS = "share_event_publication_v1"
_REPORT = "share_report_publication_v1"


def _directory(root, plan):
    version = plan["directory_version"]
    version_report(root, version)
    # Like historical_directory, avoid Arrow 26 pool shutdown hangs on macOS.
    manifest, rows = read_market_version(
        root, version, columns={"securities": None, "calendar": None}, use_threads=False,
    )
    _origin(manifest, plan["data_kind"])
    members = {r["symbol"]: r for r in rows["securities"] if r["security_type"] == "stock" and r["board"] == "main"}
    return members, {r["date"]: r["open_exchanges"] for r in rows["calendar"]}


def _reference(meta, rows, kind, members, calendar, *, plan=None):
    _origin(meta, kind, plan)
    if (meta["pack"] != "universe"
            or meta["convention"] != "reported-total-v1" or meta["price_basis"] != "reported_snapshot"):
        raise ValueError("Expected a separately reported universe reference")
    for row in rows["securities"]:
        member = members.get(row["symbol"])
        if not member or any(member[k] != row[k] for k in ("exchange", "listing", "board", "security_type", "delisting")):
            raise ValueError("Reported identity does not match the directory")
    if any(calendar.get(c["date"]) != c["open_exchanges"] for c in rows["calendar"]):
        raise ValueError("Reported dates are not in the pinned calendar")
    return {
        "basis": "reported_snapshot", "decision_input": False, "source_assurance": "declaration_only",
        "source": meta["source"], "license": meta["license"], "collected_at": meta["collected_at"],
        "independence_verified": False,
    }


def _origin(meta, kind, plan=None):
    # Old catalog versions remain readable on their own. Binding one here
    # checks its own declaration, not the unrelated event supplier's pins.
    check_source_license(meta)
    package_instant(meta["collected_at"], "collected_at")
    source, grant = meta["source"], meta["license"]["reference"]
    if "quarantined" in (source.casefold(), grant.casefold()):
        raise ValueError("Quarantined share input")
    check_local_origin(meta, plan["source"] if plan else source,
                       plan["license_reference"] if plan else grant, kind)
    if kind != "synthetic" and source.casefold() in {
        "prajna-invented-events", "prajna-invented-filings", "fixture-board", "synthetic",
        "synthetic-capital", "synthetic-universe", "synthetic-financial", "synthetic-index",
        "synthetic-industry", "synthetic-actions", "synthetic-nav", "invented-index-and-industry",
    }:
        raise ValueError("Synthetic example cannot provide real share evidence")


def _original(raw, plan, members):
    packet, groups = decode_share_events(raw, plan["data_kind"], members)
    _origin(packet, plan["data_kind"], plan)
    if not groups:
        raise ValueError("No versioned share events")
    # An optional reference never changes event identity or fills absent events.
    return {
        "scope": _EVENTS, "status": "recorded", "plan_id": digest(plan), "data_kind": plan["data_kind"],
        "approval_id": digest(share_approval(plan)),
        "schema": packet["schema"], "source": packet["source"], "source_assurance": "declaration_only",
        "license": packet["license"], "units": packet["units"], "collected_at": packet["collected_at"],
        "event_sha256": plan["sha256"], "directory_version": plan["directory_version"],
        "original_events": len(groups), "revisions": sum(len(chain) - 1 for chain in groups.values()),
        "retrospective_rows": sum(1 for row in packet["events"] if row["basis"] == "retrospective"),
        "first_effective": min(key[2] for key in groups), "last_effective": max(key[2] for key in groups),
        "missing_total_share_identities": len(members.keys() - {s for s, f, _ in groups if f == "total_shares"}),
        "decision_ready": False, "event_coverage_verified": False, "formal_validation_eligible": False,
    }, packet


def read_share_publication(root, event_version, *, reported_version=None):
    """Trusted operator read only. Unpack the original evidence, not a daily or PIT projection."""
    stored = read_pack_receipt(root, event_version)
    if not isinstance(stored, dict) or stored.get("scope") != _EVENTS:
        raise ValueError("Not a share-event version")
    try:
        plan = {
            "scope": _EVENTS, "sha256": stored["event_sha256"], "directory_version": stored["directory_version"],
            "source": stored["source"], "license_reference": stored["license"]["reference"],
            "data_kind": stored["data_kind"],
        }
        if read_pack_receipt(root, stored["approval_id"]) != share_approval(plan):
            raise ValueError("Mismatched event authorization")
        members, calendar = _directory(root, plan)
        raw = membership_source(root, plan["sha256"])
        evidence, packet = _original(raw, plan, members)
        if digest(evidence) != event_version:
            raise ValueError("Share-event version mismatch")
        if reported_version is not None:
            version_report(root, reported_version)
            meta, rows = read_field_version(root, reported_version, dimensions_only=True)
            reference = _reference(meta, rows, plan["data_kind"], members, calendar)
            evidence["reported_reference"] = {"version_id": reported_version, **reference}
        return {**evidence, "event_version": event_version}, packet
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid share-event evidence") from exc


def initialize_events(roots, args, emit):
    if args.pack != ["universe"] or any(v is not None for v in (
        args.market, args.start, args.end, args.synthetic_sdk, args.synthetic_sha256,
        args.timeout, args.collector_port,
    )):
        raise ValueError("Select only the local universe evidence package")
    pins = (args.sha256, args.input_source, args.expect_data_kind, args.directory_version, args.archive_reference)
    if args.event_version is not None:
        if not args.offline or any(v is not None for v in (*pins, args.confirm_private_archive)):
            raise ValueError("Use --offline with a pinned event version")
        report, _ = read_share_publication(roots.data, args.event_version, reported_version=args.reported_version)
        return report
    if not all(pins) or args.reported_version is not None or not (args.preview or args.execute):
        raise ValueError("Supply the directory, source, kind, digest and archival license for one input")
    scope = _EVENTS if args.local_share_events is not None else _REPORT
    plan = {
        "scope": scope, "directory_version": args.directory_version, "source": args.input_source,
        "license_reference": args.archive_reference, "data_kind": args.expect_data_kind, "sha256": args.sha256,
    }
    if args.confirm_private_archive != (None if args.preview else digest(plan)):
        raise ValueError("Confirm the exact share evidence plan")
    path = args.local_share_events or args.local_share_report
    protected = (roots.data, roots.strategies, roots.environment, roots.state_path.parent, roots.root / "PrajnaUniverse")
    if any(contains_root(root, path) for root in protected):
        raise ValueError("Supply licensed share evidence outside managed assets")
    raw = read_local_packet(path, "share evidence")
    if sha256(raw).hexdigest() != sha256_text(plan["sha256"], "share evidence digest"):
        raise ValueError("Invalid share evidence digest")
    members, calendar = _directory(roots.data, plan)
    context = {"scope": scope, "data_kind": args.expect_data_kind, "plan_id": digest(plan),
               "formal_validation_eligible": False}
    preview = {**context, "status": "planned", "plan": plan, "input_bytes": len(raw), "requests": 0}
    if scope == _EVENTS:
        evidence, _ = _original(raw, plan, members)
        preview.update(original_events=evidence["original_events"], revisions=evidence["revisions"])
    else:
        try:
            meta, rows, summary, fingerprint = inspect_pack(raw, "universe", args.input_source, args.expect_data_kind)
        except (KeyError, TypeError, RecursionError, OverflowError, UnicodeError) as exc:
            raise ValueError("Invalid share report") from exc
        reference = _reference(meta, rows, args.expect_data_kind, members, calendar, plan=plan)
        preview.update(counts=meta["counts"], **summary)
    if args.preview:
        return preview
    emit({"event": "estimate", **preview})
    if scope == _EVENTS:
        event_version = archive_share_events(roots.data, raw, evidence, share_approval(plan))
        result = {**evidence, "event_version": event_version}
    else:
        stored = import_pack(roots.data, raw, name="universe", source=args.input_source,
                             data_kind=args.expect_data_kind, scope_sha256=fingerprint, expected_sha256=args.sha256,
                             share_plan=plan)
        evidence = {**context, **reference, **summary, "status": "recorded", "directory_version": args.directory_version,
                    "version_id": stored["version_id"], "package_sha256": args.sha256}
        result = {**evidence, "approval_id": stored["share_approval_id"], "receipt_id": stored["share_approval_id"]}
    emit({"event": "pack", **context, "status": "recorded"})
    return result


def read_bound_report(root, version):
    """Reference metadata only. A legacy catalog snapshot has no directory-bound approval."""
    if "share_directory_version" not in version_report(root, version):
        raise ValueError("Supply an independently approved --local-share-report version")
    meta, rows = read_field_version(root, version)
    directory = meta["share_directory_version"]
    members, calendar = _directory(root, {"directory_version": directory, "data_kind": meta["data_kind"]})
    reference = _reference(meta, rows, meta["data_kind"], members, calendar)
    totals = {row["symbol"] for row in rows["observations"] if row["field"] == "total_shares"}
    return {
        **reference, "directory_version": directory, "approval_id": meta["share_approval_id"],
        "version_id": version, "data_kind": meta["data_kind"], **snapshot_summary(meta, rows),
        "missing_fields": sorted({"total_shares", "total_market_cap", "circulating_a_shares"} - meta["units"].keys()),
        "missing_total_share_identities": len(members.keys() - totals),
    }
