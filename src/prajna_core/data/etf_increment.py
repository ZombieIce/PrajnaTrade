"""Offline operator maintenance for pinned Minimal ETF inputs; no transport or query grant."""

from argparse import Namespace
from pathlib import Path

# This operator can verify exactly the original Minimal observation fields.
_FIELDS = ("amount", "close", "high", "low", "open", "previous_close", "suspended", "volume")


def add_options(command, once):
    source = command.add_mutually_exclusive_group(required=True)
    source.add_argument("--catalog", type=Path, action=once, help="Trusted local snapshot catalog")
    source.add_argument("--etf-handoff", action="store_true", help="Offline update of a pinned Minimal ETF handoff")
    command.add_argument("--etf-symbols", nargs="+", action=once)
    command.add_argument("--start", action=once, help="First calendar date of the pinned handoff")
    command.add_argument("--end", action=once, help="Last calendar date of the pinned handoff")
    command.add_argument("--through", action=once, help="Inclusive authorized target end")
    command.add_argument("--expect-data-kind", choices=("synthetic", "real"), action=once)
    command.add_argument("--archive-reference", action=once)
    command.add_argument("--confirm-private-archive", action=once)
    command.add_argument("--add-versions", action=once, nargs="+", help="Minimal ETF extension shards only")
    mode = command.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--execute", action="store_true")


def check_options(args):
    required = (args.etf_symbols, args.start, args.end, args.through, args.expect_data_kind, args.archive_reference)
    if not args.etf_handoff:
        if any(v is not None for v in (*required, args.confirm_private_archive, args.add_versions)) or (
            args.preview or args.execute
        ):
            raise ValueError("ETF handoff options cannot be used with a catalog")
        return
    if (args.pack != "etf" or not all(required) or args.enqueue
            or any(v is not None for v in (args.trigger, args.schedule_at, args.timeout, args.collector_port))
            or not (args.preview or args.execute) or (args.recheck and args.through != args.end)):
        raise ValueError("Use an exact ETF maintenance scope, offline without scheduling or transport")


def update_etf(roots, args):
    try:
        if not args.etf_handoff or args.catalog is not None:
            raise ValueError("Choose an ETF handoff, not a catalog")
        check_options(args)
        return _update(roots, args)
    except (KeyError, AttributeError, TypeError, RecursionError, OverflowError) as error:
        raise ValueError("Invalid ETF update evidence") from error


def _verified_sessions(root, shards, cutoff):
    from prajna_core.data.calendar_preview import check_calendar
    from prajna_core.data.daily_package import package_instant
    from prajna_core.data.market_versions import read_market_version

    calendar = {}
    for shard in shards:
        if tuple(sorted(shard["last_evidence_at"])) != _FIELDS:
            raise ValueError("Unexpected maintenance fields")
        if any(package_instant(v, key) > cutoff for key, v in shard["last_evidence_at"].items()):
            raise ValueError("ETF field beyond requested evidence clock")
        _, rows = read_market_version(root, shard["version_id"], columns={"calendar": None}, use_threads=False)
        calendar.update({c["date"]: c["open_exchanges"] for c in rows["calendar"]})
    check_calendar(calendar)
    return [d for d in sorted(calendar) if calendar[d]]


def _update(roots, args):
    from prajna_core.contracts.data import DateRange
    from prajna_core.contracts.schema import digest
    from prajna_core.data.calendar_preview import settlement_bound
    from prajna_core.data.etf_handoff import (
        initialize_etf_handoff,
        preflight_etf_increment,
        read_etf_handoff,
    )
    from prajna_core.data.market_versions import archive_pack_receipt
    from prajna_core.data.standard_selection import selected_etf_symbols
    from prajna_core.data.update_packs import audit_window

    scope = dict(symbols=selected_etf_symbols(args.etf_symbols), start=args.start, end=args.end,
                 expected_data_kind=args.expect_data_kind, archive_reference=args.archive_reference)
    cutoff, bound = settlement_bound(args.as_of)
    explicit = DateRange(*args.recheck) if args.recheck else None
    if explicit and not args.start <= explicit.start <= explicit.end <= args.end:
        raise ValueError("Recheck only the authorized base history")
    additions = sorted(args.add_versions or [])
    plan = {"scope": "etf_increment_v1", "purpose": "offline_coverage_audit", "base": args.base,
            **scope, "fields": list(_FIELDS), "through": args.through, "additions": additions, "as_of": cutoff.isoformat(),
            "recheck": args.recheck, "monthly": args.monthly}
    if args.confirm_private_archive != (None if args.preview else digest(plan)):
        raise ValueError("Confirm the exact ETF maintenance plan")
    versions = preflight_etf_increment(roots, args.base, through=args.through, additions=additions,
                                      as_of=args.as_of, **scope)
    base = read_etf_handoff(roots, args.base, **scope)
    hit = args.through == args.end
    report = {"scope": plan["scope"], "plan": plan, "requests": 0, "query_bound": bound,
              "data_kind": base["data_kind"], "formal_validation_eligible": False, "decision_ready": False,
              "historical_coverage_verified": False, "revision_scan": "not_supported", "reused": hit}
    candidate = base
    if not hit:
        # Only the existing #355 publisher can create an expanded handoff. It rechecks immutable
        # acquisitions, exact calendars, identities and required fields over the entire selection.
        request = Namespace(etf_symbols=scope["symbols"], start=args.start, end=args.through,
                            expect_data_kind=args.expect_data_kind, archive_reference=args.archive_reference,
                            etf_handoff_version=None, publish_etf=versions, preview=True, execute=False,
                            confirm_private_archive=None, profile=None, pack=None, collector_port=None, timeout=None,
                            market=None, synthetic_sha256=None, synthetic_sdk=None, input_source=None,
                            directory_version=None, reported_version=None, sha256=None, resume_history=None,
                            share_event_versions=None, share_report_versions=None, etf_price_versions=None)
        candidate = initialize_etf_handoff(roots, request, None)
        if candidate["status"] == "partial":
            missing = [
                {"version_id": shard["version_id"], "symbol": symbol, "dates": dates}
                for shard in candidate["shards"] for symbol, coverage in shard["securities"].items()
                if (dates := sorted(set(coverage["missing_dates"]) - set(coverage["suspended_dates"])))
            ]
            return {**report, "status": "partial", "gaps": candidate["gaps"], "missing_quotes": missing,
                    "recovery": candidate["recovery"]}

    sessions = _verified_sessions(roots.data, candidate["shards"], cutoff)
    prior = [day for day in sessions if day <= args.end]
    if explicit:
        mode, audit = "recheck", [day for day in prior if explicit.start <= day <= explicit.end]
        if not audit:
            raise ValueError("Recheck contains no eligible ETF session")
    else:
        mode, audit = audit_window(prior, len(prior), sessions[-1], args.monthly)
    report.update(mode=mode, audit_sessions=audit, catch_up=sessions[len(prior):], previous_settled=prior[-1],
                  checked_through=audit[-1] if explicit else sessions[-1], plan_id=digest(plan))
    if args.preview:
        return {**report, "status": "planned"}
    if not hit:
        request.preview, request.execute = False, True
        request.confirm_private_archive = candidate["plan_id"]
        candidate = initialize_etf_handoff(roots, request, lambda event: None)
    report.update(status="completed", etf_handoff_version=candidate["etf_handoff_version"])
    return {**report, "receipt_id": archive_pack_receipt(roots.data, report)}
