"""Offline operator maintenance for pinned Minimal ETF inputs; no transport or query grant."""

from argparse import Namespace
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.daily_package import package_instant

ETF_JOB = "etf_update_job_v1"


class _Maintenance(NamedTuple):
    approval: dict
    plan: dict
    scope: dict
    versions: list[str]
    cutoff: datetime
    bound: str
    explicit: DateRange | None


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
    command.add_argument("--etf-job-until", action=once,
                         help="Opt into the shared offline queue (synthetic fixture-v1 only); exclusive ISO deadline with zone")
    mode = command.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--execute", action="store_true")


def check_options(args):
    required = (args.etf_symbols, args.start, args.end, args.through, args.expect_data_kind, args.archive_reference)
    if not args.etf_handoff:
        if any(v is not None for v in (*required, args.confirm_private_archive, args.add_versions, args.etf_job_until)) or (
            args.preview or args.execute
        ):
            raise ValueError("ETF handoff options cannot be used with a catalog")
        return
    scheduling = args.enqueue or args.trigger is not None or args.schedule_at is not None
    if (args.pack != "etf" or not all(required)
            or (scheduling and (not args.execute or args.etf_job_until is None))
            or args.timeout is not None or args.collector_port is not None
            or not (args.preview or args.execute) or (args.recheck and args.through != args.end)):
        raise ValueError("Use an exact offline ETF scope and opt in explicitly for scheduling")


def _deadline(args):
    if args.etf_job_until is None:
        return None
    # A local deadline can constrain an existing grant, never issue or renew one.
    # Native real references have no machine-verifiable expiry/revocation service.
    if args.expect_data_kind != "synthetic" or args.archive_reference != "fixture-v1":
        raise ValueError("ETF queue requires renewable synthetic evidence")
    deadline = package_instant(args.etf_job_until, "ETF job deadline").astimezone(UTC)
    if datetime.now(UTC) >= deadline:
        raise ValueError("ETF job expired")
    if args.schedule_at is not None and settlement_bound(args.schedule_at)[0] >= deadline:
        raise ValueError("Schedule before the exclusive ETF deadline")
    return deadline.isoformat()


def update_etf(roots, args):
    try:
        if not args.etf_handoff or args.catalog is not None:
            raise ValueError("Choose an ETF handoff, not a catalog")
        check_options(args)
        if args.etf_job_until is not None and not args.preview:
            raise ValueError("Timed maintenance requires the shared worker")
        return _update(roots, args, None, _calendar)
    except (KeyError, AttributeError, TypeError, RecursionError, OverflowError) as error:
        raise ValueError("Invalid ETF update evidence") from error


def _calendar(root, version, before_read):
    from prajna_core.data.market_versions import read_market_version

    _, rows = read_market_version(
        root, version, columns={"calendar": None}, use_threads=False, before_read=before_read,
    )
    return {c["date"]: c["open_exchanges"] for c in rows["calendar"]}


def etf_batch(roots):
    # One wake, one physical data root, at most eight jobs of 64 immutable pins.
    # Share only the audit projection, never authorization, coverage or publication.
    calendars = {}

    def run(job, checkpoint):
        hits = loads = 0

        def read(root, version, before_read):
            nonlocal hits, loads
            key = root, version
            if key in calendars:
                hits += 1
                return calendars[key]
            projection = _calendar(root, version, before_read)
            loads += 1
            if len(calendars) < 8 * 64:
                calendars[key] = projection
            return projection

        try:
            result = _update(roots, _job_args(job), checkpoint, read)
        except (KeyError, TypeError, AttributeError, RecursionError, OverflowError) as error:
            raise ValueError("Invalid ETF job evidence") from error
        return {**result, "audit_shards_loaded": loads, "audit_shards_reused": hits}

    return run


def _verified_sessions(root, shards, cutoff, calendar_reader, before_read):
    from prajna_core.data.calendar_preview import check_calendar
    from prajna_core.data.etf_handoff import ETF_OBSERVATION_FIELDS

    calendar = {}
    for shard in shards:
        if tuple(sorted(shard["last_evidence_at"])) != ETF_OBSERVATION_FIELDS:
            raise ValueError("Unexpected maintenance fields")
        if any(package_instant(v, key) > cutoff for key, v in shard["last_evidence_at"].items()):
            raise ValueError("ETF field beyond requested evidence clock")
        if before_read is not None:
            before_read()  # Also check before consuming a shared projection.
        calendar.update(calendar_reader(root, shard["version_id"], before_read))
    check_calendar(calendar)
    return [d for d in sorted(calendar) if calendar[d]]


def _prepare(roots, args):
    from prajna_core.data.etf_handoff import ETF_OBSERVATION_FIELDS, preflight_etf_increment
    from prajna_core.data.standard_selection import selected_etf_symbols

    scope = dict(symbols=selected_etf_symbols(args.etf_symbols), start=args.start, end=args.end,
                 expected_data_kind=args.expect_data_kind, archive_reference=args.archive_reference)
    cutoff, bound = settlement_bound(args.as_of)
    explicit = DateRange(*args.recheck) if args.recheck else None
    if explicit and not args.start <= explicit.start <= explicit.end <= args.end:
        raise ValueError("Recheck only the authorized base history")
    additions = sorted(args.add_versions or [])
    plan = {"scope": "etf_increment_v1", "purpose": "offline_coverage_audit", "base": args.base,
            **scope, "fields": list(ETF_OBSERVATION_FIELDS), "through": args.through, "additions": additions, "as_of": cutoff.isoformat(),
            "recheck": args.recheck, "monthly": args.monthly}
    deadline = _deadline(args)
    approval = plan if deadline is None else {
        **plan, "scope": ETF_JOB, "job_until": deadline,
        "pack": "etf", "data_kind": args.expect_data_kind, "formal_validation_eligible": False,
    }
    if args.confirm_private_archive != (None if args.preview else digest(approval)):
        raise ValueError("Confirm the exact ETF maintenance plan")
    versions = preflight_etf_increment(roots, args.base, through=args.through, additions=additions,
                                      as_of=args.as_of, **scope)
    return _Maintenance(approval, plan, scope, versions, cutoff, bound, explicit)


def etf_job_request(roots, args):
    """Admission checks native headers, not payloads. Repeated on resume and dispatch."""
    try:
        check_options(args)
        if not args.etf_handoff or not args.execute or not args.etf_job_until:
            raise ValueError("Expected approved offline ETF job")
        approval = _prepare(roots, args).approval
        return {**approval, "approval_id": args.confirm_private_archive}
    except (KeyError, AttributeError, TypeError, RecursionError, OverflowError) as error:
        raise ValueError("Invalid ETF job evidence") from error


def revalidate_etf_job(roots, job):
    """Do not let a failed or cancelled subscription rejoin after its authority lapses."""
    try:
        etf_job_request(roots, _job_args(job))
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
        raise ValueError("Invalid or expired ETF job evidence") from error


def _job_args(job):
    """Restore only the pinned operator contract. No transport or new authority."""
    approval = {k: v for k, v in job.items() if k != "approval_id"}
    if not job["job_until"] or digest(approval) != job["approval_id"]:
        raise ValueError("Invalid timed ETF approval")
    args = Namespace(
        etf_handoff=True, catalog=None, pack=job["pack"], base=job["base"], etf_symbols=job["symbols"],
        start=job["start"], end=job["end"], through=job["through"], as_of=job["as_of"],
        expect_data_kind=job["expected_data_kind"], archive_reference=job["archive_reference"],
        add_versions=job["additions"], recheck=job["recheck"], monthly=job["monthly"],
        preview=False, execute=True, confirm_private_archive=job["approval_id"], etf_job_until=job["job_until"],
        timeout=None, collector_port=None, enqueue=False, trigger=None, schedule_at=None,
    )
    check_options(args)
    return args


def _update(roots, args, checkpoint, calendar_reader):
    from prajna_core.data.etf_handoff import incremental_shard_checks

    with incremental_shard_checks():
        return _checked_update(roots, args, checkpoint, calendar_reader)


def _checked_update(roots, args, checkpoint, calendar_reader):
    from prajna_core.data.etf_handoff import initialize_etf_handoff, read_etf_handoff
    from prajna_core.data.market_versions import archive_pack_receipt
    from prajna_core.data.update_packs import audit_window

    approval, plan, scope, versions, cutoff, bound, explicit = _prepare(roots, args)

    def check(*, publishing=False):
        if checkpoint is not None:
            checkpoint(publishing=publishing)
        if args.etf_job_until is not None:
            _deadline(args)

    before_read = check if args.etf_job_until is not None else None
    base = read_etf_handoff(roots, args.base, **scope, before_read=before_read)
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
        candidate = initialize_etf_handoff(roots, request, None, before_read=before_read)
        if candidate["status"] == "partial":
            missing = [
                {"version_id": shard["version_id"], "symbol": symbol, "dates": dates}
                for shard in candidate["shards"] for symbol, coverage in shard["securities"].items()
                if (dates := sorted(set(coverage["missing_dates"]) - set(coverage["suspended_dates"])))
            ]
            check()
            return {**report, "status": "partial", "gaps": candidate["gaps"], "missing_quotes": missing,
                    "recovery": candidate["recovery"]}

    sessions = _verified_sessions(roots.data, candidate["shards"], cutoff, calendar_reader, before_read)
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
        check()
        return {**report, "scope": approval["scope"], "status": "planned", "plan": approval, "plan_id": digest(approval)}
    if not hit:
        request.preview, request.execute = False, True
        request.confirm_private_archive = candidate["plan_id"]
        check()
        # The publisher emits after its final complete revalidation, before accepting
        # publication. Once admitted the immutable commit must finish, even across sleep.
        candidate = initialize_etf_handoff(
            roots, request, lambda event: check(publishing=True), before_read=before_read,
        )
    else:
        check(publishing=True)
    report.update(status="completed", etf_handoff_version=candidate["etf_handoff_version"])
    return {**report, "receipt_id": archive_pack_receipt(roots.data, report)}
