"""Pin one declared response to a listed instrument and session. No implementation or cash authority."""

from hashlib import sha256

from prajna_core.contracts.schema import digest, session, sha256_text, text
from prajna_core.data.action_evidence import ACTION_LIMIT, decode_action_packet
from prajna_core.data.daily_package import check_publication_origin
from prajna_core.data.local_evidence import read_local_packet, require_external_original
from prajna_core.data.market_versions import (
    archive_original,
    membership_source,
    read_market_version,
    read_pack_receipt,
    version_report,
)
from prajna_core.workspace.roots import contains_root

_SCOPE = "action_publication_v1"


def _approval(plan):
    return {"scope": "action_input_approval_v1", "status": "prepared", "plan": plan,
            "plan_id": digest(plan), "data_kind": plan["data_kind"]}


def _identity(root, plan, packet):
    pin = plan["directory_version"]
    day, symbol = session(packet["date"], "ex date"), text(packet["symbol"], "symbol")
    version_report(root, pin)
    meta, rows = read_market_version(
        root, pin, columns={"calendar": None, "securities": None}, symbols=[symbol], use_threads=False,
    )
    check_publication_origin(meta, plan["data_kind"])
    if meta["price_basis"] != "unadjusted" or len(rows["securities"]) != 1:
        raise ValueError("Expected one identity on an unadjusted daily version")
    security, = rows["securities"]
    asset = "etf" if packet["unit"] == "CNY/unit" else "stock"
    if (security["security_type"] != asset or day < security["listing"]
            or (security["delisting"] and day >= security["delisting"])
            or not any(r["date"] == day and security["exchange"] in r["open_exchanges"] for r in rows["calendar"])):
        raise ValueError("Action symbol, unit or ex session outside pinned listing")
    return {k: security[k] for k in ("security_type", "exchange", "listing")}


def _inspect(root, plan, raw):
    try:
        packet, _ = decode_action_packet(raw)
        check_publication_origin(packet, plan["data_kind"], plan)
        if packet["source"] == "eastmoney-dividend":
            raise ValueError("Reported dividends are not action notices")
        identity = _identity(root, plan, packet)
    except (KeyError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("Malformed action evidence") from exc
    counts = dict.fromkeys(("proposal", "approved", "implemented", "cancelled"), 0)
    for notice in packet["notices"]:
        counts[notice["status"]] += 1
    response = packet["response"]
    evidence = {
        "scope": _SCOPE, "pack": "actions", "status": "recorded", "requests": 0, "source_assurance": "declaration_only",
        **{k: packet[k] for k in ("schema", "symbol", "date", "data_kind", "source", "license", "unit", "collected_at")},
        "directory_version": plan["directory_version"], "identity": identity, "declared_available_at": packet["available_at"],
        "response": response, "notice_counts": counts, "action_sha256": plan["sha256"],
        "date_only_disclosures": sum(len(n["published"]) == 10 for n in packet["notices"]),
        "plan_id": digest(plan), "approval_id": digest(_approval(plan)), "implementation_verified": False,
        "payment_verified": False, "history_verified": False, "reliable_start": None, "profile_complete": False,
        "formal_validation_eligible": False, "decision_ready": False,
        "recovery": "Verify issuer terms independently; restore exact evidence or approve a new response",
    }
    if not counts["implemented"]:
        reason = "source_" + response if response != "records" else "no_implemented_terms"
        evidence.update(status="partial", reason=reason)
    return evidence


def read_action_publication(root, version, *, allow_partial=False):
    """Trusted operator read only. Missing or non-effective evidence requires explicit review."""
    stored = read_pack_receipt(root, version)
    try:
        if stored["scope"] != _SCOPE:
            raise ValueError("Expected an action publication")
        plan = {"scope": _SCOPE, "source": stored["source"], "license_reference": stored["license"]["reference"],
                "data_kind": stored["data_kind"], "sha256": stored["action_sha256"],
                "directory_version": stored["directory_version"]}
        if read_pack_receipt(root, stored["approval_id"]) != _approval(plan):
            raise ValueError("Mismatched action approval")
        raw = membership_source(root, plan["sha256"])
        evidence = _inspect(root, plan, raw)
        if digest(evidence) != version:
            raise ValueError("Action publication does not match original evidence")
        if evidence["status"] == "partial" and allow_partial is not True:
            raise ValueError("Partial response for explicit review only")
        return {**evidence, "action_version": version}, raw
    except (KeyError, TypeError, RecursionError) as exc:
        raise ValueError("Invalid action publication") from exc


def publish_action(roots, args, emit):
    if args.pack != ["actions"] or any(v is not None for v in (
        args.market, args.start, args.end, args.synthetic_sdk, args.synthetic_sha256, args.timeout,
        args.collector_port, args.reported_version,
    )):
        raise ValueError("Select the actions pack only")
    pins = args.input_source, args.archive_reference, args.expect_data_kind, args.sha256, args.directory_version
    if args.action_version is not None:
        if not args.offline or any(v is not None for v in (*pins, args.confirm_private_archive)):
            raise ValueError("Use only --pack actions, --action-version and --offline")
        return read_action_publication(roots.data, args.action_version, allow_partial=True)[0]
    if not all(pins) or not (args.preview or args.execute):
        raise ValueError("Pin the source, private license, data kind, directory and file digest")
    plan = {"scope": _SCOPE, "source": args.input_source, "license_reference": args.archive_reference,
            "data_kind": args.expect_data_kind, "sha256": args.sha256, "directory_version": args.directory_version}
    if args.confirm_private_archive != (None if args.preview else digest(plan)):
        raise ValueError("Confirm the exact action evidence plan")
    path = args.local_actions
    protected = (roots.data, roots.environment, roots.strategies, roots.state_path.parent, roots.root / "PrajnaUniverse")
    if any(contains_root(root, path) for root in protected):
        raise ValueError("Supply action evidence outside managed assets")
    require_external_original(path)
    raw = read_local_packet(path, "action", limit=ACTION_LIMIT)
    if sha256(raw).hexdigest() != sha256_text(args.sha256, "action"):
        raise ValueError("Invalid action digest")
    evidence = _inspect(roots.data, plan, raw)
    estimate = {"input_bytes": len(raw), "requests": 0, "notices": sum(evidence["notice_counts"].values())}
    if args.preview:
        evidence.pop("approval_id")
        return {**evidence, "status": "planned", "plan": plan, "estimate": estimate}
    context = {"scope": _SCOPE, "data_kind": args.expect_data_kind, "plan_id": digest(plan), "pack": "actions"}
    emit({**context, "event": "estimate", **estimate})
    version = archive_original(roots.data, raw, evidence, _approval(plan), args.sha256)
    emit({**context, "event": "pack", "status": evidence["status"], "action_version": version})
    return {**evidence, "action_version": version}


def diagnose_action(root, version, names, package, symbols, purpose, start, end):
    if purpose != "review" or any(option is not None for option in (names, package, symbols, start, end)):
        raise ValueError("Use --action-version with --purpose review for the exact response only")
    publication, _ = read_action_publication(root, version, allow_partial=True)
    return {
        "scope": "action_inventory", "quality_scope": "action_evidence_only", "status": "completed",
        "data_kind": publication["data_kind"], "action_version": version, "publication": publication,
        "decision_ready": False, "formal_validation_eligible": False,
    }
