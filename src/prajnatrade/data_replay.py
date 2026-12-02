"""Normalize operator-supplied evidence into stock Snapshot records."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from prajnatrade.snapshot import KINDS, parse_iso_date, stock_pool_lots
from prajnatrade.trading_status import CN_TZ

EXPORTER = "snapshot-json-v1"
REPLAY_VERSION = "synthetic-main-board-replay-v1"
DERIVATION_RULE = "stock-cash-total-return-v1"
EVIDENCE_KINDS = frozenset({"exchange_calendar", "price_archive", "dividend_announcement"})


@dataclass(frozen=True)
class Evidence:
    metadata: dict
    payload: dict


def evidence_instant(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"Evidence {field} must be a timestamp with a timezone.")
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError(f"Evidence {field} must include a timezone.")
    return stamp


def _availability(item: Evidence, *, available_at: str | None = None) -> dict:
    metadata = item.metadata
    return {
        "collected_at": metadata["collected_at"],
        "available_at": available_at if available_at is not None else metadata["available_at"],
        "availability_evidence": metadata["source"],
        "evidence_ids": [metadata["id"]],
    }


def _positive(value: object, field: str) -> Decimal:
    if type(value) not in (int, float):
        raise ValueError(f"{field} must be a positive number.")
    value = Decimal(str(value))
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{field} must be a positive number.")
    return value


def normalize_market(stock_pool: dict, evidence: list[Evidence]) -> tuple[list, list, dict]:
    """Normalize the fixture calendar and ordinary, continuously traded main-board bars."""
    securities = {row["symbol"]: row["exchange"] for row in stock_pool["securities"]}
    calendars = [item for item in evidence if item.metadata["kind"] == "exchange_calendar"]
    if len(calendars) != 1 or not isinstance(calendars[0].payload.get("sessions"), list):
        raise ValueError("Replay requires one exchange calendar with a sessions array.")
    calendar_item = calendars[0]
    sessions = sorted(parse_iso_date(day) for day in calendar_item.payload["sessions"])
    if len(sessions) < 5 or len(set(sessions)) != len(sessions):
        raise ValueError("Replay requires at least five unique trading sessions.")
    calendar = [{"date": day, **_availability(calendar_item)} for day in sessions]
    by_symbol = {}
    for item in evidence:
        if item.metadata["kind"] != "price_archive":
            continue
        symbol = item.payload.get("symbol")
        if not isinstance(symbol, str) or securities.get(symbol) != item.payload.get("exchange") or symbol not in securities:
            raise ValueError(f"Price archive has an unexpected symbol or exchange: {symbol!r}.")
        if symbol in by_symbol:
            raise ValueError(f"Duplicate price archive for {symbol}.")
        if item.payload.get("price_basis") != "unadjusted" or item.payload.get("volume_unit") != "shares":
            raise ValueError(f"Price archive for {symbol} must use unadjusted prices and volume in shares.")
        by_symbol[symbol] = _normalize_bars(item, sessions)
    if set(by_symbol) != set(securities):
        raise ValueError(f"Missing price archive for {', '.join(sorted(securities.keys() - by_symbol.keys()))}.")
    bars = sorted((row for group in by_symbol.values() for row in group), key=lambda row: (row["date"], row["symbol"]))
    coverage = {symbol: {"start": sessions[0], "end": sessions[-1]} for symbol in securities}
    return calendar, bars, coverage


def _normalize_bars(item: Evidence, sessions: list[str]) -> list[dict]:
    prices = item.payload.get("bars")
    symbol = item.payload["symbol"]
    if not isinstance(prices, list) or not all(isinstance(row, dict) for row in prices):
        raise ValueError(f"Price archive for {symbol} needs an array of bars.")
    ordered = sorted(prices, key=lambda row: parse_iso_date(row.get("date")))
    if [row["date"] for row in ordered] != sessions:
        raise ValueError(f"Price archive for {symbol} must match the synthetic exchange calendar.")
    previous_close = None
    bars = []
    for day, row in zip(sessions, ordered, strict=True):
        try:
            stated_previous = _positive(row.get("previous_close"), "previous_close")
            if previous_close is not None and stated_previous != previous_close:
                raise ValueError("Previous close does not match the preceding raw close.")
            previous_close = _positive(row.get("close"), "close")
            opening, high, low = (_positive(row.get(key), key) for key in ("open", "high", "low"))
            if low > min(opening, previous_close) or high < max(opening, previous_close):
                raise ValueError("Invalid daily OHLC range.")
            if type(row.get("volume")) is not int or row["volume"] <= 0:
                raise ValueError("A trading bar requires positive whole-share volume.")
            reference = _positive(row.get("ex_right_reference", row["previous_close"]), "limit reference")
            limits = _fixture_limits(reference, item.metadata["id"])
            if limits["lower"] <= 0 or limits["upper"] <= limits["lower"] or row["low"] < limits["lower"] or row["high"] > limits["upper"]:
                raise ValueError("Daily prices are outside the fixture price band.")
        except (ValueError, InvalidOperation) as error:
            raise ValueError(f"{symbol} {day}: {error}") from error
        close_at = day + "T15:00:00+08:00"
        if evidence_instant(close_at, "bar availability") > evidence_instant(item.metadata["available_at"], "available_at"):
            raise ValueError(f"{symbol} {day}: bar closes after the archive's stated availability.")
        bars.append({
            "date": day, "symbol": symbol, "trading_status": "trading",
            **{key: float(row[key]) for key in ("open", "high", "low", "close", "previous_close")},
            "volume": row["volume"],
            **({"ex_right_reference": row["ex_right_reference"]} if "ex_right_reference" in row else {}),
            "price_limits": limits, **_availability(item, available_at=close_at),
        })
    return bars


def _fixture_limits(reference: Decimal, evidence_id: str) -> dict:
    """The golden fixture's fixed band, with prices rounded to the nearest fen."""
    tick = Decimal("0.01")
    return {
        "lower": float((reference * Decimal("0.90")).quantize(tick, rounding=ROUND_HALF_UP)),
        "upper": float((reference * Decimal("1.10")).quantize(tick, rounding=ROUND_HALF_UP)),
        "evidence": f"{REPLAY_VERSION}:{evidence_id}; tick=0.01; round=half_up",
    }


def normalize_dividends(evidence: list[Evidence]) -> tuple[list[dict], list[dict]]:
    """Normalize the fixture's verified CNY cash implementation terms."""
    facts, actions, seen = [], [], set()
    for item in evidence:
        if item.metadata["kind"] != "dividend_announcement":
            continue
        terms = item.payload
        if (terms.get("security_class"), terms.get("currency"), terms.get("stage")) != ("A_share", "CNY", "implementation"):
            raise ValueError("Fixture dividends require a CNY A-share implementation.")
        symbol, event_id = terms.get("symbol"), terms.get("event_id")
        if not all(isinstance(key, str) and key.strip() for key in (symbol, event_id)):
            raise ValueError("A dividend needs a symbol and event_id.")
        if (symbol, event_id) in seen:
            raise ValueError(f"Duplicate fixture dividend {symbol} {event_id}.")
        seen.add((symbol, event_id))
        amount = _positive(terms.get("amount"), "dividend amount")
        unit = terms.get("amount_unit")
        if unit not in ("per_share", "per_10_shares"):
            raise ValueError("Unsupported dividend amount unit.")
        per_share = float(amount / (10 if unit == "per_10_shares" else 1))
        record, ex_date, pay = (parse_iso_date(terms.get(key)) for key in ("record_date", "ex_date", "pay_date"))
        availability = _availability(item)
        stamp = evidence_instant(availability["available_at"], "available_at")
        published = stamp.astimezone(CN_TZ).date().isoformat()
        if not published <= record < ex_date <= pay:
            raise ValueError(f"{symbol} {event_id}: inconsistent dividend dates.")
        facts.append({
            "symbol": symbol, "event_id": event_id,
            "stage": "implementation", "security_class": "A_share", "currency": "CNY",
            "amount": terms["amount"], "amount_unit": unit, "cash_per_share_cny": per_share,
            "source": item.metadata["source"], "date": published,
            "record_date": record, "ex_date": ex_date, "pay_date": pay, **availability,
        })
        actions.append({
            "date": ex_date, "symbol": symbol, "event_id": event_id,
            "type": "cash_dividend", "cash_per_share": per_share,
            "record_date": record, "pay_date": pay, "terms_evidence": item.metadata["id"],
            **availability,
        })
    return facts, actions


def derive_stock_series(bars: list[dict], actions: list[dict]) -> list[dict]:
    """Compound (raw close + CNY cash per old share) / raw prior close."""
    by_session = {}
    for action in actions:
        key = (action["symbol"], action["date"])
        if key in by_session:
            raise ValueError(f"Multiple fixture cash events for {key[0]} on {key[1]}.")
        by_session[key] = action
    values, provenance, rows = {}, {}, []
    for bar in bars:
        symbol = bar["symbol"]
        close, prior = (Decimal(str(bar[key])) for key in ("close", "previous_close"))
        action = by_session.get((symbol, bar["date"]))
        cash = Decimal(str(action["cash_per_share"])) if action else Decimal(0)
        value = values[symbol] * (close + cash) / prior if symbol in values else close
        values[symbol] = value
        evidence_ids, collected_at = provenance.get(symbol, (set(), bar["collected_at"]))
        contributing = [bar, action] if action else [bar]
        for row in contributing:
            evidence_ids.update(row["evidence_ids"])
            collected_at = max(collected_at, row["collected_at"], key=lambda stamp: evidence_instant(stamp, "collected_at"))
        provenance[symbol] = (evidence_ids, collected_at)
        rows.append({
            "date": bar["date"], "symbol": symbol, "value": float(value),
            "collected_at": collected_at, "available_at": bar["available_at"],
            "availability_evidence": ";".join(sorted(evidence_ids)), "evidence_ids": sorted(evidence_ids),
        })
    return rows


def replay(stock_pool: dict, evidence: list[Evidence]) -> tuple[dict, dict]:
    stock_pool_lots(stock_pool)
    calendar, bars, coverage = normalize_market(stock_pool, evidence)
    facts, actions = normalize_dividends(evidence)
    dates = {row["date"] for row in calendar}
    for action in actions:
        if action["symbol"] not in coverage or action["date"] not in dates:
            raise ValueError("Dividend implementation must identify an in-pool ex-date in the calendar.")
    if "dividend_tax_policy" in stock_pool:
        raise ValueError("Data replay uses gross dividends without a tax policy.")
    rows = {
        "calendar": calendar, "raw_bars": bars, "dividend_facts": facts,
        "corporate_actions": actions, "derived": derive_stock_series(bars, actions),
    }
    quality = {
        "sessions": len(calendar),
        "common_range": {"start": calendar[0]["date"], "end": calendar[-1]["date"]},
        "symbol_coverage": coverage, "gaps": [],
    }
    return rows, quality


def snapshot_payload(manifest: dict, rows: dict) -> dict:
    if manifest["exporter_version"] != EXPORTER:
        raise ValueError(f"Unsupported build exporter {manifest['exporter_version']!r}.")
    range_ = manifest["quality"]["common_range"]
    roles = {"calendar": {"exchange_calendar"}, "raw_bars": {"price_archive"},
             "corporate_actions": {"dividend_announcement"}, "derived": EVIDENCE_KINDS}
    sources = {}
    for kind in KINDS:
        evidence = [item for item in manifest["evidence"] if item["kind"] in roles[kind]]
        latest = evidence or manifest["evidence"]
        sources[kind] = {
            "source": "operator-local-replay",
            "version": manifest["rules"]["replay"],
            "coverage_start": range_["start"], "coverage_end": range_["end"],
            "available_at": max((item["available_at"] for item in latest), key=lambda value: evidence_instant(value, "available_at")),
            "collected_at": max((item["collected_at"] for item in latest), key=lambda value: evidence_instant(value, "collected_at")),
            "availability_evidence": ";".join(item["id"] for item in evidence) or "no fixture announcements",
        }
    return {
        "schema_version": 1, "data_kind": manifest["data_kind"], "raw_price_basis": "unadjusted",
        "stock_pool": manifest["stock_pool"], "sources": sources,
        "symbol_coverage": manifest["quality"]["symbol_coverage"],
        "derivation_rule_version": manifest["rules"]["derivation"],
        **rows,
    }
