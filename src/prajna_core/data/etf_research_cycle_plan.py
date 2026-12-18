"""Pure calendar/first-anchor split from already authenticated native metadata."""

from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import date, timedelta

from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.development import research_cut
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff


def _exchange_sessions(stored, headers):
    # The authenticated exchange calendar can predate all listings.
    # A quote or status union alone cannot prove that open-day prefix.
    sessions = stored["exchange_sessions"]
    if not isinstance(sessions, list) or sessions != sorted(set(sessions)):
        raise ValueError("Expected unique ordered ETF exchange sessions")
    shards = {item["version_id"]: item["securities"] for item in stored["shards"]}
    if shards.keys() != headers.keys() or len(shards) != len(stored["shards"]):
        raise ValueError("Missing ETF calendar shard")
    logical = stored["plan"]["interval"]
    for version, header in headers.items():
        bounds = header["interval"]
        expected = Counter()
        for security in shards[version].values():
            start = bisect_left(sessions, max(bounds["start"], security["listing"]))
            stop = bisect_right(sessions, bounds["end"])
            if security["delisting"] is not None:
                stop = min(stop, bisect_left(sessions, security["delisting"]))
            absent = set(security.get("missing_dates", [])) - set(security.get("suspended_dates", []))
            isolated = header.get("acquisition", {}).get("coverage", {}).get("quarantined", [])
            absent.difference_update(row["session"] for row in isolated)
            expected.update(day for day in sessions[start:stop] if day not in absent)
        status = {p["date"]: p["count"] for p in header["partitions"] if p["table"] == "status"
                  and logical["start"] <= p["date"] <= logical["end"]}
        if status != dict(expected):
            raise ValueError("ETF status coverage differs from the exchange calendar")
    return set(sessions)


def checked_calendar(stored, headers):
    """Derive the shared native ETF calendar only if its published digest proves it."""
    interval = DateRange(**stored["plan"]["interval"])
    if sorted(headers) != stored["plan"]["versions"]:
        raise ValueError("Missing native ETF calendar references")
    observed = _exchange_sessions(stored, headers) if stored["plan"]["data_kind"] == "real" else {
        part["date"]
        for manifest in headers.values() for part in manifest["partitions"]
        if part["table"] == "status" and interval.start <= part["date"] <= interval.end
    }
    first, last = date.fromisoformat(interval.start), date.fromisoformat(interval.end)
    days = ((first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1))
    calendar = {day: ["SSE", "SZSE"] if day in observed else [] for day in days}
    if not observed <= calendar.keys() or digest(calendar) != stored["calendar_sha256"]:
        raise ValueError("Cannot prove the ETF calendar from native partition headers")
    return [{"date": day, "open_exchanges": venues} for day, venues in calendar.items()]


def scoped_sessions(calendar, selection):
    """Use only authorized sessions whose original Shanghai decision boundary has elapsed."""
    instant, settled_through = settlement_bound(selection["as_of"])
    clock = observed_signal_clock()
    return [
        row["date"] for row in calendar
        if row["open_exchanges"] and selection["start"] <= row["date"] <= min(selection["end"], settled_through)
        and observed_signal_cutoff(row["date"], clock) <= instant
    ]


def plan_split(days, required, *, warmup, evidence, inherited_validation=None):
    """Inspect only the ordered metadata prefix needed to find the first joint eligible anchor."""
    if type(warmup) is not int or warmup < 0 or not required or sorted(set(days)) != list(days):
        raise ValueError("Invalid ETF cycle calendar, expected fields or warmup")
    blocking = []
    consecutive = 0
    for index, day in enumerate(days):
        prior = days[index - 1] if consecutive else None
        admitted, issues = evidence(day, prior)
        missing = required - admitted
        conflicts = [{"symbol": s, "reason": issue} for s, issue in sorted(issues.items())
                     if issue == "missing_event_evidence"]
        # A covered halt can continue a priced warmup, including its
        # transition into scoring. It cannot supply the first common price
        # or an opening quote; execution still requires its own evidence.
        covered = prior is not None and all(issues.get(s) == "confirmed_halt" for s, _ in missing)
        if conflicts or (missing and not covered):
            blocking.append({
                "session": day, "missing": [{"symbol": symbol, "field": field} for symbol, field in sorted(missing)],
                **({"session_issues": conflicts} if conflicts else {}),
            })
            consecutive = 0
            continue
        consecutive += 1
        if consecutive <= warmup:
            continue
        remainder = days[index:]
        if len(remainder) < 2:
            return {"status": "partial", "reason": "insufficient_post_anchor_sessions"}
        if inherited_validation is not None:
            # Caller supplies only authenticated, jointly visible Discovery
            # sessions. Never split that shortened intersection a second time.
            if not inherited_validation or remainder[-1] >= inherited_validation[0]:
                raise ValueError("Invalid inherited ETF boundary")
            return {"status": "planned", "warmup": days[index - warmup:index],
                    "development": remainder, "validation": inherited_validation}
        cut = research_cut(remainder)
        return {
            "status": "planned", "warmup": days[index - warmup:index], "development": remainder[:cut],
            "validation": remainder[cut:],
        }
    return {"status": "partial", "reason": "no_common_point_in_time_start", "blocking": blocking}
