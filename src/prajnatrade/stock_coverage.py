"""Operator qualification of stock research sessions from a verified local build."""

from bisect import bisect_right
from collections import defaultdict
from datetime import datetime

from prajnatrade.asset_class import ETF, asset_class
from prajnatrade.data_replay import dividend_gaps
from prajnatrade.decision_window import (
    AFTER_CLOSE_COMMON_POLICY,
    decision_cutoff,
    normalize_decision_policy,
)
from prajnatrade.market_replay import verified_session_ranges
from prajnatrade.valuation import (
    availability_timestamp,
    available_by,
    close_available,
    parse_instant,
    valid_price,
)

# A replay gap can be broader or narrower than the inability to get a fill.
_RESEARCH_IMPACTS = {
    "warmup": "feature", "execution": "execution", "valuation": "valuation",
}


def _market_and_cash_gaps(manifest: dict, historical_dividends: list[dict]) -> list[dict]:
    gaps = []
    market = [gap for gap in manifest["quality"]["gaps"] if gap.get("event_id") is None]
    for gap in market + historical_dividends:
        impacts = {_RESEARCH_IMPACTS[impact] for impact in gap["impacts"]}
        if gap.get("event_id") is not None:
            impacts.add("cash")
        ids = set(gap["evidence_ids"])
        if gap["reason"] == "missing_price_archive":
            for item in manifest["evidence"]:
                request = item.get("request", {})
                if (
                    item["kind"] == "price_archive" and request.get("symbol") == gap["symbol"]
                    and request["start"] <= gap["date"] <= request["end"]
                ):
                    ids.add(item["id"])
        gaps.append({**gap, "impacts": sorted(impacts), "evidence_ids": sorted(ids)})
    return gaps


def _session_key(row: dict) -> tuple[str, str]:
    return row["date"], row["symbol"]


def _close_gap(raw: dict, cutoff: datetime, data_kind: str, *, personal_history: bool) -> str | None:
    if raw["trading_status"] == "suspended":
        return "confirmed_suspension"
    if not valid_price(raw.get("close")):
        return "missing_close"
    if close_available(raw, cutoff, data_kind, personal_history=personal_history):
        return None
    available_at = parse_instant(availability_timestamp(raw, "close_available_at", personal_history=personal_history)
                                 or raw["available_at"])
    return "close_after_cutoff" if available_at is not None and available_at > cutoff else "missing_close_availability"


def _feature_gap(derived: dict, cutoff: datetime, *, personal_history: bool) -> str | None:
    if not valid_price(derived.get("value")):
        return "missing_derived_value"
    if available_by(derived, cutoff, personal_history=personal_history):
        return None
    available_at = parse_instant(availability_timestamp(derived, "available_at", personal_history=personal_history))
    return "derived_after_cutoff" if available_at is not None and available_at > cutoff else "missing_derived_availability"


def _observation_gaps(manifest: dict, rows: dict, policy: dict, gaps: list[dict], *, personal_history: bool) -> list[dict]:
    derived = {_session_key(row): row for row in rows["derived"]}
    market_gaps = {_session_key(gap) for gap in gaps if "execution" in gap["impacts"]}
    effective_actions = {_session_key(row) for row in rows["corporate_actions"]}
    # A validated ex-date can have cash terms even when payment evidence is
    # missing or disputed. Replay already verifies the ex-date economics.
    effective_actions.update(
        _session_key(gap) for gap in gaps if gap.get("ex_date") == gap["date"] and "feature" not in gap["impacts"]
    )
    cutoffs = {row["date"]: decision_cutoff(row["date"], policy) for row in rows["calendar"]}
    data_kind = manifest["data_kind"]
    missing = []
    for raw in rows["raw_bars"]:
        day, symbol = _session_key(raw)
        if (day, symbol) in market_gaps:
            continue
        drv = derived[(day, symbol)]
        close_gap = _close_gap(raw, cutoffs[day], data_kind, personal_history=personal_history)
        reason = close_gap or _feature_gap(drv, cutoffs[day], personal_history=personal_history)
        if reason is not None:
            impacts = ["feature", "valuation"] if close_gap else ["feature"]
            evidence = raw if close_gap else drv
            missing.append({
                "date": day, "symbol": symbol, "reason": reason, "impacts": impacts,
                "evidence_ids": evidence["evidence_ids"],
                "available_at": evidence.get("close_available_at") or evidence["available_at"],
                **({"personal_available_at": availability_timestamp(
                    evidence, "close_available_at" if close_gap else "available_at", personal_history=True,
                )} if personal_history else {}),
            })
        if raw.get("ex_right_reference") not in (None, raw.get("previous_close")) and (day, symbol) not in effective_actions:
            missing.append({
                "date": day, "symbol": symbol, "reason": "unexplained_ex_right_reference",
                "impacts": ["cash", "feature", "valuation"], "evidence_ids": raw["evidence_ids"],
            })
    return missing


def _interval(sessions: list[str], start: int, end: int) -> dict:
    return {
        "start": sessions[start] if start < end else None,
        "end": sessions[end - 1] if start < end else None,
        "sessions": end - start,
    }


def _scoring_ranges(
    sessions: list[str], common: list[dict], per_symbol: dict, warmup_sessions: int,
) -> list[dict]:
    indices = {day: index for index, day in enumerate(sessions)}
    starts = {symbol: [span["start"] for span in spans] for symbol, spans in per_symbol.items()}
    scoring = []
    for span in common:
        if span["sessions"] <= warmup_sessions:
            continue
        start, end = indices[span["start"]], indices[span["end"]] + 1
        scoring_start = start + warmup_sessions
        day = sessions[scoring_start]
        warmup = _interval(sessions, start, scoring_start)
        scoring.append({
            "research": span,
            "scoring": _interval(sessions, scoring_start, end),
            "warmup": warmup,
            "available_prior_history": {
                "common": warmup,
                "symbols": {
                    symbol: _interval(sessions, indices[boundaries[bisect_right(boundaries, day) - 1]], scoring_start)
                    for symbol, boundaries in starts.items()
                },
            },
        })
    return scoring


def research_coverage(
    manifest: dict, rows: dict, warmup_sessions: int, signal_cutoff: str | None, *, personal_history: bool = False,
) -> dict:
    """Report conservative common coverage under a fixed after-close cutoff."""
    if type(warmup_sessions) is not int or warmup_sessions < 0:
        raise ValueError("Research coverage warmup sessions must be a nonnegative integer.")
    policy = normalize_decision_policy(AFTER_CLOSE_COMMON_POLICY, signal_cutoff=signal_cutoff)
    historical_dividends = dividend_gaps(
        rows["dividend_facts"], [row["date"] for row in rows["calendar"]], policy,
        security_class="ETF" if asset_class(manifest["stock_pool"]) == ETF else "A_share",
    )
    gaps = _market_and_cash_gaps(manifest, historical_dividends)
    gaps.extend(_observation_gaps(manifest, rows, policy, gaps, personal_history=personal_history))
    sources = {
        item["id"]: {field: item[field] for field in ("id", "kind", "source")}
        for item in manifest["evidence"]
    }
    gaps.sort(key=lambda gap: (gap["date"], gap["symbol"], gap["reason"]))
    blocked = defaultdict(set)
    for gap in gaps:
        blocked[gap["symbol"]].add(gap["date"])
        gap["sources"] = [sources[item_id] for item_id in gap["evidence_ids"]]

    dates = {row["date"] for row in rows["calendar"]}
    sessions = sorted(dates.union(*(days for days in blocked.values())))
    verified = {symbol: dates - blocked[symbol] for symbol in sorted(manifest["quality"]["symbol_coverage"])}
    per_symbol = {
        symbol: verified_session_ranges(sessions, verified[symbol])
        for symbol in verified
    }
    common = verified_session_ranges(sessions, set.intersection(*verified.values()))
    return {
        "schema_version": 1,
        "decision_policy": policy,
        "warmup_sessions": warmup_sessions,
        "calendar_export_blocked": bool(manifest["quality"].get("market_export_blockers")),
        "symbols": {symbol: {"research_ranges": spans} for symbol, spans in per_symbol.items()},
        "common_research_ranges": common,
        "common_scoring_ranges": _scoring_ranges(sessions, common, per_symbol, warmup_sessions),
        "gaps": gaps,
    }
