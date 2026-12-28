"""Reconcile archived main-board market evidence before building a stock Snapshot."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import combinations

from prajnatrade.asset_class import ETF, asset_class
from prajnatrade.data_replay import DIVIDEND_QUERY, Evidence, evidence_instant
from prajnatrade.market_provider import (
    BAOSTOCK,
    EXCHANGE_RECORDS,
    MARKET_EVIDENCE_KINDS,
    TENCENT,
    decode_market_response,
    market_query,
    stock_code,
)
from prajnatrade.snapshot import (
    DERIVATION_METHOD,
    STOCK_EXECUTION_PRECHECK,
    STOCK_PIT_DERIVATION_METHOD,
    STOCK_PIT_DERIVATION_RULE,
    parse_iso_date,
)
from prajnatrade.trading_status import halt_covers_session

MARKET_REPLAY_VERSION = "main-board-market-replay-v1"
ETF_REPLAY_VERSION = "cn-etf-market-replay-v1"
MARKET_REPLAY_VERSIONS = (MARKET_REPLAY_VERSION, ETF_REPLAY_VERSION)
_IPO_REGISTRATION = "2023-04-10"
_CURRENT_RULES = "2026-07-06"
_EARLIEST_RULE = "2016-01-08"
_TICK = Decimal("0.01")
_ETF_TICK = Decimal("0.001")
_ETF_LIMIT_RATES = (Decimal("0.10"), Decimal("0.20"))
_BEFORE_LISTING = "before_listing_date"
_DAILY_RATE = Decimal("0.10")
_RULE_SOURCES = {
    "SSE-main-board-legacy": "https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20150912_3988628.shtml",
    "SSE-main-board-2023": "https://www.sse.com.cn/lawandrules/sselawsrules2025/repeal/rules/c/c_20250612_10824490.shtml",
    "SSE-main-board-2026": "https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml",
    "SZSE-main-board-legacy": "https://www.szse.cn/disclosure/notice/general/t20060515_499577.html",
    "SZSE-main-board-2023": "https://www.szse.cn/lawrules/rule/repeal/rules/t20230217_598773.html",
    "SZSE-main-board-2026": "https://www.szse.cn/lawrules/rule/trade/current/t20260424_620190.html",
}
_OHLC = ("open", "high", "low", "close")
_QUOTE = (*_OHLC, "volume")
_STATUS_NOTICE = "trading_status_notice"


@dataclass(frozen=True)
class Observation:
    item: Evidence
    row: dict

    @property
    def id(self) -> str:
        return self.item.metadata["id"]


def market_replay_version(stock_pool: dict) -> str:
    return ETF_REPLAY_VERSION if asset_class(stock_pool) == ETF else MARKET_REPLAY_VERSION


def uses_provider_market(evidence: list[Evidence]) -> bool:
    return any(item.metadata.get("provider") for item in evidence if item.metadata["kind"] in MARKET_EVIDENCE_KINDS)


def _stamp(value: str) -> datetime:
    return evidence_instant(value, "market timestamp")


def _availability(items: list[Evidence], available: str | None) -> dict:
    return {
        "available_at": available,
        "collected_at": max((item.metadata["collected_at"] for item in items), key=_stamp),
        "availability_evidence": ";".join(sorted({item.metadata["source"] for item in items})),
        "evidence_ids": sorted({item.metadata["id"] for item in items}),
    }


def _days(start: str, end: str):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    for offset in range((last - first).days + 1):
        yield (first + timedelta(days=offset)).isoformat()


def _record_day(value: object, start: str, end: str) -> str:
    day = parse_iso_date(value)
    if not start <= day <= end:
        raise ValueError(f"Market response date {day} is outside its requested interval {start}–{end}.")
    return day


def _array(payload: dict, field: str, item: Evidence) -> list:
    records = payload.get(field)
    if not isinstance(records, list):
        raise ValueError(f"Market evidence {item.metadata['id']} requires a {field} array.")
    return records


def _source_observations(securities: dict[str, str], evidence: list[Evidence], *, etf: bool = False):
    calendars, records, profiles = defaultdict(list), defaultdict(list), defaultdict(list)
    for item in evidence:
        meta = item.metadata
        kind = meta["kind"]
        if kind not in MARKET_EVIDENCE_KINDS:
            continue
        if not meta.get("provider") or not isinstance(meta.get("request"), dict):
            raise ValueError("Provider replay requires provider and request on each market evidence item.")
        provider, request = meta["provider"], meta["request"]
        exchange, start, end = market_query(kind, provider, request, etf=etf)
        if exchange not in securities.values():
            raise ValueError(f"Market request exchange {exchange} is outside this stock pool.")
        payload = decode_market_response(kind, provider, request, item.payload, etf=etf)
        if kind == "exchange_calendar":
            sessions = [_record_day(day, start, end) for day in _array(payload, "sessions", item)]
            if len(set(sessions)) != len(sessions):
                raise ValueError(f"Duplicate {exchange} calendar date in evidence {meta['id']}.")
            open_days = set(sessions)
            for day in _days(start, end):
                calendars[exchange, day].append(Observation(item, {"open": day in open_days}))
            continue
        symbol = request["symbol"]
        if securities.get(symbol) != exchange:
            raise ValueError(f"Market request security {exchange} {symbol} is outside this stock pool.")
        if kind == "security_profile":
            listing = parse_iso_date(payload.get("listing_date"))
            ordinary_from = payload.get("ordinary_from")
            if ordinary_from is not None and parse_iso_date(ordinary_from) < listing:
                raise ValueError(f"{symbol} ordinary_from precedes its listing date.")
            profiles[symbol].append(Observation(item, {**payload, "start": start, "end": end}))
            continue
        seen = set()
        for row in _array(payload, "records", item):
            if not isinstance(row, dict):
                raise ValueError(f"Invalid market record for {symbol}.")
            if row.get("symbol", symbol) != symbol or row.get("exchange", exchange) != exchange:
                raise ValueError(f"Market row security differs from {exchange} {symbol}.")
            day = _record_day(row.get("date"), start, end)
            selection = meta.get("selection")
            if selection is not None and not selection["start"] <= day <= selection["end"]:
                continue
            if day in seen:
                raise ValueError(f"Duplicate market record for {symbol} on {day} in evidence {meta['id']}.")
            seen.add(day)
            records[symbol, day].append(Observation(item, row))
    return calendars, records, profiles


def _numeric(value: object, field: str, *, allow_zero: bool = False) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f"Invalid market {field}.")
    try:
        number = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"Invalid market {field}.") from error
    if not number.is_finite() or number < 0 or (number == 0 and not allow_zero):
        raise ValueError(f"Invalid market {field}.")
    return number


def _quote(observation: Observation) -> dict:
    values = observation.row
    if values.get("price_basis") != "unadjusted":
        raise ValueError("adjusted_price_archive")
    prices = {field: _numeric(values.get(field), field) for field in _OHLC}
    volume = _numeric(values.get("volume"), "volume", allow_zero=True)
    unit = values.get("volume_unit")
    if unit not in ("shares", "lots"):
        raise ValueError("unknown_volume_unit")
    if volume is not None:
        volume *= 100 if unit == "lots" else 1
        if volume != volume.to_integral_value() or volume >= 2**63:
            raise ValueError("invalid_share_volume")
    return {**prices, "volume": int(volume) if volume is not None else None}


def _consensus(observations: list[Observation], field: str, *, numeric: bool = False):
    values = [entry.row[field] for entry in observations if entry.row.get(field) not in (None, "")]
    if numeric:
        values = [_numeric(value, field) for value in values]
    if values and any(value != values[0] for value in values[1:]):
        raise ValueError(f"conflicting_{field}")
    return values[0] if values else None


def _rule(exchange: str, day: str) -> str:
    version = "2026" if day >= _CURRENT_RULES else "2023" if day >= _IPO_REGISTRATION else "legacy"
    return f"{exchange}-main-board-{version}"


def _decision(exchange: str, day: str, observed: list[Observation], profile: list[Observation], calendar: dict) -> dict:
    rule = _rule(exchange, day)
    band = {"state": "unknown", "rule": rule, "rule_source": _RULE_SOURCES[rule],
            "tick": float(_TICK), "rounding": "half_up"}
    try:
        board, listing, listing_type, ordinary_from = (
            _consensus(profile, field) for field in ("board", "listing_date", "listing_type", "ordinary_from")
        )
        risk_warning = _consensus(observed, "risk_warning")
        if (board is not None and board != "main_board") or risk_warning is True:
            raise ValueError("outside_ordinary_main_board")
        if board is None or risk_warning is not False:
            raise ValueError("missing_ordinary_main_board_status")
        if day < _EARLIEST_RULE or not listing or listing_type not in ("ipo", "relisting") or day < listing:
            raise ValueError("unknown_listing_or_rule_history")
        if listing_type == "relisting":
            if not ordinary_from or day < ordinary_from:
                raise ValueError("unsupported_relisting_session")
        elif listing < _IPO_REGISTRATION:
            if day == listing:
                raise ValueError("legacy_ipo_opening_band_unresolved")
        elif (exchange, listing) in calendar or not ordinary_from or day < ordinary_from:
            session_number = _ipo_session(exchange, listing, day, calendar)
            if session_number <= 5:
                return {**band, "state": "unrestricted", "listing_date": listing, "listing_session": session_number}
        reference = _consensus(observed, "price_reference", numeric=True)
        if reference is None:
            raise ValueError("missing_exchange_price_reference")
        if reference % _TICK:
            raise ValueError("off_tick_exchange_price_reference")
        lower, upper = ((reference * multiplier).quantize(_TICK, rounding=ROUND_HALF_UP) for multiplier in (
            1 - _DAILY_RATE, 1 + _DAILY_RATE,
        ))
        # The exchange uses at least one tick of movement where a rounded
        # limit equals the reference, with a floor of one tick for the price.
        lower = max(_TICK, min(lower, reference - _TICK))
        upper = max(upper, reference + _TICK)
        return {**band, "state": "bounded", "reference": float(reference), "rate": float(_DAILY_RATE),
                "lower": float(lower), "upper": float(upper)}
    except (ValueError, InvalidOperation) as error:
        return {**band, "reason": str(error)}


def _decision_etf(exchange: str, day: str, observed: list[Observation], profile: list[Observation]) -> dict:
    band = {"state": "unknown", "rule": f"{exchange}-etf-daily-limit", "rule_source": None,
            "tick": float(_ETF_TICK), "rounding": "half_up"}
    try:
        board, listing, source = (_consensus(profile, field) for field in ("board", "listing_date", "rule_source"))
        rate = _consensus(profile, "price_limit_rate", numeric=True)
        if board is None:
            raise ValueError("missing_etf_listing_profile")
        if board != "etf":
            raise ValueError("outside_etf_scope")
        if not listing:
            raise ValueError("missing_etf_listing_date")
        if rate is None or not isinstance(source, str) or not source.strip():
            raise ValueError("missing_etf_price_limit_rule")
        if rate not in _ETF_LIMIT_RATES:
            raise ValueError("unsupported_etf_price_limit_rate")
        band["rule_source"] = source
        if day < listing:
            raise ValueError(_BEFORE_LISTING)
        reference = _consensus(observed, "price_reference", numeric=True)
        if reference is None:
            raise ValueError("missing_exchange_price_reference")
        if reference % _ETF_TICK:
            raise ValueError("off_tick_exchange_price_reference")
        lower, upper = ((reference * multiplier).quantize(_ETF_TICK, rounding=ROUND_HALF_UP) for multiplier in (
            1 - rate, 1 + rate,
        ))
        lower = max(_ETF_TICK, min(lower, reference - _ETF_TICK))
        upper = max(upper, reference + _ETF_TICK)
        return {**band, "state": "bounded", "reference": float(reference), "rate": float(rate),
                "lower": float(lower), "upper": float(upper)}
    except (ValueError, InvalidOperation) as error:
        return {**band, "reason": str(error)}


def _calendar_state(observations: list[Observation]) -> str:
    states = {entry.row["open"] for entry in observations}
    if len(states) > 1:
        return "conflict"
    if not states:
        return "missing"
    return "open" if states.pop() else "closed"


def _ipo_session(exchange: str, listing: str, day: str, calendars: dict) -> int:
    count = 0
    for candidate in _days(listing, day):
        state = _calendar_state(calendars.get((exchange, candidate), []))
        if state not in ("open", "closed") or (candidate == listing and state != "open"):
            raise ValueError("incomplete_ipo_calendar_history")
        if state == "open":
            count += 1
        if count == 6:
            break
    return count


def _status(observations: list[Observation], day: str) -> tuple[str | None, Observation | None, dict | None]:
    notices = [entry for entry in observations if entry.item.metadata["kind"] == "trading_status" and entry.row.get("status") is not None]
    status = _consensus(notices, "status")
    source = notices[0] if notices else None
    halt = _consensus(notices, "halt")
    if status not in (None, "trading", "partial_halt", "suspended"):
        raise ValueError("unknown_trading_status")
    if status == "suspended" and halt is None:
        halt = {"start": day + "T09:30:00+08:00", "end": day + "T15:00:00+08:00"}
    if status in ("partial_halt", "suspended"):
        if not isinstance(halt, dict) or set(halt) != {"start", "end"}:
            raise ValueError("invalid_halt_window")
        start, end = _stamp(halt["start"]), _stamp(halt["end"])
        market_open, market_close = _stamp(day + "T09:30:00+08:00"), _stamp(day + "T15:00:00+08:00")
        if not start < end or not start < market_close or not market_open < end:
            raise ValueError("invalid_halt_window")
        if halt_covers_session(halt, day) != (status == "suspended"):
            raise ValueError("contradictory_halt_window")
        if status == "partial_halt" and start > market_open:
            raise ValueError("intraday_halt_requires_first_trade_timing")
    elif halt is not None:
        raise ValueError("unexpected_halt_window")
    return status, source, halt


def _quote_candidates(observations: list[Observation]) -> list[tuple[Observation, dict]]:
    return [(entry, _quote(entry)) for entry in observations if entry.item.metadata["kind"] == "price_archive"]


def _volumes_agree(left: tuple[Observation, dict], right: tuple[Observation, dict]) -> bool:
    (left_source, left_quote), (right_source, right_quote) = left, right
    left_volume, right_volume = left_quote["volume"], right_quote["volume"]
    if left_volume is None or right_volume is None:
        return False
    # Tencent's lot report can differ from a share report by one reported lot.
    mixed = left_source.row["volume_unit"] != right_source.row["volume_unit"]
    tencent_lots = any(source.item.metadata["provider"] == TENCENT for source in (left_source, right_source))
    tolerance = 100 if mixed and tencent_lots else 0
    return abs(left_volume - right_volume) <= tolerance


def _choose_quote(
    candidates: list[tuple[Observation, dict]], status: str | None, tick: Decimal = _TICK,
) -> tuple[Observation, dict]:
    if not candidates:
        raise ValueError("missing_price_archive")
    if any(entry.row.get("status") == "suspended" for entry, _ in candidates):
        raise ValueError("unconfirmed_vendor_suspension" if status is None else "conflicting_trading_status")
    source, quote = min(candidates, key=lambda candidate: (candidate[0].row["volume_unit"] != "shares", candidate[0].id))
    if any(quote[key] is None for key in _QUOTE) or quote["volume"] <= 0:
        raise ValueError("missing_positive_volume_or_daily_quote")
    if any(prices[field] != quote[field] for _, prices in candidates for field in _OHLC):
        raise ValueError("conflicting_open" if any(prices["open"] != quote["open"] for _, prices in candidates) else "conflicting_ohlc")
    if any(not _volumes_agree(left, right) for left, right in combinations(candidates, 2)):
        raise ValueError("conflicting_volume")
    if quote["low"] > min(quote["open"], quote["close"]) or quote["high"] < max(quote["open"], quote["close"]):
        raise ValueError("invalid_daily_ohlc_range")
    if any(quote[key] % tick for key in _OHLC):
        raise ValueError("off_tick_daily_quote")
    return source, quote


def _quote_availability(source: Observation, day: str) -> str:
    earliest = day + "T15:00:00+08:00"
    archive = source.item.metadata["available_at"]
    explicit = source.row.get("close_available_at")
    if explicit is None and source.item.metadata["request"].get("availability_policy") == "etf_after_close_v1":
        explicit = day + "T15:31:00+08:00"
    if explicit is None and source.item.metadata["request"].get("availability_policy") == "session_close":
        explicit = earliest
    available = explicit if explicit is not None else archive
    if not _stamp(earliest) <= _stamp(available) <= _stamp(archive):
        raise ValueError("invalid_daily_quote_availability")
    return available


def _date_only_price(source: dict, payload: dict) -> bool:
    # The two native date-only formats may not silently drop an explicit
    # publication or revision field from a future provider response.
    if source.get("provider") == BAOSTOCK:
        return set(payload) <= {"error_code", "error_msg", "fields", "rows"} and set(payload.get("fields", ())) <= {
            "date", "code", "open", "high", "low", "close", "volume", "preclose", "adjustflag", "tradestatus", "isST",
            "amount", "turn", "pctChg", "peTTM", "pbMRQ", "psTTM", "pcfNcfTTM",
        }
    if source.get("provider") == TENCENT:
        q = source["request"]
        code = stock_code(q["exchange"], q["symbol"])
        return (set(payload) <= {"code", "msg", "data"}
                and set(payload.get("data", {}).get(code, {})) <= {"day"}
                and all(len(row) == 6 for row in payload.get("data", {}).get(code, {}).get("day", ())))
    return False


def personal_daily_close_assumption(row: dict, evidence: dict[str, dict], date_only_ids: set[str]) -> str | None:
    """Return a research-only close clock for a date-only, later archived quote.

    BaoStock and Tencent decoders do not supply per-row publication clocks.
    An explicitly timed source, a conflicting quote or a known different
    archive time must not be promoted by this assumption. The caller retains
    the real source clock and never republishes this research view as evidence.
    """
    if row.get("trading_status") != "trading" or row.get("close") is None or any(
        row.get(key) is not None for key in ("status_conflict", "close_conflict", "open_conflict", "halt")
    ):
        return None
    source_id = (row.get("open_source") or {}).get("evidence_id")
    source = evidence.get(source_id)
    if source is None:
        return None
    day, symbol = row["date"], row["symbol"]
    candidates = [
        evidence[identifier] for identifier in row["evidence_ids"]
        if evidence[identifier]["kind"] == "price_archive"
        and evidence[identifier].get("request", {}).get("symbol") == symbol
        and evidence[identifier]["request"]["start"] <= day <= evidence[identifier]["request"]["end"]
    ]
    if source not in candidates or any(
        item["id"] not in date_only_ids
        or set(item["request"]) - {"exchange", "symbol", "start", "end", "availability_policy"}
        or item["request"].get("availability_policy") is not None
        or _stamp(item["available_at"]) != _stamp(item["collected_at"])
        for item in candidates
    ):
        return None
    archive = source["available_at"]
    if row.get("close_available_at") != archive:
        return None
    close = day + "T15:00:00+08:00"
    # A same-session collection can be known late, not merely a backfill.
    return close if _stamp(archive).astimezone(_stamp(close).tzinfo).date() > date.fromisoformat(day) else None


def personal_date_only_price_sources(evidence: dict[str, dict], payloads: dict[str, dict]) -> set[str]:
    """Classify only source bodies already verified by the pinned build reader."""
    return {identifier for identifier, source in evidence.items()
            if source["kind"] == "price_archive" and identifier in payloads
            and _date_only_price(source, payloads[identifier])}


def personal_suspension_bridge(row: dict, evidence: dict[str, dict], status_rows: dict) -> str | None:
    """Bridge a verified historical no-trade session only in retrospective derivation.

    The original market-status clock is not changed, and the result does not
    authorize a signal, mark, or trade on the suspended day itself.
    """
    if (row.get("trading_status") != "suspended" or not halt_covers_session(row.get("halt"), row["date"])
            or any(row.get(field) is not None for field in _OHLC)
            or row.get("volume") not in (None, 0) or row.get("status_conflict") is not None):
        return None
    identifier = row.get("status_evidence_id")
    source = evidence.get(identifier)
    observed = status_rows.get((identifier, row["date"]))
    if (source is None or source.get("provider") != EXCHANGE_RECORDS or observed is None
            or observed != {"date": row["date"], "status": "suspended"}
            or _stamp(source["available_at"]) != _stamp(source["collected_at"])
            or row.get("available_at") != source["available_at"]):
        return None
    same_day = [evidence[item] for item in row["evidence_ids"]
                if evidence[item]["kind"] == "trading_status" and (item, row["date"]) in status_rows]
    if source not in same_day or any(
        item.get("provider") != EXCHANGE_RECORDS
        or set(item["request"]) - {"exchange", "symbol", "start", "end"}
        or status_rows[item["id"], row["date"]] != observed
        or _stamp(item["available_at"]) != _stamp(item["collected_at"])
        for item in same_day
    ):
        return None
    close = row["date"] + "T15:00:00+08:00"
    return close if _stamp(source["available_at"]).astimezone(_stamp(close).tzinfo).date() > date.fromisoformat(row["date"]) else None


def personal_reference_release_at(row: dict, evidence: dict, status_rows: dict) -> str | None:
    """An explicitly timestamped, reconciled reference, not a daily price's receipt."""
    if row.get("price_limits") is None:
        return None
    reference = row.get("ex_right_reference") or row.get("previous_close")
    if reference is None:
        return None
    timestamps = []
    for identifier in row["evidence_ids"]:
        source = evidence[identifier]
        observed = status_rows.get((identifier, row["date"])) or {}
        try:
            release = observed.get("available_at")
            if (source["kind"] == "trading_status" and release is not None
                    and _numeric(observed.get("price_reference"), "price_reference") == _numeric(reference, "price_reference")
                    and _stamp(release) <= _stamp(source["available_at"])):
                timestamps.append(release)
        except (ValueError, InvalidOperation):
            continue
    return min(timestamps, key=_stamp) if timestamps else None


def personal_risk_warning_marks(manifest: dict, rows: list[dict], sources: dict, payloads: dict, date_only_ids: set) -> dict:
    """Reconcile restricted-session price evidence independently of trading rules.

    A verified risk-warning quote can mark a retained holding, but cannot
    restore the raw row, ordinary price band, candidate or order eligibility.
    """
    restricted = {(gap["symbol"], gap["date"]) for gap in manifest["quality"]["gaps"]
                  if gap["reason"] == "outside_ordinary_main_board"}
    targets = {(row["symbol"], row["date"]): row for row in rows if (row["symbol"], row["date"]) in restricted}
    if not targets:
        return {}
    selected = {symbol for symbol, _ in targets}
    securities = {row["symbol"]: row["exchange"] for row in manifest["stock_pool"]["securities"] if row["symbol"] in selected}
    _, observed, _ = _source_observations(securities, [Evidence(sources[key], payload) for key, payload in payloads.items()
        if sources[key].get("request", {}).get("symbol") in selected])
    result = {}
    for (symbol, day), raw in targets.items():
        entries = observed.get((symbol, day), [])
        try:
            if set(entry.id for entry in entries) - set(raw["evidence_ids"]):
                continue
            if _consensus(entries, "risk_warning") is not True:
                continue
            status = _status(entries, day)[0]
            candidates = _quote_candidates(entries)
            if status not in (None, "trading") or (status is None and not any(
                entry.row.get("status") == "trading" for entry, _ in candidates
            )):
                continue
            source, quote = _choose_quote(candidates, status)
            actual = _quote_availability(source, day)
            availability = max((_quote_availability(entry, day) for entry, _ in candidates), key=_stamp)
            selection = {**raw, "trading_status": "trading", "close": float(quote["close"]),
                         "close_available_at": actual, "open_source": {"source": source.item.metadata["source"], "evidence_id": source.id}}
            assumed = personal_daily_close_assumption(selection, sources, date_only_ids)
            result[symbol, day] = {"personal_selection_reason": "risk_warning_ordinary_rule_unsupported",
                "personal_valuation_close": float(quote["close"]),
                "personal_valuation_available_at": assumed or availability,
                "personal_valuation_source_available_at": actual,
                "personal_valuation_source": selection["open_source"]}
        except (ValueError, InvalidOperation):
            continue
    return result


def _open_conflict(candidates: list[tuple[Observation, dict]]) -> dict:
    entries = [
        {"source": source.item.metadata["source"], "evidence_id": source.id, "open": float(quote["open"])}
        for source, quote in candidates if quote["open"] is not None
    ]
    duplicates = {entry["source"] for entry in entries if sum(row["source"] == entry["source"] for row in entries) > 1}
    for entry in entries:
        if entry["source"] in duplicates:
            entry["source"] += f" ({entry['evidence_id']})"
    return {"open_conflict": {"sources": entries}}


def _notice_availability(notice: Observation) -> str:
    archive = notice.item.metadata["available_at"]
    observed = notice.row.get("available_at", archive)
    if _stamp(observed) > _stamp(archive):
        raise ValueError("invalid_trading_notice_availability")
    return observed


def _session(symbol, day, observed, profiles, calendar_items, band, prior, calendar_state, tick=_TICK, *, require_status=False):
    items = [entry.item for entry in [*observed, *profiles, *calendar_items]]
    if prior is not None:
        items.append(prior[1])
    row = {
        "date": day, "symbol": symbol, "trading_status": "unknown", **dict.fromkeys(_QUOTE),
        "open_available_at": None, "close_available_at": None, **_availability(items, None),
    }
    candidates = []
    try:
        if calendar_state != "open":
            raise ValueError(f"exchange_calendar_{calendar_state}")
        status, notice, halt = _status(observed, day)
        if require_status and status is None:
            raise ValueError("trading_status_evidence_missing")
        candidates = _quote_candidates(observed)
        if status == "suspended":
            for source, quote in candidates:
                if any(quote[key] is not None for key in _OHLC) or quote["volume"] not in (0, None):
                    row.update(status_evidence_id=notice.id, status_conflict={"price_evidence_id": source.id, "halt": halt})
                    raise ValueError("whole_day_halt_conflicts_with_prices")
            row.update(trading_status="suspended", status_evidence_id=notice.id, halt=halt,
                       available_at=_notice_availability(notice))
            if prior is not None:
                row["previous_close"] = float(prior[0])
            return row, None, prior
        source, quote = _choose_quote(candidates, status, tick)
        if band["state"] == "unknown":
            raise ValueError(band["reason"])
        if band["state"] == "bounded" and (float(quote["low"]) < band["lower"] or float(quote["high"]) > band["upper"]):
            raise ValueError("quote_outside_evidenced_price_band")
        stated_prior = _consensus(observed, "previous_close", numeric=True)
        raw_prior = prior[0] if prior is not None else stated_prior
        if prior is not None and stated_prior is not None and stated_prior != raw_prior:
            raise ValueError("previous_close_conflicts_with_preceding_raw_close")
        if raw_prior is None and not (band["state"] == "unrestricted" and band["listing_session"] == 1):
            raise ValueError("missing_raw_previous_close")
        available = _quote_availability(source, day)
        row.update(trading_status=status or "trading", **{key: float(quote[key]) for key in _OHLC},
                   volume=quote["volume"], previous_close=float(raw_prior) if raw_prior is not None else None,
                   available_at=available, open_available_at=available, close_available_at=available,
                   open_source={"source": source.item.metadata["source"], "evidence_id": source.id})
        if band["state"] == "bounded":
            row["price_limits"] = {**{field: band[field] for field in ("lower", "upper")},
                                   "evidence": f"{band['rule']}; tick={band['tick']}; round=half_up; " + ",".join(row["evidence_ids"])}
            if raw_prior is not None and band["reference"] != float(raw_prior):
                row["ex_right_reference"] = band["reference"]
        if status == "partial_halt":
            row.update(status_evidence_id=notice.id, halt=halt)
        return row, None, (quote["close"], source.item)
    except (ValueError, InvalidOperation) as error:
        if str(error) == "conflicting_open":
            row.update(_open_conflict(candidates))
        return row, str(error), None


def verified_session_ranges(sessions: list[str], verified: set[str]) -> list[dict]:
    """Group adjacent evidenced sessions into inclusive ranges."""
    ranges = []
    start = end = None
    count = 0
    for day in [*sessions, None]:
        if day in verified:
            start = start or day
            end = day
            count += 1
        elif start is not None:
            ranges.append({"start": start, "end": end, "sessions": count})
            start = end = None
            count = 0
    return ranges


def _gap(symbol: str, day: str, reason: str, evidence_ids: list[str]) -> dict:
    return {"date": day, "symbol": symbol, "reason": reason, "impacts": ["execution", "valuation", "warmup"],
            "evidence_ids": evidence_ids}


def _etf_dividend_blockers(securities: dict[str, str], evidence: list[Evidence], first: str, last: str) -> list[dict]:
    queries, events = defaultdict(list), defaultdict(list)
    for item in evidence:
        kind, payload = item.metadata["kind"], item.payload
        if kind == DIVIDEND_QUERY:
            symbol = payload.get("symbol")
            if symbol not in securities:
                raise ValueError(f"Dividend query {item.metadata['id']} is outside this stock pool.")
            if payload.get("status") not in ("no_events", "error") or payload.get("events") != []:
                raise ValueError(f"Dividend query {item.metadata['id']} requires status no_events or error and an empty events array.")
            start, end = (parse_iso_date(payload.get(field)) for field in ("start", "end"))
            queries[symbol].append((item, payload["status"], start <= first and last <= end))
        elif kind == "dividend_announcement":
            events[payload.get("symbol")].append(item)
    blockers = []
    for symbol in sorted(securities):
        found, asked = events[symbol], queries[symbol]
        clean = [item for item, status, covers in asked if status == "no_events" and covers]
        if any(status == "error" for _, status, _ in asked):
            reason, items = "dividend_query_failed", [item for item, status, _ in asked if status == "error"]
        elif asked and not clean:
            reason, items = "dividend_query_coverage_incomplete", [item for item, _, _ in asked]
        elif clean and found:
            reason, items = "dividend_query_conflicts_with_events", [*clean, *found]
        # Event-only imports still undergo economic/date validation in data_replay.
        # They cannot stand in for an explicitly failed or incomplete range query.
        elif clean or any(item.payload.get("stage") == "implementation" and item.payload.get("ex_date") for item in found):
            continue
        else:
            reason, items = "dividend_evidence_missing", []
        blockers.append(_gap(symbol, first, reason, sorted(item.metadata["id"] for item in items)))
    return blockers


def _etf_share_adjustment_blockers(evidence: list[Evidence], bars: list[dict]) -> list[dict]:
    """A split or consolidation needs an exchange reference that reflects its ratio."""
    rows = {(row["symbol"], row["date"]): row for row in bars}
    blockers = []
    for item in evidence:
        if item.metadata["kind"] != "share_adjustment_announcement":
            continue
        payload = item.payload
        symbol, day = payload.get("symbol"), payload.get("ex_date")
        row = rows.get((symbol, day))
        if row is None or row["trading_status"] == "suspended":
            continue
        ids = sorted({*row["evidence_ids"], item.metadata["id"]})
        reference = row.get("ex_right_reference")
        if reference is None or row.get("previous_close") is None:
            blockers.append(_gap(symbol, day, "share_adjustment_reference_unverified", ids))
            continue
        expected = Decimal(str(row["previous_close"])) / _numeric(payload.get("ratio"), "share ratio")
        if abs(Decimal(str(reference)) - expected) > 2 * _ETF_TICK:
            blockers.append(_gap(symbol, day, "share_adjustment_reference_mismatch", ids))
    return blockers


def _etf_evidence_blockers(securities, evidence, calendars, profiles, observed, sessions) -> tuple[list[dict], set[str]]:
    """Name each missing class of authoritative ETF evidence instead of leaving per-day noise."""
    first, last = sessions[0], sessions[-1]
    blockers, unevidenced = [], set()
    for exchange in sorted(set(securities.values())):
        if not any(key[0] == exchange for key in calendars):
            blockers.append(_gap(exchange, first, "exchange_calendar_evidence_missing", []))
    archived = {
        symbol for (symbol, _), entries in observed.items()
        if any(entry.item.metadata["kind"] == "price_archive" for entry in entries)
    }
    noticed = {
        entry.item.metadata["request"].get("symbol") for entries in observed.values() for entry in entries
        if entry.item.metadata["kind"] == "trading_status"
    }
    for symbol in sorted(securities):
        missing = None
        if not profiles[symbol]:
            missing = "etf_listing_profile_missing"
        elif symbol not in archived:
            missing = "unadjusted_daily_bars_missing"
        elif symbol not in noticed:
            missing = "trading_status_evidence_missing"
        if missing:
            unevidenced.add(symbol)
            blockers.append(_gap(symbol, first, missing, []))
    return [*blockers, *_etf_dividend_blockers(securities, evidence, first, last)], unevidenced


def require_calendar_coverage(stock_pool: dict, evidence: list[Evidence], start: str, through: str) -> None:
    """Reject missing or disagreeing natural days at either edge of a requested interval."""
    securities = {row["symbol"]: row["exchange"] for row in stock_pool["securities"]}
    calendars, _, _ = _source_observations(securities, evidence, etf=asset_class(stock_pool) == ETF)
    for day in _days(start, through):
        states = {_calendar_state(calendars.get((exchange, day), [])) for exchange in set(securities.values())}
        if states not in ({"open"}, {"closed"}):
            raise ValueError(f"Missing or conflicting independent calendar coverage on {day}.")


def next_confirmed_session(stock_pool: dict, evidence: list[Evidence], through: str) -> str:
    """Require independent, uninterrupted exchange coverage before choosing the next open."""
    securities = {row["symbol"]: row["exchange"] for row in stock_pool["securities"]}
    calendars, _, _ = _source_observations(securities, evidence, etf=asset_class(stock_pool) == ETF)
    last = max((day for _, day in calendars), default=through)
    first = (date.fromisoformat(through) + timedelta(days=1)).isoformat()
    for day in _days(first, last):
        states = {_calendar_state(calendars.get((exchange, day), [])) for exchange in set(securities.values())}
        if states == {"open"}:
            return day
        if states != {"closed"}:
            break
    raise ValueError(f"Missing independent next-session calendar coverage after {through}.")


def latest_confirmed_session(stock_pool: dict, evidence: list[Evidence], through: str) -> str:
    """Resolve the latest settled session without guessing weekends or exchange holidays."""
    securities = {row["symbol"]: row["exchange"] for row in stock_pool["securities"]}
    calendars, _, _ = _source_observations(securities, evidence, etf=asset_class(stock_pool) == ETF)
    first = min((day for _, day in calendars), default=through)
    for day in reversed(list(_days(first, through))):
        states = {_calendar_state(calendars.get((exchange, day), [])) for exchange in set(securities.values())}
        if states == {"open"}:
            return day
        if states != {"closed"}:
            break
    raise ValueError(f"Missing independent settled-session calendar coverage through {through}.")


def confirmed_sessions(stock_pool: dict, evidence: list[Evidence], start: str, end: str) -> list[str]:
    """Return every session in [start, end] independently confirmed open by every exchange."""
    if start > end:
        return []
    securities = {row["symbol"]: row["exchange"] for row in stock_pool["securities"]}
    calendars, _, _ = _source_observations(securities, evidence, etf=asset_class(stock_pool) == ETF)
    exchanges = set(securities.values())
    open_sessions = []
    for day in _days(start, end):
        states = {_calendar_state(calendars.get((exchange, day), [])) for exchange in exchanges}
        if states == {"open"}:
            open_sessions.append(day)
        elif states != {"closed"}:
            raise ValueError(f"Missing or conflicting independent calendar coverage on {day}.")
    return open_sessions


def normalize_provider_market(
    stock_pool: dict,
    evidence: list[Evidence],
    *,
    market_start: str | None = None,
    market_through: str | None = None,
) -> tuple[list[dict], list[dict], dict]:
    """Align independent price, listing, status and exchange-calendar evidence."""
    securities = {row["symbol"]: row["exchange"] for row in stock_pool["securities"]}
    etf = asset_class(stock_pool) == ETF
    tick = _ETF_TICK if etf else _TICK
    for symbol, exchange in securities.items():
        stock_code(exchange, symbol, etf=etf)
    calendars, observed, profiles = _source_observations(securities, evidence, etf=etf)
    known_sessions = sorted({day for (_, day), entries in calendars.items() if any(entry.row["open"] for entry in entries)})
    sessions = [
        day for day in known_sessions
        if (market_start is None or day >= market_start)
        and (market_through is None or day <= market_through)
    ]
    if not sessions:
        raise ValueError("Provider replay requires an evidenced exchange trading calendar.")
    span = {"start": sessions[0], "end": sessions[-1]}
    bars, calendar, decisions, gaps, export_blockers = [], [], [], [], []
    for day in known_sessions:
        if market_start is not None and day < market_start:
            continue
        items = [entry.item for exchange in sorted(set(securities.values())) for entry in calendars.get((exchange, day), [])]
        calendar.append({"date": day, **_availability(items, max((item.metadata["available_at"] for item in items), key=_stamp))})
    unevidenced = set()
    if etf:
        export_blockers, unevidenced = _etf_evidence_blockers(securities, evidence, calendars, profiles, observed, sessions)
    verified = {symbol: set() for symbol in securities}
    seen = {symbol: set() for symbol in securities}
    prior = {}
    for day in sessions:
        day_calendar = [entry.item for exchange in sorted(set(securities.values())) for entry in calendars.get((exchange, day), [])]
        for symbol, exchange in sorted(securities.items()):
            records = observed.get((symbol, day), [])
            profile = [entry for entry in profiles[symbol] if entry.row["start"] <= day <= entry.row["end"]]
            status_calendar = calendars.get((exchange, day), [])
            if records:
                seen[symbol].add(day)
            band = _decision_etf(exchange, day, records, profile) if etf else _decision(exchange, day, records, profile, calendars)
            row, issue, prior[symbol] = _session(
                symbol, day, records, profile, status_calendar or [Observation(item, {}) for item in day_calendar],
                band, prior.get(symbol), _calendar_state(status_calendar), tick, require_status=etf,
            )
            bars.append(row)
            if issue and etf and not records and band.get("reason") == _BEFORE_LISTING:
                issue = _BEFORE_LISTING
            if issue:
                blocking = etf and issue != _BEFORE_LISTING
                if not (blocking and symbol in unevidenced):
                    (export_blockers if blocking else gaps).append(_gap(symbol, day, issue, row["evidence_ids"]))
            else:
                verified[symbol].add(day)
            if issue and band["state"] != "unknown":
                band = {**{key: band[key] for key in ("rule", "rule_source", "tick", "rounding")},
                        "state": "unknown", "reason": issue}
            decisions.append({"date": day, "symbol": symbol, "exchange": exchange,
                              "trading_status": row["trading_status"], **band, "evidence_ids": row["evidence_ids"]})
    # Do not silently drop a price or status record dated outside all known
    # sessions, or skip an interval the exchange calendars never covered.
    session_set = set(sessions)
    for (symbol, day), records in sorted(observed.items()):
        if (market_start is not None and day < market_start) or (market_through is not None and day > market_through):
            continue
        if day not in session_set:
            export_blockers.append(_gap(symbol, day, "market_record_outside_exchange_sessions", sorted(entry.id for entry in records)))
    for day in _days(sessions[0], sessions[-1]):
        if day not in session_set:
            for symbol, exchange in sorted(securities.items()):
                if (exchange, day) not in calendars:
                    export_blockers.append(_gap(symbol, day, "exchange_calendar_interval_missing", []))
    if etf:
        export_blockers.extend(_etf_share_adjustment_blockers(evidence, bars))
    quality = {
        "sessions": len(sessions), "common_range": span,
        "symbol_coverage": {symbol: span.copy() for symbol in sorted(securities)},
        "market_coverage": {symbol: {
            "observed_start": min(seen[symbol], default=None), "observed_end": max(seen[symbol], default=None),
            "verified_ranges": verified_session_ranges(sessions, verified[symbol]),
        } for symbol in sorted(securities)},
        "common_verified_ranges": verified_session_ranges(sessions, set.intersection(*verified.values())),
        "price_band_decisions": decisions, "gaps": sorted([*gaps, *export_blockers], key=lambda gap: (gap["date"], gap["symbol"], gap["reason"])),
        "market_export_blockers": export_blockers,
    }
    if etf:
        quality["etf_replay"] = {
            "version": ETF_REPLAY_VERSION, "tick": float(_ETF_TICK), "price_basis": "unadjusted",
            "execution_convention": "actual-open-lot-v1: next-session open",
            "intraday_t_plus_0": "not modeled; same-day ETF trading still executes at the next session's actual open",
            "dividend_tax": "none",
        }
    return calendar, bars, quality


def provider_snapshot_payload(manifest: dict, snapshot: dict) -> dict:
    """Bind the market evidence to the current Snapshot schema for its data kind."""
    blockers = manifest["quality"]["market_export_blockers"]
    if blockers:
        gap = blockers[0]
        raise ValueError(f"Cannot export {gap['symbol']} {gap['date']}: {gap['reason']}.")
    if manifest["data_kind"] == "synthetic":
        if any(row["trading_status"] == "partial_halt" for row in snapshot["raw_bars"]):
            raise ValueError("The synthetic Snapshot schema cannot seal partial-halt execution evidence.")
        return snapshot
    evidence = manifest["evidence"]
    rule = manifest["rules"]["derivation"]
    return {
        **snapshot, "schema_version": 3, "stock_execution_precheck": STOCK_EXECUTION_PRECHECK,
        "evidence": {"items": [{
            "id": item["id"], "kind": _STATUS_NOTICE if item["kind"] == "trading_status" else item["kind"],
            "reference": item["source"], "sha256": item["sha256"], "available_at": item["available_at"],
            **({"original_sha256": item["original"]["sha256"]} if "original" in item else {}),
        } for item in evidence]},
        "derivation": {
            "rule_version": rule,
            "method": STOCK_PIT_DERIVATION_METHOD if rule == STOCK_PIT_DERIVATION_RULE else DERIVATION_METHOD,
            "evidence": [item["id"] for item in evidence],
        },
    }
