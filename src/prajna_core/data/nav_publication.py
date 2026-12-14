"""Publish a pinned reported unit NAV inventory without conveying trading authority."""

from hashlib import sha256

from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.acquisition import read_minimal_etf_handoff
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.daily_package import check_publication_origin, daily_close, package_instant
from prajna_core.data.local_evidence import read_local_packet, require_external_original
from prajna_core.data.market_versions import (
    archive_original,
    membership_source,
    read_market_version,
    read_pack_receipt,
)
from prajna_core.data.pack_snapshot import inspect_pack
from prajna_core.workspace.roots import contains_root

_SCOPE = "nav_publication_v1"
_IDENTITY = ("security_type", "board", "exchange", "listing", "delisting", "delisting_announced_at")


def _approval(plan):
    return {"scope": "nav_input_approval_v1", "status": "prepared", "plan": plan,
            "plan_id": digest(plan), "data_kind": plan["data_kind"]}


def _bind_price(roots, plan, dimensions, calendar, interval, settled):
    pin = plan["price_version"]
    price = read_minimal_etf_handoff(roots, pin)
    kind = plan["data_kind"]
    if price["data_kind"] != kind or price["plan"]["price_basis"] != "unadjusted":
        raise ValueError("Expected an unadjusted price acquisition of the same data kind")
    symbol = dimensions["symbol"]
    span = DateRange(**interval)
    meta, quotes = read_market_version(
        roots.data, pin, interval=span, symbols=[symbol], use_threads=False,
        columns={"calendar": None, "securities": None, "daily": ["date", "symbol"]},
    )
    check_publication_origin(meta, kind)
    key = {name: dimensions[name] for name in _IDENTITY}
    if (len(quotes["securities"]) != 1
            or key != {name: quotes["securities"][0][name] for name in _IDENTITY}):
        raise ValueError("NAV identity does not match the pinned price acquisition")
    # The date-less calendar partition includes the full price acquisition.
    # Compare exact NAV dates only; daily partitions are already range-clipped.
    opens = {r["date"]: r["open_exchanges"] for r in quotes["calendar"]
             if span.start <= r["date"] <= span.end}
    exchange, listing, delisting = key["exchange"], key["listing"], key["delisting"]
    for item in calendar:
        day = item["date"]
        if day not in opens or (exchange in opens[day]) != (exchange in item["open_exchanges"]):
            raise ValueError("NAV calendar does not match the pinned exchange sessions")
    expected = {day for day, exchanges in opens.items()
                if exchange in exchanges and listing <= day <= settled and (delisting is None or day < delisting)}
    coverage = {
        "version_id": pin, "plan_id": price["plan_id"], "request_id": price["request_id"],
        "source": meta["source"], "source_assurance": price["source_assurance"], "license": meta["license"],
        "price_basis": meta["price_basis"], "collected_at": meta["collected_at"],
        "acquisition_interval": meta["interval"], "gap_interval": interval,
        "missing_dates": sorted(expected - {row["date"] for row in quotes["daily"]}),
    }
    return key, expected, coverage


def _inspect(roots, plan, raw):
    try:
        meta, rows, summary, _ = inspect_pack(raw, "nav", plan["source"], plan["data_kind"])
        check_publication_origin(meta, plan["data_kind"], plan)
        interval = meta["interval"]
        if len(rows["securities"]) != 1 or len(rows["calendar"]) > 366:
            raise ValueError("Select one ETF and at most 366 calendar days")
        _, settled = settlement_bound(meta["collected_at"])
        stamps = {r["date"]: package_instant(r["available_at"], "NAV available_at")
                  for r in rows["observations"]}
        if any(stamp < daily_close(day) or day > settled for day, stamp in stamps.items()):
            raise ValueError("Final NAV declaration predates the Shanghai close or has no settled session")
        identity, expected, price = _bind_price(
            roots, plan, rows["securities"][0], rows["calendar"], interval, settled,
        )
        if not stamps.keys() <= expected:
            raise ValueError("NAV dates are outside the approved ETF calendar")
    except (TypeError, RecursionError, OverflowError, KeyError) as exc:
        raise ValueError("Malformed reported NAV packet or price evidence") from exc
    return {
        "scope": _SCOPE, "pack": "nav", "status": "partial", "reason": "reported_unit_nav_only",
        "requests": 0, "source_assurance": "declaration_only",
        **{k: meta[k] for k in ("schema", "convention", "data_kind", "source", "license", "collected_at",
                               "price_basis", "interval", "units")},
        "symbol": rows["securities"][0]["symbol"], "identity": identity, "price": price,
        "nav_sha256": plan["sha256"], "plan_id": digest(plan), "approval_id": digest(_approval(plan)),
        "first_observation": summary["first_observation"], "available_through": summary["available_through"],
        "latest_declared_availability": max(stamps.values()).isoformat(), "declared_clocks_only": True,
        "nav_missing_dates": sorted(expected - stamps.keys()),
        "unsupported_fields": ["etf_shares", "etf_size", "etf_tracking_index", "etf_conversion_history",
                               "etf_dividend_history"],
        "coverage_verified": False, "reliable_start": None, "profile_complete": False,
        "decision_ready": False, "formal_validation_eligible": False,
        "recovery": "Restore exact evidence or preview and approve a separately verified NAV packet",
    }


def read_nav_publication(roots, version, *, allow_partial=False):
    """Only an opt-in operator can recheck exact NAV and price dependencies."""
    if allow_partial is not True:
        raise ValueError("Reported NAV is for explicit review only")
    stored = read_pack_receipt(roots.data, version)
    try:
        if stored["scope"] != _SCOPE:
            raise ValueError("Expected a reported NAV publication")
        plan = {
            "scope": _SCOPE, "source": stored["source"], "license_reference": stored["license"]["reference"],
            "data_kind": stored["data_kind"], "sha256": stored["nav_sha256"],
            "price_version": stored["price"]["version_id"],
        }
        if read_pack_receipt(roots.data, stored["approval_id"]) != _approval(plan):
            raise ValueError("Mismatched NAV approval")
        raw = membership_source(roots.data, plan["sha256"])
        evidence = _inspect(roots, plan, raw)
        if digest(evidence) != version:
            raise ValueError("NAV version does not match original evidence")
        return {**evidence, "nav_version": version}
    except (TypeError, RecursionError, KeyError) as exc:
        raise ValueError("Invalid NAV publication") from exc


def publish_nav(roots, args, emit):
    if args.pack != ["nav"] or any(option is not None for option in (
        args.market, args.start, args.end, args.synthetic_sdk, args.synthetic_sha256, args.timeout,
        args.collector_port, args.reported_version,
    )):
        raise ValueError("Select the NAV pack only")
    pins = args.input_source, args.archive_reference, args.expect_data_kind, args.sha256, args.directory_version
    if args.nav_version is not None:
        if not args.offline or any(v is not None for v in (*pins, args.confirm_private_archive)):
            raise ValueError("Use only --pack nav, --nav-version and --offline")
        return read_nav_publication(roots, args.nav_version, allow_partial=True)
    if not all(pins) or not (args.preview or args.execute):
        raise ValueError("Pin the NAV source, private license, data kind, digest and exact price version")
    plan = {"scope": _SCOPE, "source": args.input_source, "license_reference": args.archive_reference,
            "data_kind": args.expect_data_kind, "sha256": args.sha256, "price_version": args.directory_version}
    if args.confirm_private_archive != (None if args.preview else digest(plan)):
        raise ValueError("Confirm the exact NAV publication plan")
    path = args.local_etf_nav
    protected = (roots.data, roots.environment, roots.strategies, roots.state_path.parent, roots.root / "PrajnaUniverse")
    if any(contains_root(root, path) for root in protected):
        raise ValueError("Supply NAV evidence outside managed assets")
    require_external_original(path)
    raw = read_local_packet(path, "NAV")
    if sha256(raw).hexdigest() != sha256_text(args.sha256, "NAV"):
        raise ValueError("Invalid NAV digest")
    evidence = _inspect(roots, plan, raw)
    estimate = {"input_bytes": len(raw), "requests": 0}
    if args.preview:
        evidence.pop("approval_id")
        return {**evidence, "status": "planned", "plan": plan, "estimate": estimate}
    context = {"scope": _SCOPE, "data_kind": args.expect_data_kind, "plan_id": digest(plan), "pack": "nav"}
    emit({**context, "event": "estimate", **estimate})
    version = archive_original(roots.data, raw, evidence, _approval(plan), args.sha256)
    emit({**context, "event": "pack", "status": "partial", "nav_version": version})
    return {**evidence, "nav_version": version}


def diagnose_nav(roots, version, names, package, symbols, purpose, start, end):
    if (purpose != "review" or names not in (None, ["etf_nav"]) or package not in (None, "etf")
            or any(v is not None for v in (symbols, start, end))):
        raise ValueError("Use --nav-version with --purpose review for its exact NAV scope")
    report = read_nav_publication(roots, version, allow_partial=True)
    return {
        "scope": "reported_nav_inventory", "quality_scope": "reported_unit_nav_only", "status": "completed",
        "data_kind": report["data_kind"], "nav_version": version, "publication": report,
        "decision_ready": False, "formal_validation_eligible": False,
    }
