"""Historical, operator-only main-board audit over a pinned interval directory."""

from pathlib import Path

from prajna_core.contracts.data import DateRange
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.daily_package import package_instant
from prajna_core.data.market_versions import audit_partitions, field_clock, read_market_version


def field_visible(row, key, cutoff):
    stamp, received = field_clock(row, key)
    return package_instant(stamp, "available_at") <= cutoff and (
        not received or package_instant(received, "collected_at") <= cutoff
    )


def _flags(row, cutoff):
    result, stamps = {}, {}
    for key in ("st", "suspended", "delisting_period"):
        result[key] = None
        if row is not None and field_visible(row, key, cutoff):
            result[key] = row[key]
            stamps[key] = field_clock(row, key)[0]
    return {**result, "status_available_at": stamps}


def _quotes(root, version, day, cutoff, securities):
    # Bounded by securities plus one partition. A suspension placeholder may
    # be a reported close, never evidence of an actual trade or delisting.
    # Only display a declared trade endpoint in this window if the
    # corresponding positive volume is already visible. Outside the window
    # the directory is the only source, so label these dates review-only.
    start = version["interval"]["start"]
    endpoints = {
        (item["symbol"], item[key]) for item in securities for key in ("first_trade", "last_trade")
        if item[key] and start <= item[key] <= day
    }
    spans, today = {}, {}
    for _, date, rows in audit_partitions(
        root, version, start, day, tables={"daily"}, with_clocks=True, use_threads=False,
    ):
        for row in rows:
            symbol = row["symbol"]
            if (symbol, date) in endpoints and row["volume"] and field_visible(row, "volume", cutoff):
                endpoints.remove((symbol, date))
            if not field_visible(row, "close", cutoff):
                continue
            first, last = spans.get(symbol, (date, date))
            spans[symbol] = min(date, first), max(date, last)
            if date == day:
                today[symbol] = "volume_unknown"
                if field_visible(row, "volume", cutoff):
                    today[symbol] = "reported" if row["volume"] else "zero_volume"
    return spans, today, endpoints


def visible_notice(stamp, day, cutoff):
    if stamp is None:
        return None
    # The caller checks the exchange is open. Date-only disclosures cannot
    # inform that day's decision even when queried after close.
    visible = stamp < day if len(stamp) == 10 else package_instant(stamp, "announcement") <= cutoff
    return stamp if visible else None


def _identity(item, day, cutoff, span, missing):
    announcement = visible_notice(item["delisting_announced_at"], day, cutoff)
    first, last = item["first_trade"], item["last_trade"]
    if (item["symbol"], first) in missing:
        first = None
    if (item["symbol"], last) in missing:
        last = None
    end = item["delisting"] if announcement else None
    return {
        **{k: item[k] for k in ("symbol", "exchange", "board", "security_type", "listing")},
        "listing_announced_at": visible_notice(item["listing_announced_at"], day, cutoff),
        "first_trade": first if first and first <= day else None,
        "last_trade": last if end and day >= end else None,
        "first_quote": span[0], "last_quote": span[1],
        "delisting": end, "delisting_announced_at": announcement,
    }


def directory_day(data_root: Path, version_id: str, *, day: str, as_of: str, table: str):
    """Resolve one settled historical session and its identities for a trusted operator."""
    cutoff = package_instant(as_of, "as_of")
    _, bound = settlement_bound(as_of)
    if day != cutoff.date().isoformat() or day > bound:
        raise ValueError("Expected the session's own settled Shanghai cutoff")
    # Keep both short-lived reads serial. On macOS, Arrow 26 can hang in
    # ThreadPool::Shutdown after the CLI has already produced its output.
    version, rows = read_market_version(
        data_root, version_id, interval=DateRange(day, day), with_clocks=True, use_threads=False,
        columns={"calendar": None, "securities": None, table: None},
    )
    if version.get("directory_basis") != "historical_intervals":
        raise ValueError("Expected a historical interval directory, not an unqualified security list")
    opened = {c["date"]: c["open_exchanges"] for c in rows["calendar"]}.get(day)
    if not opened or day > settlement_bound(version["collected_at"])[1]:
        raise ValueError("Expected a settled open date in the pinned directory")
    return version, rows, opened, cutoff


def read_directory(data_root: Path, version_id: str, *, day: str, as_of: str) -> dict:
    """Return effective identities in the declared shard, never a full-market certification."""
    version, rows, opened, cutoff = directory_day(data_root, version_id, day=day, as_of=as_of, table="status")
    spans, today, missing = _quotes(data_root, version, day, cutoff, rows["securities"])
    status = {row["symbol"]: row for row in rows["status"]}
    members, retired, unresolved = [], [], []
    effective_count = 0
    for item in rows["securities"]:
        if day < item["listing"] or item["exchange"] not in opened:
            continue
        symbol = item["symbol"]
        identity = _identity(item, day, cutoff, spans.get(symbol, (None, None)), missing)
        if item["delisting"] and day >= item["delisting"]:
            if identity["delisting_announced_at"] is not None:
                retired.append(identity)
            else:
                unresolved.append({"symbol": symbol, "reason": "delisting_notice_unavailable"})
            continue
        effective_count += 1
        if identity["listing_announced_at"] is None:
            unresolved.append({"symbol": symbol, "reason": "listing_notice_unavailable"})
        else:
            members.append({
                **identity, **_flags(status.get(symbol), cutoff),
                "quote_state": today.get(symbol, "missing"),
            })
    return {
        "scope": "historical_directory", "status": "completed", "data_kind": version["data_kind"],
        "version_id": version_id, "source": version["source"], "date": day, "as_of": cutoff.isoformat(),
        "members": members, "retired": retired, "member_count": len(members),
        "effective_count": effective_count, "trade_dates_use": "review_only",
        "unresolved": unresolved, "open_exchanges": opened,
        "unknown_count": {k: sum(m[k] is None for m in members) for k in ("st", "suspended", "delisting_period")},
        "full_market_verified": False, "formal_validation_eligible": False,
    }
