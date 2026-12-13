"""Dated membership tests, never a tradability or execution model."""

import operator
from bisect import bisect_left
from collections import defaultdict
from decimal import Decimal

from prajna_core.data.daily_builds import read_daily_build
from prajna_core.data.membership import load_snapshots, select_membership
from prajna_core.market.pit import observed_signal_cutoff


def _observations(data, grant, day, scope):
    fields = grant["selection"]["fields"]
    inputs = defaultdict(dict)
    if fields and scope:
        rows = read_daily_build(
            data, grant["build_id"], start=day, end=day, fields=fields, symbols=sorted(scope),
            signal_clock=grant["clock"],
        )["rows"]
        for table in ("daily", "status"):
            for row in rows[table]:
                inputs[row["symbol"]].update(row)
    return inputs


def _filtered(step, main, inputs, projection, day, start):
    excluded, missing = defaultdict(list), defaultdict(list)
    sessions = {venue: [d for d in projection["dev_calendar"]
                        if d <= day and venue in projection["open_exchanges"][d]]
                for venue in ("SSE", "SZSE")}
    for symbol, row in main.items():
        for flag in step["exclude"]:
            value = inputs[symbol].get(flag)
            if value is None:
                missing[flag].append(symbol)
            elif value:
                excluded[flag].append(symbol)
        venue_days = sessions[row["exchange"]]
        listing = row["effective_from"]
        if len(venue_days) - bisect_left(venue_days, listing) < step["min_listing_days"]:
            # Earlier listings have a lower bound only, not a proven short life.
            reasons = missing if listing < start else excluded
            reasons["listing_days"].append(symbol)
    rejected = {symbol for symbols in excluded.values() for symbol in symbols}
    unknown = {symbol for symbols in missing.values() for symbol in symbols} - rejected
    return {
        **step, "members": sorted(main.keys() - rejected - unknown), "unknown": sorted(unknown),
        "excluded_count": len(rejected), "overlap_count": sum(map(len, excluded.values())) - len(rejected),
        "excluded_by": dict(excluded), "missing": dict(missing),
    }


def _combine(step, reports):
    # A candidate is known in or out only if both possible completions agree.
    left, right = (reports[i] for i in step["inputs"])
    a, b = set(left["members"]), set(right["members"])
    possible_a, possible_b = a | set(left["unknown"]), b | set(right["unknown"])
    if step["operation"] == "union":
        kept, possible = a | b, possible_a | possible_b
    elif step["operation"] == "intersection":
        kept, possible = a & b, possible_a & possible_b
    else:  # Complement is explicitly relative to the left (within) input.
        kept, possible = a - possible_b, possible_a - b
    return {**step, "members": sorted(kept), "unknown": sorted(possible - kept),
            "overlap_count": len(a & b), "removed": sorted(a - possible)}


def _condition(step, inputs, scope):
    compare = {"eq": operator.eq, "lt": operator.lt, "le": operator.le, "gt": operator.gt, "ge": operator.ge}
    threshold = step["value"]
    if isinstance(threshold, str):
        threshold = Decimal(threshold)
    kept, missing = [], []
    for symbol in sorted(scope):
        value = inputs[symbol].get(step["field"])
        if value is None:
            missing.append(symbol)
        elif compare[step["op"]](Decimal(value) if isinstance(value, str) else value, threshold):
            kept.append(symbol)
    return {**step, "members": kept, "unknown": missing}


def _snapshot(history, step, main, day, clock):
    series = step.get("index", "industry")
    result = select_membership(
        history, series=series, day=day, main_symbols=main, max_age_days=step["max_age_days"],
        as_of=observed_signal_cutoff(day, clock).isoformat(),
    )
    rows = result.pop("members")
    selected = sorted(r["symbol"] for r in rows if series != "industry" or r["industry"] == step["industry"])
    result["snapshot_match_count"] = result.pop("member_count")
    if series == "industry":
        result["industry"] = step["industry"]
    if result["quality"] == "BLOCKED" or "incomplete_index_roster" in result["issues"]:
        unknown = sorted(main.keys() - set(selected))
    else:
        unknown = result.get("missing_symbols", [])
    return {**result, "series": series, "members": selected, "unknown": unknown}


def select_day(data, grant, projection, day, members, steps, references):
    """Trusted execution only, after checking the exact dated grant. No archive leaves this process."""
    if day not in projection["dev_calendar"]:
        raise ValueError("Expected a Discovery date")
    scope = {r["symbol"] for r in members}
    inputs = _observations(data, grant, day, scope)
    main = {r["symbol"]: r for r in members if projection["boards"][r["symbol"]] == "main"}
    reports = []
    # Decode each authorized archive once and retain just its dated reports.
    grouped = defaultdict(list)
    for index, step in enumerate(steps):
        if "snapshots" in step:
            grouped[step["snapshots"]].append(index)
    snapshots = {}
    for identity, indexes in grouped.items():
        if identity not in grant["membership_sources"]:
            raise ValueError("Unknown membership source")
        history = load_snapshots(data, identity, projection["data_kind"])
        for index in indexes:
            snapshots[index] = _snapshot(history, steps[index], main, day, grant["clock"])
        del history
    for index, step in enumerate(steps):
        if "operation" in step:
            report = _combine(step, reports)
        elif "universe" in step:
            rows = references[step["version"]]
            report = {"basis": "referenced_membership", "members": sorted(r["symbol"] for r in rows),
                      "unknown": [], "intervals": rows}
        elif "snapshots" in step:
            report = snapshots[index]
        elif "field" in step:
            report = _condition(step, inputs, scope)
        elif step["market"] == "cn_main_board_filtered":
            report = _filtered(step, main, inputs, projection, day, grant["selection"]["start"])
        else:
            selected = {"cn_etf": scope - main.keys(), "cn_main_board": main.keys(), "cn_all": scope}
            report = {**step, "members": sorted(selected[step["market"]]), "unknown": []}
        reports.append({**report, "member_count": len(report["members"])})
    return {
        "scope_count": len(scope), "scope_members": sorted(scope),
        "as_of": observed_signal_cutoff(day, grant["clock"]).isoformat(),
        "steps": reports, "unknown": reports[-1]["unknown"],
        "quality": "WARNING", "evidence_level": "L3", "formal_validation_eligible": False,
    }
