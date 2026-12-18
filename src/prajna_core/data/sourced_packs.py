"""Plan a selected Mainboard daily range over exact, isolated acquisition shards."""

from argparse import Namespace
from datetime import date, timedelta
from pathlib import Path

from prajna_core.adapters.baostock_daily import BoardRange
from prajna_core.contracts.acquisition import AcquisitionIssue, AcquisitionRejected
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest
from prajna_core.data.acquisition import acquire_daily, read_acquired_daily
from prajna_core.data.init_packs import initialize
from prajna_core.data.market_versions import (
    archive_pack_receipt,
    read_market_version,
    read_pack_receipt,
)

_SHARD_DAYS = 5
_MAX_SHARDS = 8
_SYNTHETIC = "synthetic-baostock-sdk"


def add_options(command, once):
    origin = command.add_mutually_exclusive_group(required=True)
    origin.add_argument("--catalog", type=Path, action=once, help="Trusted local snapshot catalog")
    origin.add_argument("--source", choices=("baostock-public-daily", _SYNTHETIC), action=once)
    origin.add_argument("--standard-source", choices=("baostock-public-daily", _SYNTHETIC), action=once)
    command.add_argument("--standard-transport", choices=("isolated-baostock",), action=once,
                         help="Select the isolated shared transport in a new Standard source plan")
    for name in ("stock-archive-reference", "etf-archive-reference", "stock-collection", "etf-price-version"):
        command.add_argument("--" + name, action=once)
    for name in ("query-budget", "source-time-budget"):
        command.add_argument("--" + name, type=int, action=once)
    origin.add_argument("--local-share-events", type=Path, action=once)
    origin.add_argument("--local-share-report", type=Path, action=once)
    origin.add_argument("--event-version", action=once)
    origin.add_argument("--local-actions", type=Path, action=once, help="Private single-day action response")
    origin.add_argument("--action-version", action=once, help="Review a pinned action response offline")
    origin.add_argument("--local-etf-nav", type=Path, action=once, help="Bound reported ETF unit NAV only")
    origin.add_argument("--nav-version", action=once, help="Verify the pinned unit NAV report offline")
    origin.add_argument("--local-filings", type=Path, action=once, help="Private ordinary-filings-v1 packet")
    origin.add_argument("--filing-version", action=once, help="Verify the pinned filing history offline")
    origin.add_argument("--membership-snapshot", action=once, help="Pin a whole-roster or industry snapshot by SHA-256")
    origin.add_argument("--membership-version", action=once, help="Recheck a typed membership publication")
    origin.add_argument("--daily-collection", action=once, help="Compose verified Mainboard references only")
    origin.add_argument("--standard-version", action=once, help="Recheck a pinned reference pack offline")
    origin.add_argument("--standard-windows", nargs="+", action=once, help="Existing Standard version IDs only")
    origin.add_argument("--history-version", action=once, help="Recheck a pinned history inventory offline")
    origin.add_argument("--publish-etf", nargs="+", action=once, help="Publish verified Minimal ETF shard references")
    origin.add_argument("--derive-etf-date-view", nargs="+", action=once,
                        help="Reuse exact personal ETF handoffs without opening market data")
    origin.add_argument("--etf-handoff-version", action=once, help="Recheck a pinned ETF-only publication offline")
    command.add_argument("--etf-evidence-purpose", action=once, help="Explicit synthetic field evidence review purpose")
    command.add_argument("--etf-field-references", nargs="+", action=once,
                         help="Synthetic native VERSION:RECEIPT:FIELD_EVIDENCE digest per --publish-etf shard")
    origin.add_argument("--publish-standard", action=once, help="Verify a Selected Standard for bounded publication")
    origin.add_argument("--standard-handoff-version", action=once, help="Read a verified Standard handoff offline")
    origin.add_argument("--stock-reference", action=once, help="Review an approved stock reference with ETF prices")
    origin.add_argument("--selected-standard-version", action=once, help="Recheck the exact selected reference set")
    command.add_argument("--etf-symbols", nargs="+", action=once, help="ETF codes for an ETF handoff or Selected Standard inventory")
    command.add_argument("--etf-price-versions", nargs="+", action=once, help="Exact approved Minimal ETF prices")
    command.add_argument("--resume-history", action=once, help="Extend a verified inventory without fetching")
    command.add_argument("--share-event-versions", nargs="+", action=once)
    command.add_argument("--share-report-versions", nargs="+", action=once)
    for name in ("directory-version", "reported-version", "sha256", "input-source"):
        command.add_argument("--" + name, action=once)
    command.add_argument("--expect-data-kind", choices=("synthetic", "replay", "real"), action=once)
    command.add_argument("--market", choices=("cn_main_board",), action=once)
    for name in ("start", "end", "archive-reference", "confirm-private-archive"):
        command.add_argument("--" + name, action=once)
    command.add_argument("--synthetic-sha256", nargs="+", action=once)
    command.add_argument("--synthetic-sdk", type=Path, nargs="+", action=once)
    mode = command.add_mutually_exclusive_group()
    for name in ("preview", "execute", "offline"):
        mode.add_argument("--" + name, action="store_true")


def _slices(args):
    try:
        interval = DateRange(args.start, args.end)
        first = date.fromisoformat(interval.start)
        last = date.fromisoformat(interval.end)
    except (TypeError, ValueError):
        raise AcquisitionRejected(AcquisitionIssue.PLAN_REJECTED) from None
    count = (last - first).days // _SHARD_DAYS + 1
    fixtures = args.source == _SYNTHETIC
    if (
        count > _MAX_SHARDS
        or args.pack != ["daily"]
        or not args.market
        or args.collector_port is not None
        or args.timeout is not None
        or not (args.preview or args.execute or args.offline)
        or len(args.synthetic_sha256 or ()) != (count if fixtures else 0)
        or len(args.synthetic_sdk or ()) != (count if fixtures and args.execute else 0)
    ):
        raise AcquisitionRejected(AcquisitionIssue.PLAN_REJECTED)
    for i in range(count):
        start = first + timedelta(days=i * _SHARD_DAYS)
        end = start + timedelta(days=min((last - start).days, _SHARD_DAYS - 1))
        yield Namespace(
            asset="stock", market=args.market, symbols=None, profile="standard",
            start=start.isoformat(), end=end.isoformat(),
            mode="preview", synthetic_sdk=None,
            synthetic_sha256=args.synthetic_sha256[i] if fixtures else None,
            archive_reference=None, confirm_private_archive=None,
        )


def _preview(roots, args, slices):
    previews = [acquire_daily(roots, shard) for shard in slices]
    estimates = [item["estimate"] for item in previews]
    plan = {
        "scope": "main_board_daily_range_v1", "source": args.source, "market": args.market,
        "interval": {"start": args.start, "end": args.end},
        "shards": [
            {"interval": item["plan"]["interval"], "plan_id": item["plan_id"]}
            for item in previews
        ],
        "fixture_sha256s": args.synthetic_sha256,
        **{key: previews[0]["plan"][key] for key in (
            "upstream", "columns", "endpoint", "adapter", "units", "price_basis", "timezone",
            "policy", "clock", "archive_scope", "frequency",
        )},
    }
    return {
        "scope": plan["scope"], "data_kind": previews[0]["data_kind"],
        "plan": plan, "plan_id": digest(plan), "requested": ["daily"], "profile": "selected",
        "status": "planned", "requests": 0, "retention": "none",
        "formal_validation_eligible": False, "decision_ready": False,
        "estimate": {
            "concurrency": 1, "shards": len(slices),
            "max_attempts": sum(e["attempt_limit"] for e in estimates),
            "max_pages": sum(e["attempt_limit"] * e["max_pages_per_attempt"] for e in estimates),
            "source_budget_seconds": sum(e["command_budget_seconds"] for e in estimates),
            "capture_bytes_limit": sum(e["capture_bytes_limit"] for e in estimates),
        },
    }


def initialize_packs(roots, args, emit):
    if args.local_actions is not None or args.action_version is not None:
        from prajna_core.data.action_publication import publish_action

        return publish_action(roots, args, emit)
    if args.local_etf_nav is not None or args.nav_version is not None:
        from prajna_core.data.nav_publication import publish_nav

        return publish_nav(roots, args, emit)
    if args.local_filings is not None or args.filing_version is not None:
        from prajna_core.data.filing_publication import publish_filings

        return publish_filings(roots, args, emit)
    if args.membership_snapshot is not None or args.membership_version is not None:
        from prajna_core.data.membership_publication import publish_membership

        return publish_membership(roots.data, args, emit)
    if any(v is not None for v in (args.local_share_events, args.local_share_report, args.event_version)):
        from prajna_core.data.share_publication import initialize_events

        return initialize_events(roots, args, emit)
    if any(v is not None for v in (
        args.directory_version, args.reported_version, args.sha256, args.input_source, args.expect_data_kind,
    )):
        raise ValueError("Unexpected share-event parameters")
    if args.catalog is not None:
        if any((args.market, args.start is not None, args.end is not None, args.synthetic_sdk,
                args.synthetic_sha256, args.execute, args.offline,
                args.archive_reference is not None, args.confirm_private_archive is not None)):
            raise ValueError("Do not mix catalog and sourced initialization")
        return initialize(roots.data, args, emit)
    return initialize_sourced_daily(roots, args, emit)


def initialize_sourced_daily(roots, args, emit, *, shared_budget=None):
    """Run one ordered Mainboard plan, with the same trusted budget for every shard."""
    slices = list(_slices(args))
    report = _preview(roots, args, slices)
    if args.preview and args.archive_reference is None and args.confirm_private_archive is None:
        return report
    if args.preview or not args.archive_reference or args.confirm_private_archive != report["plan_id"]:
        raise AcquisitionRejected(AcquisitionIssue.PERMISSION_REJECTED)

    context = {"scope": report["scope"], "data_kind": report["data_kind"]}
    emit({**context, "event": "estimate", **report["estimate"]})
    results = []
    board = BoardRange(report["plan"]["interval"])
    report.update(status="partial", packs={"daily": results})
    for i, shard in enumerate(slices):
        shard.mode = "execute" if args.execute else "offline"
        shard.archive_reference = args.archive_reference
        shard.confirm_private_archive = report["plan"]["shards"][i]["plan_id"]
        if args.synthetic_sdk:
            shard.synthetic_sdk = args.synthetic_sdk[i]
        item = acquire_daily(roots, shard, board_range=board, shared_budget=shared_budget)
        results.append(item)
        requests = report["requests"], item["requests"]
        report["requests"] = None if None in requests else sum(requests)
        emit({
            **context, "event": "pack", "pack": "daily", "processed": i + 1,
            "total": len(slices), "status": item["status"], "plan_id": item["plan_id"],
            "available_through": item.get("coverage", {}).get("available_through"),
        })
        if item["status"] != "recorded":
            return {**report, "status": item["status"], "reason": item["reason"]}
        report["retention"] = item["retention"]
    receipt = _range_receipt(roots.data, report, board)
    if receipt is None:
        return report
    return {**report, "collection_id": archive_pack_receipt(roots.data, receipt)}


def _inspect_range(data_root, results):
    halts = 0
    for item in results:
        missing = item["coverage"]["missing_sessions"]
        if not missing:
            continue
        columns = {"securities": None, "calendar": None, "daily": ["date", "symbol"],
                   "status": ["date", "symbol", "suspended"]}
        # Short halt projections must also exit reliably on macOS (Arrow 26).
        _, rows = read_market_version(data_root, item["version_id"], columns=columns, use_threads=False)
        members = {r["symbol"]: r for r in rows["securities"]}
        expected = {
            (c["date"], symbol) for c in rows["calendar"] for symbol, r in members.items()
            if r["exchange"] in c["open_exchanges"] and r["listing"] <= c["date"]
            and (not r["delisting"] or r["delisting"] > c["date"])
        }
        absent = expected - {(r["date"], r["symbol"]) for r in rows["daily"]}
        suspended = {(r["date"], r["symbol"]) for r in rows["status"] if r["suspended"] is True}
        # The adapter also strips flat placeholders with explicitly zero
        # volume. A missing-volume counter alone cannot classify these keys.
        if len(absent) != missing or absent != suspended or missing != item["coverage"]["suspended_rows"]:
            return {"reason": "missing_daily_observations"}
        halts += missing
    if halts:
        return {"status_only_halts": halts, "reason": "status_only_halts", "observation_coverage": "partial"}
    return {"status": "completed", "observation_coverage": "reported_directory"}


def _range_receipt(data_root, report, board):
    report.update(board.evidence())
    if "reason" in report:
        return None
    results = report["packs"]["daily"]
    report.update(
        first_observation=results[0]["coverage"]["first_observation"],
        available_through=results[-1]["coverage"]["available_through"],
        missing_sessions=sum(item["coverage"]["missing_sessions"] for item in results),
        **_inspect_range(data_root, results),
    )
    if "observation_coverage" not in report:
        return None
    # Publication identity must not depend on per-invocation retries, worker
    # telemetry, or whether a version was just loaded from the archive.
    pins = [
        {key: item[key] for key in ("plan_id", "request_id", "version_id")}
        for item in results
    ]
    receipt = {key: value for key, value in report.items()
               if key not in {"packs", "requests", "estimate"}}
    receipt.update(packs={"daily": pins})
    return receipt


def read_daily_range(roots, collection_id: str, *, allow_partial: bool = False, enclosing=None,
                     expected_plan_id=None, expected_retention=None):
    """Trusted, read-only consumer seam. Never choose latest or accept partial by default."""
    stored = read_pack_receipt(roots.data, collection_id)
    try:
        plan = stored["plan"]
        if plan["source"] not in (_SYNTHETIC, "baostock-public-daily") or plan["market"] != "cn_main_board":
            raise ValueError("Not a Mainboard daily collection")
        if ((expected_plan_id is not None and stored["plan_id"] != expected_plan_id)
                or (expected_retention is not None and stored["retention"] != expected_retention)):
            raise ValueError("Daily collection is outside the requested source plan or grant")
        args = Namespace(
            source=plan["source"], market=plan["market"], pack=["daily"],
            start=plan["interval"]["start"], end=plan["interval"]["end"],
            synthetic_sha256=plan["fixture_sha256s"], synthetic_sdk=None,
            collector_port=None, timeout=None, preview=False, offline=True, execute=False,
        )
        slices = list(_slices(args))
        report = _preview(roots, args, slices)
        if report["plan_id"] != stored["plan_id"] or digest(plan) != report["plan_id"]:
            raise ValueError("Incorrect range plan")
        results = []
        board = BoardRange(plan["interval"], enclosing=enclosing)
        for shard, pin in zip(slices, plan["shards"], strict=True):
            shard.mode = "offline"
            shard.archive_reference = stored["retention"]["reference"]
            shard.confirm_private_archive = pin["plan_id"]
            item = read_acquired_daily(roots, shard, board_range=board)
            if item["status"] != "recorded":
                raise ValueError("Missing licensed range evidence")
            results.append(item)
        report.update(status="partial", packs={"daily": results}, retention=results[0]["retention"])
        expected = _range_receipt(roots.data, report, board)
        if expected is None or digest(expected) != collection_id:
            raise ValueError("Mismatch with verified range")
        if expected["status"] != "completed" and allow_partial is not True:
            raise ValueError("Partial observations require explicit opt-in")
        return expected
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid range evidence") from exc
