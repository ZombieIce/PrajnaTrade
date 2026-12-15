"""Operator-only daily and sparse snapshot range audits."""

from argparse import Namespace

from prajna_core.contracts.data import DateRange
from prajna_core.data.calendar_preview import check_calendar, settlement_bound
from prajna_core.data.daily_package import package_instant
from prajna_core.data.init_packs import load_update
from prajna_core.data.market_versions import (
    archive_pack_receipt,
    audit_partitions,
    publish_range,
    read_field_version,
    read_market_version,
    require_range_input,
    verify_dated_partitions,
)


def _calendar(rows):
    return {r["date"]: r["open_exchanges"] for r in rows["calendar"]}


def _sessions(calendar, bound):
    return [day for day, opened in sorted(calendar.items()) if opened and day <= bound]


def audit_window(prior, cursor, latest, monthly):
    """Select the same trading-session sample for catalog and Minimal handoff updates."""
    expanded = monthly or latest[:7] != prior[max(cursor - 1, 0)][:7]
    return ("monthly" if expanded else "daily"), prior[max(0, cursor - (20 if expanded else 5)):cursor]


def _trailing_gap(base, before, calendar, prior):
    """Do not treat an initializer's calendar as a successful update cursor.

    Reverse counts are a conservative lower bound for the overlap, not a
    statement of continuous coverage. Verify actual rows and halts below.
    """
    if "daily" not in before:
        return len(prior)
    sizes = {(part["table"], part["date"]): part["count"] for part in base["partitions"]}
    for i in range(len(prior) - 1, -1, -1):
        day = prior[i]
        expected = sum(
            item["exchange"] in calendar[day]
            and item["listing"] <= day
            and (not item["delisting"] or item["delisting"] > day)
            for item in before["securities"]
        )
        if all(sizes.get((table, day), 0) == expected for table in ("daily", "status")):
            return i + 1
    return 0


def _missing(rows, calendar, days):
    bars = {(r["date"], r["symbol"]) for r in rows["daily"]}
    status = {(r["date"], r["symbol"]): r for r in rows["status"]}
    for day in days:
        for item in rows["securities"]:
            if item["exchange"] not in calendar[day] or item["listing"] > day:
                continue
            if item["delisting"] and item["delisting"] <= day:
                continue
            key = day, item["symbol"]
            if key not in status:
                yield {"date": day, "symbol": item["symbol"], "table": "status"}
            if key not in bars and not status.get(key, {}).get("suspended"):
                yield {"date": day, "symbol": item["symbol"], "table": "daily"}


def _blocked(root, report, reason):
    report.update(
        status="partial",
        reason=reason,
        recovery="Supply a verified snapshot covering the requested sessions and retry against the same base",
    )
    return {**report, "receipt_id": archive_pack_receipt(root, report)}


def _events(report, after, start, end, available_end):
    # A late release can refer to an earlier effective session. Carry whole,
    # verified event partitions only, never patch individual vendor rows.
    extra = set()
    evidence = []
    count = 0
    for row in after["observations"]:
        day = row["date"]
        public = package_instant(row["available_at"], "available_at").date().isoformat()
        axes = []
        if start <= day <= end:
            axes.append("effective")
        if start <= public <= available_end:
            axes.append("available_at")
            if not start <= day <= end:
                extra.add(day)
        if axes:
            count += 1
            if count <= 100:
                evidence.append(
                    {k: v for k, v in row.items() if k != "value"} | {"matched_by": axes}
                )
    report.update(coverage="reported_events_only", events=evidence, event_count=count)
    return extra


def _row_map(rows, table, start, end, event_days):
    return {
        (r["date"], r["symbol"], r.get("field")): r
        for r in rows[table]
        if start <= r["date"] <= end or r["date"] in event_days
    }


def _audit(report, before, after, start, end, base, event_days, edits):
    checked = {(p["table"], p["date"]): p.get("checked_at", base["collected_at"])
               for p in base["partitions"]}
    changes = []
    count = 0
    for table in ("daily", "status") if "daily" in before else ("observations",):
        old = _row_map(before, table, start, end, event_days)
        new = _row_map(after, table, start, end, event_days)
        if old.keys() - new.keys():
            return "would_drop_evidence"
        for key, row in new.items():
            prior = old.get(key)
            if row == prior:
                continue
            if prior:
                previous = package_instant(checked[table, key[0]], "checked_at")
                if package_instant(row["available_at"], "availability") <= previous:
                    return "revision_clock"
            if prior or key[0] <= report["previous_settled"] or key[0] in event_days:
                if table != "observations":
                    edits.setdefault((table, key[0]), []).append((prior, row))
                count += 1
                if count <= 100:
                    changes.append(
                        {
                            "table": table,
                            "date": key[0],
                            "symbol": key[1],
                            "field": key[2],
                            "change": "revision" if prior else "backfill",
                            "available_at": row["available_at"],
                        }
                    )
    report.update(changes=changes, change_count=count)
    return None


def update_pack(root, args, *, checkpoint=None):
    now, bound = settlement_bound(args.as_of)
    explicit = DateRange(*args.recheck) if args.recheck else None
    reader = read_market_version if args.pack in ("daily", "etf") else read_field_version
    dimensions = (
        {"columns": {"calendar": None, "securities": None}}
        if reader == read_market_version
        else {"dimensions_only": True}
    )
    base, before = reader(root, args.base, **dimensions)
    require_range_input(base)  # Recheck queued jobs submitted by an earlier operator.
    verify_dated_partitions(root, base)
    previous, prior_bound = settlement_bound(base["collected_at"])
    old = _calendar(before)
    prior = _sessions(old, base.get("checked_through", prior_bound))
    if not prior or previous > now:
        raise ValueError("Base needs a settled session and collection by the requested clock")
    if explicit and (explicit.start < min(old) or explicit.end > prior[-1]):
        raise ValueError("Recheck must be inside settled base history")
    catalog, imported = load_update(root, Namespace(**{**vars(args), "pack": [args.pack]}), checkpoint)
    report = {
        "scope": "pack_update",
        "data_kind": base["data_kind"],
        "source": base["source"],
        "pack": args.pack,
        "base": args.base,
        "catalog_sha256": catalog,
        "as_of": now.isoformat(),
        "query_bound": bound,
        "previous_settled": prior[-1],
        "formal_validation_eligible": False,
        "latest_settled": None,
    }
    if imported["status"] != "recorded":
        return _blocked(root, {**report, "failure": imported}, "import_failed")
    patch, after = reader(root, imported["version_id"])
    collected, patch_bound = settlement_bound(patch["collected_at"])
    if not previous <= collected <= now:
        raise ValueError("Collection outside requested time")
    if any(
        base.get(k) != patch.get(k)
        for k in ("data_kind", "units", "source", "license", "pack", "convention")
    ):
        raise ValueError("Incompatible snapshot metadata")
    if before["securities"] != after["securities"]:
        raise ValueError("Different security identities")
    new = _calendar(after)
    if any(old[k] != new[k] for k in old.keys() & new.keys()):
        raise ValueError("Exchange calendar conflict")
    earliest = min(old)
    calendar = old if explicit else old | {k: v for k, v in new.items() if k >= earliest}
    check_calendar(calendar)
    report.update(
        patch_version=imported["version_id"],
        available_through=imported["available_through"],
        fallback=imported["fallback"],
        rejected_sources=imported["attempts"][:-1],
        collected_at=patch["collected_at"],
    )
    if explicit:
        audit = [d for d in prior if explicit.start <= d <= explicit.end]
        if not audit:
            raise ValueError("Recheck contains no settled session")
        catch_up, mode = [], "recheck"
        start, end, watermark = explicit.start, explicit.end, prior[-1]
    else:
        if max(calendar) < bound:
            return _blocked(root, report, "calendar_incomplete")
        sessions = _sessions(calendar, bound)
        cursor = _trailing_gap(base, before, old, prior)
        catch_up = sessions[cursor:]
        mode, audit = audit_window(prior, cursor, sessions[-1], args.monthly)
        start, end = (audit or catch_up)[0], sessions[-1]
        watermark = end
    report.update(
        mode=mode, latest_settled=(catch_up or audit)[-1], catch_up=catch_up, audit_sessions=audit
    )
    days = after.get("daily", after.get("observations"))
    report["available_through"] = max(
        (r["date"] for r in days if start <= r["date"] <= min(end, patch_bound)), default=None
    )
    if min(new) > start or max(new) < end or patch_bound < end:
        return _blocked(root, report, "insufficient_range")
    event_days = set()
    available_end = end if explicit else now.date().isoformat()
    if "daily" in after:
        report["coverage"] = "daily_audit_range"
        missing = []
        count = 0
        for count, gap in enumerate(_missing(after, calendar, audit + catch_up), 1):
            if count <= 100:
                missing.append(gap)
        if count:
            return _blocked(
                root, {**report, "missing": missing, "missing_count": count}, "missing_sessions"
            )
    else:
        event_days = _events(report, after, start, end, available_end)
        if not event_days <= calendar.keys():
            return _blocked(root, report, "event_outside_calendar")
    for table, day, rows in audit_partitions(root, base, start, end):
        if not start <= day <= end and day not in event_days:
            if any(
                start
                <= package_instant(row["available_at"], "availability").date().isoformat()
                <= available_end
                for row in rows
            ):
                return _blocked(root, report, "would_drop_evidence")
            continue
        # A replacement must include each previously recorded key. Bound
        # history materialization by the single checked incoming shard.
        if len(before[table]) + len(rows) > len(after[table]):
            return _blocked(root, report, "would_drop_evidence")
        before[table].extend(rows)
    edits = {}
    if reason := _audit(report, before, after, start, end, base, event_days, edits):
        return _blocked(root, report, reason)
    if checkpoint:
        checkpoint(publishing=True)
    merged = [{"date": k, "open_exchanges": v} for k, v in sorted(calendar.items())]
    if not report["change_count"] and watermark == prior[-1] and calendar == old:
        version_id = args.base
    else:
        version_id = publish_range(root, base, patch, merged, start, end, watermark, event_days, edits)
    report.update(status="completed", version_id=version_id, reused=version_id == args.base)
    # Transfer diagnostics vary on an offline replay; the logical audit does not.
    return {
        **report,
        "receipt_id": archive_pack_receipt(root, report),
        "input_reused": imported["attempts"][-1].get("reused", False),
        "attempts": imported["attempts"],
    }
