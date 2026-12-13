"""Research-safe comparisons over checked dated membership exports only."""

from bisect import bisect_right
from collections import Counter
from decimal import Decimal

from prajna_core.data.capital import checked_capital_history, selection_caps
from prajna_core.data.daily_builds import read_build_manifest, read_daily_build
from prajna_core.data.market_versions import membership_source
from prajna_core.data.membership import load_snapshots, select_membership
from prajna_core.market.pit import observed_signal_cutoff
from prajna_core.universe.cycles import directory_identities, export_universe, universe_record
from prajna_core.universe.history import symbol_identity


def _blocked(reason):
    return {"status": "blocked", "reason": reason, "counts": None}


def _coverage(total, observed):
    return {"status": "completed" if total == observed else "partial",
            "observed_count": observed, "missing_count": total - observed}


def _industry(data, record, day, members, cutoff):
    grant = record["authorization"]
    pin = grant.get("industry_snapshot")
    if not pin or pin not in grant["membership_sources"]:
        return _blocked("not_granted")
    try:
        history = load_snapshots(data, pin, record["data_kind"])
    except (OSError, ValueError, RuntimeError):
        return _blocked("restore_pinned_snapshot")
    snapshot = select_membership(history, series="industry", main_symbols=members, day=day, as_of=cutoff.isoformat())
    if not snapshot["decision_eligible"] or not snapshot["members"]:
        return _blocked(snapshot["issues"][0])
    counts = Counter(row["industry"] for row in snapshot["members"])
    return {
        **_coverage(len(members), counts.total()), "counts": dict(counts),
        **{k: snapshot[k] for k in ("taxonomy", "taxonomy_version", "issues", "available_at", "effective_date")},
    }


def _capital(data, record, day, members, cutoff):
    grant = record["authorization"]
    policy = grant.get("cap_distribution")
    if not policy or policy["pin"] not in grant["membership_sources"]:
        return _blocked("not_granted")
    build = read_build_manifest(data, grant["build_id"])
    identities = directory_identities(data, build, require_history=True)
    try:
        raw = membership_source(data, policy["pin"])
        history = checked_capital_history(raw, record["data_kind"], identities)
    except (OSError, ValueError, RuntimeError):
        return _blocked("restore_pinned_capital")
    inputs = read_daily_build(data, grant["build_id"], start=day, end=day, fields=[policy["field"]],
                              symbols=sorted(members), signal_clock=grant["clock"])["rows"]["daily"]
    bars = {r["symbol"]: r for r in inputs}
    bounds = list(map(Decimal, policy["bands"]))
    counts = [0] * (len(bounds) + 1)
    for _, cap, _ in selection_caps(history, day, cutoff, members, bars):
        if cap is not None:
            counts[bisect_right(bounds, Decimal(cap))] += 1
    if not sum(counts):
        return _blocked("no_point_in_time_caps")
    return {
        **_coverage(len(members), sum(counts)), "counts": counts, "bands": policy["bands"],
        "unit": "CNY", "basis": "unadjusted_A_close * total_shares",
    }


def _distributions(data, record, summary):
    """Caller holds the checked record and final member summary for exactly this date."""
    if summary["date"] not in record["development"]:
        raise ValueError("Expected Discovery date")
    if not summary["members"]:
        unavailable = _blocked("selection_blocked" if summary["status"] == "blocked" else "empty_pool")
        return {"industry": unavailable, "total_market_cap": unavailable}
    day = summary["date"]
    cutoff = observed_signal_cutoff(day, record["authorization"]["clock"])
    members = set(summary["members"])
    return {
        "industry": _industry(data, record, day, members, cutoff),
        "total_market_cap": _capital(data, record, day, members, cutoff),
    }


def _change(left, right):
    if not left or "blocked" in (left["status"], right["status"]):
        return None
    a, b = set(left["members"]), set(right["members"])
    common = len(a & b)
    # Unknowns are not exits or entries. No whole-pool ratio on incomplete evidence.
    complete = left["status"] == right["status"] == "completed"
    # An unnamed directory gap cannot be assigned to a particular transition.
    hidden = left["directory_unknown_count"] or right["directory_unknown_count"]
    return {
        "status": "completed" if complete else "partial",
        "added": None if hidden else sorted(b - a - set(left["unknown"])),
        "removed": None if hidden else sorted(a - b - set(right["unknown"])),
        "common_count": common,
        "overlap": common / len(a | b) if complete and (a or b) else None,
        "turnover": len(a ^ b) / (len(a) + len(b)) if complete and (a or b) else None,
    }


def _trace(step, symbol):
    attributes = ("market", "operation", "inputs", "basis", "series", "industry", "id", "from",
                  "field", "op", "value", "order", "take", "rank_scope", "min_listing_days", "reason")
    state = "included" if symbol in step["members"] else "unknown" if symbol in step["unknown"] else "outside"
    return {
        **{k: step[k] for k in attributes if k in step},
        "state": "blocked" if step.get("status") == "blocked" else state,
        "excluded_by": sorted(k for k, v in step.get("excluded_by", {}).items() if symbol in v),
        "missing": sorted(k for k, v in step.get("missing", {}).items() if symbol in v),
        "rank": step.get("ranks", {}).get(symbol),
    }


def _stock(day, summary, symbol):
    selection = day.get("selection", {})
    change = summary["change"]
    event = None
    if change and symbol in (change["added"] or []):
        event = "entry"
    if change and symbol in (change["removed"] or []):
        event = "exit"
    row = next((m for m in day["members"] if m["symbol"] == symbol), None)
    state = "outside_visible_pool"
    if summary["status"] == "blocked":
        state = "blocked"
    elif row:
        state = "included"
    elif symbol in summary["unknown"]:
        state = "unknown"
    elif symbol in selection.get("scope_members", []):
        state = "excluded"
    return {
        "state": state, "event": event, "interval": row,
        "steps": [_trace(s, symbol) for s in selection.get("steps", [])],
    }


def _summary(day):
    evidence = day.get("selection", {})
    gaps = evidence.get("unknown", [])
    unresolved = day["directory_unknown_count"]
    status = "partial" if gaps or unresolved else "completed"
    reason = evidence.get("reason")
    if evidence.get("status") == "blocked" or (status == "partial" and not day["members"]):
        status = "blocked"
        reason = reason or "unresolved_membership"
    return {
        "date": day["date"], "status": status, "reason": reason,
        "members": None if status == "blocked" else sorted(m["symbol"] for m in day["members"]),
        "count": None if status == "blocked" else day["count"],
        "unknown": gaps, "directory_unknown_count": unresolved,
    }


def analyze_universe(roots, name, cycle_id, dates, *, symbol=None, compare_name=None, compare_cycle=None,
                     strategy_id=None, compare_strategy=None):
    """Check the entire request first. No implicit benchmark, preceding observation or future row."""
    if not dates or dates != sorted(set(dates)) or len(dates) > 128:
        raise ValueError("Expected 1–128 distinct chronological Discovery dates")
    if symbol is not None:
        symbol_identity(symbol)
    record = universe_record(roots, name, cycle_id, dates, strategy_id=strategy_id)
    compare = any(value is not None for value in (compare_name, compare_cycle, compare_strategy))
    if compare:
        other = universe_record(roots, compare_name, compare_cycle, dates, strategy_id=compare_strategy)
        left, right = record["authorization"], other["authorization"]
        if left["build_id"] != right["build_id"] or left["clock"] != right["clock"]:
            raise ValueError("Expected an aligned Build and clock")
    days = []
    previous = None
    for date in dates:
        export = export_universe(roots, name, cycle_id, day=date, strategy_id=strategy_id,
                                 include_directory=True)
        day, = export["days"]
        current = _summary(day)
        current.update(_distributions(roots.data, record, current))
        current["change"] = _change(previous, current)
        if symbol is not None:
            current["stock"] = _stock(day, current, symbol)
        if compare:
            peer, = export_universe(roots, compare_name, compare_cycle, day=date,
                                    strategy_id=compare_strategy, include_directory=True)["days"]
            reference = _summary(peer)
            current["peer"] = reference
            current["comparison"] = _change(current, reference)
        days.append(current)
        previous = current
    statuses = {d["status"] for d in days}
    if compare:
        statuses.update(d["peer"]["status"] for d in days)
    status = statuses.pop() if len(statuses) == 1 else "partial"
    return {
        "scope": "development", "data_kind": record["data_kind"], "clock": export["clock"],
        "directory_basis": export["directory_basis"], "full_market_verified": False,
        "evidence_level": "L3", "formal_validation_eligible": False,
        "status": status, "days": days, "quality": "BLOCKED" if status == "blocked" else "WARNING",
    }
