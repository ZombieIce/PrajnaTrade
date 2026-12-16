"""An offline Standard inventory of authorized Mainboard inputs, never a Build or complete profile."""

from prajna_core.contracts.schema import digest
from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt
from prajna_core.data.share_publication import read_bound_report, read_share_publication
from prajna_core.data.sourced_packs import read_daily_range

_SCOPE = "standard_mainboard_references_v1"


def _events(root, version):
    evidence, _ = read_share_publication(root, version)
    return {k: evidence[k] for k in (
        "event_version", "approval_id", "data_kind", "source", "license", "source_assurance", "collected_at",
        "directory_version", "first_effective", "last_effective", "original_events", "revisions",
        "missing_total_share_identities", "event_coverage_verified",
    )}


def _compose(roots, collection, events, reports, *, enclosing=None):
    daily = read_daily_range(roots, collection, allow_partial=True, enclosing=enclosing)
    pins = daily["packs"]["daily"]
    shards = {
        pin["version_id"]: {
            "directory_version": pin["version_id"], "interval": spec["interval"],
            "events": None, "report": None, "gaps": [],
        }
        for pin, spec in zip(pins, daily["plan"]["shards"], strict=True)
    }
    for name, versions, read in (("events", events, _events), ("report", reports, read_bound_report)):
        if len(versions) > len(shards) or len(set(versions)) != len(versions):
            raise ValueError("At most one distinct share input per daily shard and type")
        for version in versions:
            evidence = read(roots.data, version)
            shard = shards.get(evidence["directory_version"])
            if not shard or evidence["data_kind"] != daily["data_kind"]:
                raise ValueError("Share input is not bound to this daily collection")
            if shard[name] is not None:
                raise ValueError("Multiple inputs for the same directory and type")
            shard[name] = evidence
    missing = ["etf"]
    for shard in shards.values():
        for name in ("events", "report"):
            item = shard[name]
            if item is None:
                shard["gaps"].append("missing_" + name)
            elif item["missing_total_share_identities"]:
                shard["gaps"].append(name + "_missing_totals")
        if shard["report"] and shard["report"]["missing_fields"]:
            shard["gaps"].append("missing_report_fields")
    for name in ("events", "report"):
        if any(shard[name] is None for shard in shards.values()):
            missing.append(name)
    plan = {
        "scope": _SCOPE, "data_kind": daily["data_kind"], "daily_collection": collection,
        "interval": daily["plan"]["interval"], "source": daily["plan"]["source"],
        "license": daily["retention"], "observation_coverage": daily["observation_coverage"],
        "first_observation": daily["first_observation"], "available_through": daily["available_through"],
        "missing_sessions": daily["missing_sessions"], "status_only_halts": daily.get("status_only_halts", 0),
        "range_unverified_halt_reference_rows": daily["range_unverified_halt_reference_rows"],
        "approval_scope": "references_only", "share_counts": "inventory_only", "shards": list(shards.values()),
    }
    return {
        "scope": _SCOPE, "profile": "standard", "status": "partial", "data_kind": daily["data_kind"],
        "plan": plan, "plan_id": digest(plan), "requests": 0, "profile_complete": False,
        "missing_components": missing, "historical_coverage_verified": False, "reliable_start": None,
        "decision_ready": False, "formal_validation_eligible": False,
        "recovery": "Review shard gaps and publish missing inputs independently; preview and approve a new set",
    }


def read_standard_references(roots, version, *, allow_partial=False, enclosing=None):
    """Verify all content and approvals even on an offline read. No implicit partial consumer."""
    if allow_partial is not True:
        raise ValueError("This reference inventory is partial; explicit review only")
    stored = read_pack_receipt(roots.data, version)
    try:
        if stored["scope"] != _SCOPE:
            raise ValueError("Not a Standard Mainboard reference pack")
        plan = stored["plan"]
        shards = plan["shards"]
        events = [s["events"]["event_version"] for s in shards if s["events"] is not None]
        reports = [s["report"]["version_id"] for s in shards if s["report"] is not None]
        expected = _compose(roots, plan["daily_collection"], events, reports, enclosing=enclosing)
        if digest(expected) != version:
            raise ValueError("Standard references do not match their verified inputs")
        return {**expected, "standard_version": version}
    except (KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError("Invalid Standard references") from exc


def compose_references(roots, args, emit):
    if args.profile not in (None, "standard") or any(v is not None for v in (
        args.pack, args.market, args.start, args.end, args.synthetic_sdk, args.synthetic_sha256,
        args.timeout, args.collector_port, args.archive_reference, args.directory_version,
        args.reported_version, args.sha256, args.input_source, args.expect_data_kind,
    )):
        raise ValueError("Select only Standard reference inputs")
    if args.standard_version is not None:
        if not args.offline or args.share_event_versions or args.share_report_versions or args.confirm_private_archive is not None:
            raise ValueError("Use only --standard-version and --offline")
        return read_standard_references(roots, args.standard_version, allow_partial=True)
    if args.daily_collection is None or not (args.preview or args.execute):
        raise ValueError("Preview or explicitly approve one --daily-collection")
    events, reports = args.share_event_versions or [], args.share_report_versions or []
    result = _compose(roots, args.daily_collection, events, reports)
    estimate = {"requests": 0, "daily_shards": len(result["plan"]["shards"]),
                "event_versions": len(events), "report_versions": len(reports), "new_market_versions": 0}
    if args.confirm_private_archive != (None if args.preview else result["plan_id"]):
        raise ValueError("Confirm the exact Standard reference plan")
    if args.preview:
        return {**result, "status": "planned", "estimate": estimate}
    context = {"scope": _SCOPE, "data_kind": result["data_kind"], "plan_id": result["plan_id"]}
    emit({**context, "event": "estimate", **estimate})
    version = archive_pack_receipt(roots.data, result)
    emit({**context, "event": "pack", "status": "partial", "standard_version": version})
    return {**result, "standard_version": version}
