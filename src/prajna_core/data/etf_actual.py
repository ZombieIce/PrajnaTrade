"""Daily actual-open replay backed by archived, enumerated venue observations."""

import json
from collections import defaultdict
from decimal import Decimal

from prajna_core.adapters import a_stock_data, legacy_v1
from prajna_core.market.pit import available_by, session_cutoff

_OHLC = ("open", "high", "low", "close")
_TICK = Decimal("0.001")
_AUTHORITY_KINDS = {"trading_halts", "cash_dividends", "share_adjustments"}
_SUPERSEDED = {
    "trading_status_evidence_missing", "missing_etf_price_limit_rule", "missing_exchange_price_reference",
    "missing_raw_previous_close", "missing_positive_volume_or_daily_quote", "missing_price_archive",
    "dividend_query_coverage_incomplete",
}


def _quote_rows(evidence):
    quotes = defaultdict(list)
    for item in evidence:
        meta = item.metadata
        if meta["kind"] != "price_archive":
            continue
        if meta["provider"] != legacy_v1.TENCENT:
            raise ValueError("Automatic actual-open replay requires Tencent unadjusted trade observations.")
        r = meta["request"]
        raw = item.payload
        # Run the same price/identity/volume checks during a replay as on acquisition.
        for row in a_stock_data.parse_tencent_daily(json.dumps(raw).encode(), r["exchange"], r["symbol"], etf=True):
            if not r["start"] <= row["date"] <= r["end"]:
                raise ValueError("Automatic-history receipt includes an out-of-range quote.")
            quotes[r["symbol"], row["date"]].append((row, item))
    return quotes


def _coverage(evidence, histories, unavailable_halts):
    authority = {}
    for item in evidence:
        if item.metadata["kind"] != "trading_status":
            continue
        req = item.metadata["request"]
        symbol = req["symbol"]
        comp = item.payload.get("authority_coverage", {})
        if (
            symbol in authority or comp.get("start") != req["start"] or comp.get("through") != req["end"]
            or set(comp.get("kinds", ())) != _AUTHORITY_KINDS or not comp.get("disclosure_sha256")
            or req["start"] > histories[symbol][0] or req["end"] < histories[symbol][-1]
        ):
            raise ValueError(f"{symbol}: unproven official trading-halt and action coverage.")
        authority[symbol] = item
    if set(authority) != set(histories) - unavailable_halts or unavailable_halts - set(histories):
        raise ValueError("Actual-open replay requires enumerated venue authority except declared halt outages.")
    return authority


def _protected_gaps(gaps, histories):
    for gap in gaps:
        # The V1 policy expects explicit day assertions and historical band/reference
        # fields. This V2 policy replaces only those gates and rechecks observations.
        if gap["reason"] in _SUPERSEDED and gap["symbol"] in histories:
            continue
        if gap["reason"] == "before_listing_date" and gap["symbol"] in histories:
            continue
        if gap["reason"] == "exchange_calendar_closed" and gap["date"] not in histories.get(gap["symbol"], ()):
            continue
        yield gap


def _gap(symbol, day, reason, ids):
    return {"symbol": symbol, "date": day, "reason": reason,
            "impacts": ["execution", "valuation", "warmup"], "evidence_ids": ids}


def _normalized_day(row, candidates, authority, prior):
    day = row["date"]
    records = [item for item in authority.payload["records"] if item["date"] == day]
    if len(records) > 1:
        raise ValueError("conflicting_trading_status")
    notice = records[0] if records else {}
    status = notice.get("status")
    if status == "suspended":
        if any(q["volume"] > 0 for q, _ in candidates):
            raise ValueError("whole_day_halt_conflicts_with_prices")
        if row["trading_status"] == "suspended":
            return {**row, "previous_close": prior}, prior
        if "halt" not in notice:
            raise ValueError("invalid_halt_window")
        # A zero-activity vendor row does not contradict independently observed no-trade.
        return {
            **row, "trading_status": "suspended", "halt": notice["halt"],
            "previous_close": prior, "status_evidence_id": authority.metadata["id"],
            "available_at": notice.get("available_at", authority.metadata["available_at"]),
        }, prior
    result = _priced_day(row, candidates, prior)
    evidence_ids = sorted({authority.metadata["id"], *result["evidence_ids"]})
    result.update(
        trading_status=status or "trading", evidence_ids=evidence_ids,
        status_basis="venue_notice" if notice else "actual_trade_no_conflicting_venue_notice",
        execution_price_band_required=True,
    )
    if status == "partial_halt":
        result.update(halt=notice["halt"], status_evidence_id=authority.metadata["id"],
                      status_available_at=notice.get("available_at", authority.metadata["available_at"]))
    return result, result["close"]


def _priced_day(row, candidates, prior):
    day = row["date"]
    if not candidates:
        raise ValueError("missing_price_archive")
    prices, item = candidates[0]
    if any(any(p[key] != prices[key] for key in (*_OHLC, "volume")) for p, _ in candidates[1:]):
        raise ValueError("conflicting_ohlc")
    if prices["volume"] <= 0:
        raise ValueError("missing_positive_volume_or_daily_quote")
    if any(Decimal(str(prices[key])) % _TICK for key in _OHLC):
        raise ValueError("off_tick_daily_quote")
    settled = f"{day}T{legacy_v1.FINALIZATION.isoformat()}+08:00"
    observed = item.metadata["available_at"]
    if legacy_v1.evidence_instant(settled, "close") > legacy_v1.evidence_instant(observed, "archive"):
        raise ValueError("invalid_daily_quote_availability")
    close_stamp = settled if item.metadata["request"].get("availability_policy") == "etf_after_close_v1" else observed
    return {
        **row, **{key: float(prices[key]) for key in _OHLC}, "volume": int(prices["volume"]),
        "previous_close": prior, "evidence_ids": sorted({item.metadata["id"], *row["evidence_ids"]}),
        "available_at": close_stamp, "open_available_at": close_stamp, "close_available_at": close_stamp,
        "open_source": {"source": item.metadata["source"], "evidence_id": item.metadata["id"]},
    }


def _status_unknown_mark(row, candidates):
    observed = _priced_day(row, candidates, None)
    if row.get("status_conflict") or row.get("close_conflict"):
        raise ValueError("conflicting_trading_status")
    if not available_by(observed["close_available_at"], session_cutoff(row["date"])):
        raise ValueError("quote_available_after_session")
    return {
        **observed, "trading_status": "unknown", "open": None,
        "valuation_basis": "observed_close_status_unverified",
        "availability_evidence": ";".join(observed["evidence_ids"]),
    }


def retain_observed_valuations(rows, quality, evidence):
    """Keep a validated historical close without granting trading eligibility."""
    quotes = _quote_rows(evidence)
    gaps = {(gap["symbol"], gap["date"]): set()
            for gap in (*quality["gaps"], *quality["market_export_blockers"])}
    for gap in (*quality["gaps"], *quality["market_export_blockers"]):
        gaps[gap["symbol"], gap["date"]].add(gap["reason"])
    for row in rows["raw_bars"]:
        if row["trading_status"] != "unknown" or row.get("status_conflict") or row.get("close_conflict"):
            continue
        key = row["symbol"], row["date"]
        reasons = gaps.get(key, set())
        if reasons - {"trading_status_evidence_missing", "missing_etf_price_limit_rule",
                      "missing_exchange_price_reference", "missing_raw_previous_close"}:
            continue
        try:
            row.update(_status_unknown_mark(row, quotes.get(key, [])))
        except ValueError:
            continue
        for name in ("gaps", "market_export_blockers"):
            quality[name][:] = [gap for gap in quality[name] if (gap["symbol"], gap["date"]) != key]


def bind_prior_close_availability(bars: list[dict]) -> None:
    """Retain a carried quote reference only when known by the receiving open."""
    anchors = {}
    for row in sorted(bars, key=lambda row: (row["symbol"], row["date"])):
        symbol = row["symbol"]
        prior = anchors.get(symbol)
        if prior is not None and row.get("previous_close") == prior[0]:
            if available_by(prior[1], session_cutoff(row["date"], opening=True)):
                row["previous_close_available_at"] = prior[1]
            else:
                row["previous_close"] = None
        close = row.get("close")
        stamp = row.get("close_available_at") or row.get("available_at")
        if close is not None and stamp and row["trading_status"] in ("trading", "partial_halt"):
            anchors[symbol] = close, stamp
        elif row["trading_status"] != "suspended":
            anchors.pop(symbol, None)


def replay_actual_etf(pool, evidence, *, data_kind, histories, unavailable_halts=frozenset(), scope_actions=False):
    """Reuse legacy evidence validation, not its requirement for fabricated daily limit/status fields."""
    authority = _coverage(evidence, histories, unavailable_halts)
    quotes = _quote_rows(evidence)
    first, last = min(v[0] for v in histories.values()), max(v[-1] for v in histories.values())
    calendar, raw_bars, quality = legacy_v1.normalize_provider_market(
        pool, evidence, market_start=first, market_through=last,
    )
    scopes = {s: set(v) for s, v in histories.items()}
    hard = {(g["symbol"], g["date"]) for g in _protected_gaps(quality["gaps"], histories)}
    prior, bars, gaps = {}, [], []
    for row in raw_bars:
        symbol, day = row["symbol"], row["date"]
        if day not in scopes[symbol]:
            continue
        candidates = quotes.pop((symbol, day), [])
        if (symbol, day) not in hard:
            try:
                if symbol in unavailable_halts:
                    row = _status_unknown_mark(row, candidates)
                    prior.pop(symbol, None)
                else:
                    row, prior[symbol] = _normalized_day(row, candidates, authority[symbol], prior.get(symbol))
            except ValueError as error:
                gaps.append(_gap(symbol, day, str(error), row["evidence_ids"]))
                prior.pop(symbol, None)
        else:
            prior.pop(symbol, None)
        bars.append(row)
    for (symbol, day), entries in quotes.items():
        history = histories.get(symbol)
        if history and not history[0] <= day <= history[-1]:
            # A verified shared chunk may straddle a narrower authorized
            # window. Keep its original provenance; do not adopt the extra rows.
            continue
        gaps.append(_gap(symbol, day, "market_record_outside_evidenced_history",
                         sorted({item.metadata["id"] for _, item in entries})))
    bind_prior_close_availability(bars)
    facts, cash_actions, ex_terms = legacy_v1.normalize_dividends(evidence, data_kind, security_class="ETF")
    share_actions = legacy_v1.normalize_shares(evidence)
    if scope_actions:
        # Exchange enumeration covers listing onward, but this Build starts
        # positions only in the authorized window. Keep the archived notices;
        # a pre-window entitlement cannot become an in-window cash flow.
        def outside_history(symbol, day):
            history = histories.get(symbol)
            return history and day is not None and not history[0] <= day <= history[-1]

        facts = [row for row in facts if not outside_history(row["symbol"], row.get("ex_date"))]
        cash_actions = [row for row in cash_actions if not outside_history(row["symbol"], row["date"])]
        share_actions = [row for row in share_actions if not outside_history(row["symbol"], row["date"])]
        ex_terms = [event for event in ex_terms if not outside_history(event.symbol, event.ex_date)]
    actions = sorted(cash_actions + share_actions, key=lambda row: (row["date"], row["symbol"], row["sequence"]))
    actionable = {(r["symbol"], r["date"]) for r in bars if r["close"] is not None}
    for event in actions:
        if (event["symbol"], event["date"]) not in actionable:
            raise ValueError(f"{event['symbol']} {event['date']}: action requires a trusted ex-date close.")
    if "dividend_tax_policy" in pool:
        raise ValueError("Data replay uses gross dividends without a tax policy.")
    cash_gaps = legacy_v1.dividend_gaps(facts, [r["date"] for r in calendar], security_class="ETF")
    return {
        "calendar": calendar, "raw_bars": bars, "dividend_facts": facts, "corporate_actions": actions,
        "derived": legacy_v1.derive_stock_series(bars, ex_terms, share_actions),
    }, {
        "gaps": [*_protected_gaps(quality["gaps"], histories), *gaps, *cash_gaps],
        "market_export_blockers": [*_protected_gaps(quality["market_export_blockers"], histories), *cash_gaps],
    }
