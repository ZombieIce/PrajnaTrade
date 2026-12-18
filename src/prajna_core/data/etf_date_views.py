"""Derive a Discovery-only license window from recorded, fully checked ETF custody."""

from datetime import date, timedelta

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data import etf_handoff as custody
from prajna_core.data.etf_research_grants import PORTFOLIO_DISCOVERY_FIELDS
from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt
from prajna_core.workspace.setup import owner_workspace_reference

MODE = "etf_discovery_date_view_v1"


def _parent_ids(sources):
    parents = sorted(sha256_text(key, "parent ETF handoff") for key in sources)
    if not 1 <= len(parents) <= 64 or len(parents) != len(set(parents)):
        raise custody.ETFHandoffError("Select distinct recorded ETF parent handoffs")
    return parents


def _owner_checkpoint(roots, owner, before_read):
    def checkpoint():
        if before_read is not None:
            before_read()
        if owner_workspace_reference(roots) != owner:
            raise custody.ETFHandoffError("ETF date view belongs to another workspace")
    return checkpoint


def _overlaps(left, right):
    return left["start"] <= right["end"] and right["start"] <= left["end"]


def _derive(roots, selected, sources, owner, before_read):
    """Verify prior custody metadata only. Never check current raw package integrity here."""
    parents = _parent_ids(sources)
    if (selected["data_kind"], selected["archive_reference"]) != ("real", custody.PERSONAL_ARCHIVE):
        raise custody.ETFHandoffError("ETF date views require recorded personal local market custody")
    checkpoint = _owner_checkpoint(roots, owner, before_read)
    logical = selected["interval"]
    wanted = set(selected["etf_symbols"])
    members, closures, outside_objects = {}, set(), set()
    for key in parents:
        checkpoint()
        original = read_pack_receipt(roots.data, key)
        if "date_view" in original["plan"] or not custody._personal(original["plan"]):
            raise custody.ETFHandoffError("ETF date views require original fully verified personal handoffs")
        _, headers, receipts = custody._read_recorded_headers(roots, original, checkpoint)
        parent_plan = original["plan"]
        refs = {r["version_id"]: r for r in parent_plan["field_references"]}
        summaries = {r["version_id"]: r for r in original["field_evidence"]}
        contributes = False
        for shard in original["shards"]:
            version = shard["version_id"]
            native = headers[version]["interval"]
            symbols = set(shard["securities"])
            outside_objects.update(p["sha256"] for p in headers[version]["partitions"]
                                   if p["date"] is None or not logical["start"] <= p["date"] <= logical["end"])
            if not symbols & wanted or not _overlaps(native, logical):
                continue
            start, end = max(native["start"], logical["start"]), min(native["end"], logical["end"])
            limit = parent_plan["interval"]
            if not symbols <= wanted or not limit["start"] <= start <= end <= limit["end"]:
                raise custody.ETFHandoffError(
                    f"ETF {','.join(sorted(symbols))} shard {version} has no approved date view for {start}..{end}"
                )
            member = (headers[version], receipts[version], refs[version], shard, summaries[version])
            if members.setdefault(version, member) != member:
                raise custody.ETFHandoffError("Conflicting ETF parent evidence for the exact shard")
            contributes = True
        if not contributes:
            raise custody.ETFHandoffError("ETF parent does not cover any requested member and dates")
        for ref in parent_plan.get("closed_calendar_refs", ()):
            checkpoint()
            span = custody.verified_closed_interval(roots, ref).to_json()
            if _overlaps(span, logical):
                closures.add(ref)
    pins = sorted(custody._Pin(meta["interval"]["start"], meta["interval"]["end"], version,
                               sorted(shard["securities"]), meta)
                  for version, (meta, _, _, shard, _) in members.items())
    for pin in pins:
        for part in pin.meta["partitions"]:
            day = part["date"]
            if day and logical["start"] <= day <= logical["end"] and part["sha256"] in outside_objects:
                raise custody.ETFHandoffError(
                    f"ETF {','.join(pin.symbols)} shard {pin.version} cannot separate the native object on {day}"
                )
    plan = custody.evidence_plan(custody._plan(list(members), selected), custody.FIELD_EVIDENCE_PURPOSE,
                                 [r for _, _, r, _, _ in members.values()])
    plan = custody._with_closures(plan, sorted(closures))
    plan["date_view"] = {"scope": MODE, "parents": parents, "owner": owner, "fields": list(PORTFOLIO_DISCOVERY_FIELDS)}
    closed = custody._closed_days(roots, plan, checkpoint)
    gaps = custody._holes(plan, pins, closed)
    if gaps:
        raise custody.ETFHandoffError("ETF date view lacks a complete approved exchange calendar or native observations")
    if custody._view_findings(pins, logical, "quarantined"):
        raise custody.ETFHandoffError("ETF date view contains quarantined observations")
    open_days = custody._personal_sessions(pins, logical)
    if not open_days:
        raise custody.ETFHandoffError("ETF date view contains no open sessions")
    opened = set(open_days)
    first, last = (date.fromisoformat(logical[k]) for k in ("start", "end"))
    days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    calendar = {day: ["SSE", "SZSE"] if day in opened else [] for day in days}
    checkpoint()
    report = {
        "scope": plan["scope"], "requests": 0, "data_kind": "real", "status": "recorded", "plan": plan,
        "plan_id": digest(plan), "calendar_sha256": digest(calendar), "exchange_sessions": open_days,
        "coverage_status": "complete", "quarantined": [], "gaps": [], "historical_coverage_verified": False,
        "decision_ready": False, "formal_validation_eligible": False, "shadow_eligible": False,
        "shards": [members[p.version][3] for p in pins], "field_evidence": [members[p.version][4] for p in pins],
        "verification": {"source": "prior_full_handoff", "market_payload_reads": 0},
    }
    if warnings := custody._view_findings(pins, logical, "precision_warnings"):
        report["precision_warnings"] = warnings
    return report, {p.version: members[p.version][0] for p in pins}, {p.version: members[p.version][1] for p in pins}


def read_date_view_headers(roots, stored, before_read):
    plan = stored["plan"]
    view = plan["date_view"]
    selected = custody._selection(plan["etf_symbols"], **plan["interval"], expected_data_kind=plan["data_kind"],
                                  archive_reference=plan["archive_reference"])
    report, headers, receipts = _derive(roots, selected, view["parents"], view["owner"], before_read)
    if digest(report) != digest(stored):
        raise custody.ETFHandoffError("ETF date view no longer matches its exact approved custody")
    return report, headers, receipts


def initialize_date_view(roots, args, selection, before_read):
    if (not (args.preview or args.execute) or args.etf_evidence_purpose is not None or args.source is not None
            or args.etf_field_references is not None or (args.preview and args.confirm_private_archive is not None)):
        raise custody.ETFHandoffError("Preview or confirm an exact ETF date view with recorded parents only")
    owner = owner_workspace_reference(roots)
    report, _, _ = _derive(roots, selection, args.derive_etf_date_view, owner, before_read)
    if args.preview:
        return {**report, "status": "planned", "estimate": {"requests": 0, "market_payload_reads": 0}}
    if report["plan_id"] != args.confirm_private_archive:
        raise custody.ETFHandoffError("Confirm the exact ETF date view plan")
    version = archive_pack_receipt(roots.data, report, before_write=_owner_checkpoint(roots, owner, before_read))
    return {**report, "etf_handoff_version": version}
