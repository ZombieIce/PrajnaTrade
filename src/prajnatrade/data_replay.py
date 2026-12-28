"""Normalize operator-supplied evidence into stock Snapshot records."""

from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from prajnatrade.asset_class import ETF, asset_class
from prajnatrade.dividend_facts import for_decision, normalized_amount
from prajnatrade.snapshot import KINDS, STOCK_PIT_DERIVATION_RULE, parse_iso_date, stock_pool_lots
from prajnatrade.stock_dividends import (
    ISSUER_ANNOUNCEMENT,
    VENDOR,
    dividend_close,
    dividend_cutoff,
    event_terms,
)
from prajnatrade.trading_status import CN_TZ, confirmed_no_trade_shape, halt_conflicts_with_trade

EXPORTER = "snapshot-json-v1"
REPLAY_VERSION = "synthetic-main-board-replay-v1"
DERIVATION_RULE = STOCK_PIT_DERIVATION_RULE
ACTION_KINDS = frozenset({"dividend_announcement", "share_adjustment_announcement"})
DIVIDEND_QUERY = "dividend_query"
EVIDENCE_KINDS = ACTION_KINDS | {"exchange_calendar", "price_archive", DIVIDEND_QUERY}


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
        close_at = day + "T15:00:00+08:00"
        if evidence_instant(close_at, "bar availability") > evidence_instant(item.metadata["available_at"], "available_at"):
            raise ValueError(f"{symbol} {day}: bar closes after the archive's stated availability.")
        if row.get("trading_status") == "suspended":
            no_trade, _ = confirmed_no_trade_shape(row, data_kind="synthetic")
            if not no_trade or not isinstance(row.get("status_evidence"), str) or not row["status_evidence"].strip():
                raise ValueError(f"{symbol} {day}: suspension needs consistent whole-session status evidence.")
            bars.append({
                "date": day, "symbol": symbol, "trading_status": "suspended", "volume": row.get("volume"),
                **dict.fromkeys(("open", "high", "low", "close")),
                **_availability(item, available_at=close_at), "status_evidence": row["status_evidence"],
            })
            continue
        if row.get("trading_status", "trading") != "trading":
            raise ValueError(f"{symbol} {day}: unsupported fixture trading status.")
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


def _dividend_observation(item: Evidence, data_kind: str, security_class: str) -> dict:
    terms = item.payload
    symbol, event_id, stage = (terms.get(key) for key in ("symbol", "event_id", "stage"))
    if not all(isinstance(key, str) and key.strip() for key in (symbol, event_id)):
        raise ValueError("A dividend needs a symbol and event_id.")
    if stage not in ("proposal", "implementation", "correction"):
        raise ValueError(f"{symbol} {event_id}: unsupported dividend stage {stage!r}.")
    availability = _availability(item)
    stamp = evidence_instant(availability["available_at"], "available_at")
    fact = {
        "symbol": symbol, "event_id": event_id, "stage": stage,
        "source": item.metadata["source"], "date": stamp.astimezone(CN_TZ).date().isoformat(),
        **availability,
    }
    if (source_role := item.metadata.get("source_role")) is not None or data_kind == "real":
        fact["source_role"] = source_role or VENDOR
    for key in ("security_class", "currency", "implementation_reference"):
        if (value := terms.get(key)) is not None:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{symbol} {event_id}: invalid {key}.")
            fact[key] = value
    if fact.get("source_role") == ISSUER_ANNOUNCEMENT and stage != "proposal" and "implementation_reference" not in fact:
        raise ValueError(f"{symbol} {event_id}: issuer implementation terms require implementation_reference.")
    for key in ("record_date", "ex_date", "pay_date"):
        if terms.get(key) is not None:
            fact[key] = parse_iso_date(terms[key])
    if terms.get("amount") is not None or terms.get("amount_unit") is not None:
        fact["amount"], fact["amount_unit"] = terms.get("amount"), terms.get("amount_unit")
        if fact["amount_unit"] not in ("per_share", "per_10_shares") or fact.get("currency") is None:
            raise ValueError(f"{symbol} {event_id}: an original amount needs a currency and supported unit.")
        _positive(fact["amount"], "dividend amount")
        per_share = normalized_amount(fact)
        if fact.get("currency") == "CNY" and fact.get("security_class") in (None, security_class):
            fact["cash_per_share_cny"] = per_share
    if terms.get("cash_per_share_cny") is not None:
        reported = float(_positive(terms["cash_per_share_cny"], f"reported gross CNY per {security_class} share"))
        if fact.get("cash_per_share_cny", reported) != reported:
            raise ValueError(f"{symbol} {event_id}: reported CNY amount contradicts original amount.")
        if fact.get("security_class") not in (None, security_class):
            raise ValueError(f"{symbol} {event_id}: a CNY equivalent requires {security_class} terms.")
        fact["cash_per_share_cny"] = reported
    if "cash_per_share_cny" in fact:
        fact["cash_basis"] = f"{security_class}_gross_cny"
    return fact


def _visible_terms(facts: list[dict], cutoff: datetime) -> tuple[dict, list[str], list[dict]]:
    stages = {group["stage"]: group["observations"] for group in for_decision(facts, cutoff)}
    if not stages.get("implementation"):
        return {}, [], []
    return event_terms(stages["implementation"], stages.get("correction", []))


def _event_provenance(rows: list[dict]) -> dict:
    return {
        **{
            field: max((row[field] for row in rows if row.get(field) is not None),
                       key=datetime.fromisoformat, default=None)
            for field in ("available_at", "collected_at")
        },
        "evidence_ids": sorted({item for row in rows for item in row["evidence_ids"]}),
    }


def _cash_action(symbol: str, event_id: str, facts: list[dict], ex_date: str, security_class: str) -> dict | None:
    effective_close = dividend_close(ex_date)
    cutoffs = {max(effective_close, datetime.fromisoformat(row["available_at"])) for row in facts}
    for cutoff in sorted(cutoffs):
        terms, conflicts, observations = _visible_terms(facts, cutoff)
        record = terms.get("record_date")
        pay = terms.get("pay_date")
        amount = terms.get("cash_per_share")
        if _economic_gap(terms, conflicts, ex_date, security_class) is None and _payment_gap(terms, conflicts, ex_date) is None:
            provenance = _event_provenance(observations)
            linked = ";".join(provenance["evidence_ids"])
            return {
                "date": ex_date, "symbol": symbol, "event_id": event_id,
                "type": "cash_dividend", "sequence": 1, "cash_per_share": amount,
                "settlement_basis": f"{security_class}_gross_cny",
                "record_date": record, "pay_date": pay, "terms_evidence": linked,
                "availability_evidence": linked, **provenance,
            }
    return None


@dataclass(frozen=True)
class CashEvent:
    symbol: str
    event_id: str
    ex_date: str
    record_date: str
    observations: list[dict]
    source_facts: list[dict]
    cash_per_share: Decimal
    security_class: str


def _dividend_events(facts: list[dict]) -> dict[tuple[str, str], list[dict]]:
    grouped = {}
    for fact in facts:
        grouped.setdefault((fact["symbol"], fact["event_id"]), []).append(fact)
    return grouped


def _reported_ex_dates(group: list[dict]) -> set[str]:
    implementations = [row for row in group if row["stage"] == "implementation"]
    issuer = [row for row in implementations if row.get("source_role") == ISSUER_ANNOUNCEMENT]
    if issuer:
        issuer_dates = {row["ex_date"] for row in issuer if "ex_date" in row}
        if issuer_dates:
            return issuer_dates
        references = {row["implementation_reference"] for row in issuer}
        linked_dates = {
            row["ex_date"] for row in group
            if row.get("implementation_reference") in references and "ex_date" in row and row["stage"] != "proposal"
        }
        if linked_dates:
            return linked_dates
    return {row["ex_date"] for row in implementations or group if "ex_date" in row}


def _economic_gap(terms: dict, conflicts: list[str], ex_date: str, security_class: str) -> str | None:
    if set(conflicts) - {"pay_date"}:
        return "conflicting_dividend_terms"
    if not terms:
        return "implementation_evidence_missing"
    record = terms.get("record_date")
    if record is not None and record >= ex_date:
        return "invalid_dividend_dates"
    if terms.get("ex_date") != ex_date or record is None:
        return "entitlement_dates_unverified"
    if terms.get("security_class") != security_class or terms.get("cash_per_share") is None:
        return "cash_amount_unverified"
    return None


def normalize_dividends(
    evidence: list[Evidence], data_kind: str, *, security_class: str = "A_share",
) -> tuple[list[dict], list[dict], list[CashEvent]]:
    """Keep source observations and resolve cash separately for index and account."""
    facts = [
        _dividend_observation(item, data_kind, security_class)
        for item in evidence if item.metadata["kind"] == "dividend_announcement"
    ]
    actions, ex_terms = cash_events_from_facts(facts, security_class=security_class)
    return facts, actions, ex_terms


def cash_events_from_facts(facts: list[dict], *, security_class: str = "A_share") -> tuple[list[dict], list[CashEvent]]:
    """Reuse the same time-qualified economics for a verified research view."""
    actions, ex_terms = [], []
    for (symbol, event_id), group in sorted(_dividend_events(facts).items()):
        for ex_date in sorted(_reported_ex_dates(group)):
            terms, conflicts, observations = _visible_terms(group, dividend_close(ex_date))
            if _economic_gap(terms, conflicts, ex_date, security_class) is not None:
                continue
            ex_terms.append(CashEvent(
                symbol, event_id, ex_date, terms["record_date"], observations, group,
                Decimal(str(terms["cash_per_share"])), security_class,
            ))
            if (action := _cash_action(symbol, event_id, group, ex_date, security_class)) is not None:
                actions.append(action)
            break
    return actions, ex_terms


def normalize_shares(evidence: list[Evidence]) -> list[dict]:
    actions = []
    for item in evidence:
        if item.metadata["kind"] != "share_adjustment_announcement":
            continue
        terms = item.payload
        symbol, event_id, date = (terms.get(key) for key in ("symbol", "event_id", "ex_date"))
        try:
            date = parse_iso_date(date)
            if not all(isinstance(value, str) and value.strip() for value in (symbol, event_id)):
                raise ValueError("A share adjustment needs a symbol and event_id.")
            if (
                terms.get("type", "share_adjustment") != "share_adjustment"
                or terms.get("ratio_unit") != "new_shares_per_old_share"
            ):
                raise ValueError("Unsupported share adjustment type or ratio convention.")
            ratio = _positive(terms.get("ratio"), "share ratio")
            open_at = dividend_close(date).replace(hour=9, minute=30)
            if evidence_instant(item.metadata["available_at"], "available_at") > open_at:
                raise ValueError("Share adjustment terms are unavailable by the effective open.")
        except ValueError as error:
            raise ValueError(f"{symbol} {date}: {error}") from error
        actions.append({
            "date": date, "symbol": symbol, "event_id": event_id, "type": "share_adjustment",
            "ratio": float(ratio), "sequence": 2, "terms_evidence": item.metadata["id"],
            **_availability(item),
        })
    return actions


@dataclass
class _RecognizedCash:
    event: CashEvent
    ex_value_per_old_share: Decimal
    incorporated_amount: Decimal
    checked_at: datetime

    def amendment(self, cutoff: datetime) -> tuple[Decimal, list[dict]]:
        if not any(
            self.checked_at < datetime.fromisoformat(row["available_at"]) <= cutoff
            for row in self.event.source_facts
        ):
            return Decimal(1), []
        self.checked_at = cutoff
        terms, conflicts, observations = _visible_terms(self.event.source_facts, cutoff)
        if not terms or set(conflicts) - {"pay_date"}:
            return Decimal(1), []
        if (terms["record_date"], terms["ex_date"]) != (self.event.record_date, self.event.ex_date):
            raise ValueError(
                f"{self.event.symbol} {self.event.ex_date}: "
                f"unsupported amendment to entitlement dates for {self.event.event_id}."
            )
        if terms["security_class"] != self.event.security_class or terms["cash_per_share"] is None:
            return Decimal(1), []
        amount = Decimal(str(terms["cash_per_share"]))
        if amount == self.incorporated_amount:
            return Decimal(1), []
        factor = (self.ex_value_per_old_share + amount) / (
            self.ex_value_per_old_share + self.incorporated_amount
        )
        self.incorporated_amount = amount
        return factor, observations


def _single_per_session(events):
    indexed = {}
    for symbol, day, event in events:
        if (symbol, day) in indexed:
            raise ValueError(f"{symbol} {day}: multiple actions of the same kind are unsupported.")
        indexed[symbol, day] = event
    return indexed


def derive_stock_series(bars: list[dict], cash: list[CashEvent], shares: list[dict]) -> list[dict]:
    """Compound raw-close returns and apply each late cash amendment prospectively."""
    cash_by_session = _single_per_session((event.symbol, event.ex_date, event) for event in cash)
    shares_by_session = _single_per_session((row["symbol"], row["date"], row) for row in shares)
    anchors, recognized, rows = {}, {}, []
    for bar in bars:
        symbol, day = bar["symbol"], bar["date"]
        event = cash_by_session.get((symbol, day))
        share_action = shares_by_session.get((symbol, day))
        cutoff = dividend_close(day)
        value = None
        price_source = {**bar, "available_at": bar.get("close_available_at") or bar["available_at"]}
        inputs = [price_source]
        trusted_close = (
            bar["trading_status"] in ("trading", "partial_halt")
            and bar.get("close") is not None and price_source["available_at"] is not None
            and bar.get("status_conflict") is None
            and not halt_conflicts_with_trade(bar.get("halt"), day, bar)
        )
        if not trusted_close:
            if event or share_action:
                raise ValueError(f"{symbol} {day}: an action requires a trusted close on its ex-date.")
            confirmed, _ = confirmed_no_trade_shape(
                bar, data_kind="synthetic", schema_version=3 if "status_evidence_id" in bar else None,
            )
            if confirmed and bar["available_at"] is not None:
                status = "confirmed_suspension"
                if symbol in anchors:
                    prior_close, prior_value, previous_basis = anchors[symbol]
                    anchors[symbol] = prior_close, prior_value, _event_provenance([previous_basis, bar])
            else:
                status = "missing_trusted_close"
                anchors.pop(symbol, None)
                recognized.pop(symbol, None)
        else:
            close = Decimal(str(bar["close"]))
            ratio = Decimal(str(share_action["ratio"])) if share_action else Decimal(1)
            amount = event.cash_per_share if event else Decimal(0)
            anchor = anchors.get(symbol)
            if anchor is None:
                value, status = close, "base_excludes_effective_actions" if event or share_action else "base"
            else:
                prior_close, prior_value, prior_provenance = anchor
                inputs.append(prior_provenance)
                value, status = prior_value * (ratio * close + amount) / prior_close, "return"
                for booked in recognized.get(symbol, []):
                    factor, amendment_evidence = booked.amendment(cutoff)
                    value *= factor
                    inputs.extend(amendment_evidence)
                if event:
                    recognized.setdefault(symbol, []).append(_RecognizedCash(event, ratio * close, amount, cutoff))
            if event:
                inputs.extend(event.observations)
            if share_action:
                inputs.append(share_action)
            anchors[symbol] = close, value, _event_provenance(inputs)
        provenance = _event_provenance(inputs)
        rows.append({
            "date": day, "symbol": symbol, "value": float(value) if value is not None else None,
            "derivation_status": status,
            "availability_evidence": ";".join(provenance["evidence_ids"]) or None,
            **provenance,
        })
    return rows


def _payment_gap(terms: dict, conflicts: list[str], ex_date: str) -> str | None:
    if "pay_date" in conflicts:
        return "conflicting_dividend_terms"
    pay_date = terms.get("pay_date")
    if pay_date is None:
        return "dividend_pay_date_unverified"
    return "invalid_dividend_dates" if pay_date < ex_date else None


def _dividend_gap(
    symbol: str, event_id: str, day: str, ex_date: str, reason: str,
    observations: list[dict], conflicts: list[str], *, economic: bool = False,
) -> dict:
    provenance = _event_provenance(observations)
    return {
        "symbol": symbol, "date": day, "event_id": event_id, "ex_date": ex_date,
        "reason": reason, "impacts": ["valuation", "warmup"] if economic else ["valuation"],
        "available_at": provenance["available_at"], "evidence_ids": provenance["evidence_ids"],
        **({"conflict_fields": conflicts} if conflicts else {}),
    }


def _payment_day(sessions: list[str], day: str) -> str | None:
    index = bisect_left(sessions, day)
    return sessions[index] if index < len(sessions) else None


def _available_session(sessions: list[str], fact: dict, decision_policy: dict | None, *, end_of_day: bool = False) -> str | None:
    day = fact["date"]
    index = bisect_left(sessions, day)
    if (
        index < len(sessions) and sessions[index] == day
        and evidence_instant(fact["available_at"], "available_at") > dividend_cutoff(day, decision_policy, end_of_day=end_of_day)
    ):
        index += 1
    return sessions[index] if index < len(sessions) else None


def dividend_gaps(
    facts: list[dict], sessions: list[str], decision_policy: dict | None = None, *,
    security_class: str = "A_share", end_of_day: bool = False,
) -> list[dict]:
    """Qualify entitlement at the effective close and payment at historical decision cutoffs."""
    gaps = []
    calendar = set(sessions)
    for (symbol, event_id), group in sorted(_dividend_events(facts).items()):
        for ex_date in sorted(_reported_ex_dates(group) & calendar):
            terms, conflicts, evidence = _visible_terms(group, dividend_close(ex_date))
            if (issue := _economic_gap(terms, conflicts, ex_date, security_class)) is not None:
                gaps.append(_dividend_gap(
                    symbol, event_id, ex_date, ex_date, issue, evidence or group, conflicts, economic=True,
                ))
                continue

            terms, conflicts, evidence = _visible_terms(group, dividend_cutoff(ex_date, decision_policy, end_of_day=end_of_day))
            issue = _economic_gap(terms, conflicts, ex_date, security_class) or _payment_gap(terms, conflicts, ex_date)
            ex_issue = issue
            action = _cash_action(symbol, event_id, group, ex_date, security_class)
            if issue == "dividend_pay_date_unverified" and action is not None:
                issue, evidence = "dividend_pay_date_after_cutoff", [action]
            if issue is not None:
                gaps.append(_dividend_gap(symbol, event_id, ex_date, ex_date, issue, evidence, conflicts))

            # A scheduled payment is assessed on the first session eligible to
            # settle it. Later proof cannot make this historical close complete.
            if action is not None:
                pay_day = _payment_day(sessions, action["pay_date"])
                if pay_day is not None and pay_day > ex_date:
                    cutoff = dividend_cutoff(pay_day, decision_policy, end_of_day=end_of_day)
                    terms, conflicts, evidence = _visible_terms(group, cutoff)
                    issue = _economic_gap(terms, conflicts, ex_date, security_class) or _payment_gap(terms, conflicts, ex_date)
                    if issue == "dividend_pay_date_unverified":
                        issue, evidence = "dividend_pay_date_after_cutoff", [action]
                    if issue is not None:
                        gaps.append(_dividend_gap(
                            symbol, event_id, pay_day, ex_date, issue, evidence or group, conflicts,
                        ))

            # Surface later disputes or invalid dates as they first become
            # visible, even when the original payment was never verified.
            prior_issue = ex_issue
            subsequent_sessions = {
                _available_session(sessions, row, decision_policy, end_of_day=end_of_day) for row in group
            }
            for day in sorted(day for day in subsequent_sessions if day is not None and day > ex_date):
                cutoff = dividend_cutoff(day, decision_policy, end_of_day=end_of_day)
                terms, conflicts, evidence = _visible_terms(group, cutoff)
                economic_issue = _economic_gap(terms, conflicts, ex_date, security_class)
                issue = economic_issue or _payment_gap(terms, conflicts, ex_date)
                if issue in ("conflicting_dividend_terms", "invalid_dividend_dates") and issue != prior_issue:
                    gap = _dividend_gap(
                        symbol, event_id, day, ex_date, issue, evidence or group, conflicts,
                        economic=economic_issue is not None,
                    )
                    if gap not in gaps:
                        gaps.append(gap)
                prior_issue = issue
    return gaps


def replay(
    stock_pool: dict,
    evidence: list[Evidence],
    *,
    data_kind: str,
    market_start: str | None = None,
    market_through: str | None = None,
) -> tuple[dict, dict]:
    from prajnatrade.market_replay import normalize_provider_market, uses_provider_market

    stock_pool_lots(stock_pool)
    etf = asset_class(stock_pool) == ETF
    if etf and not uses_provider_market(evidence):
        raise ValueError("A cn_etf stock_pool requires provider market evidence.")
    if not etf and any(item.metadata["kind"] == DIVIDEND_QUERY for item in evidence):
        raise ValueError("dividend_query evidence is supported only for cn_etf pools.")
    if uses_provider_market(evidence):
        calendar, bars, market_quality = normalize_provider_market(
            stock_pool, evidence, market_start=market_start, market_through=market_through,
        )
        coverage = market_quality["symbol_coverage"]
    else:
        calendar, bars, coverage = normalize_market(stock_pool, evidence)
        market_quality = {
            "sessions": len(calendar),
            "common_range": {"start": calendar[0]["date"], "end": calendar[-1]["date"]},
            "symbol_coverage": coverage, "gaps": [],
        }
    security_class = "ETF" if etf else "A_share"
    facts, actions, ex_terms = normalize_dividends(evidence, data_kind, security_class=security_class)
    share_actions = normalize_shares(evidence)
    dates = {row["date"] for row in calendar}
    if any(row["symbol"] not in coverage for row in facts):
        raise ValueError("Dividend facts must identify an in-pool symbol.")
    for symbol, day in [(event.symbol, event.ex_date) for event in ex_terms] + [
        (action["symbol"], action["date"]) for action in share_actions
    ]:
        if symbol not in coverage or day not in dates:
            raise ValueError(f"{symbol} {day}: action is outside the pool or calendar.")
    actions = sorted(actions + share_actions, key=lambda row: (row["date"], row["symbol"], row["sequence"]))
    if "dividend_tax_policy" in stock_pool:
        raise ValueError("Data replay uses gross dividends without a tax policy.")
    rows = {
        "calendar": calendar, "raw_bars": bars, "dividend_facts": facts,
        "corporate_actions": actions, "derived": derive_stock_series(bars, ex_terms, share_actions),
    }
    cash_gaps = dividend_gaps(facts, [row["date"] for row in calendar], security_class=security_class)
    market_quality["gaps"].extend(cash_gaps)
    if etf:
        market_quality["market_export_blockers"].extend(cash_gaps)
    return rows, market_quality


def snapshot_payload(manifest: dict, rows: dict) -> dict:
    from prajnatrade.market_provider import MARKET_EVIDENCE_KINDS
    from prajnatrade.market_replay import MARKET_REPLAY_VERSIONS, provider_snapshot_payload

    if manifest["exporter_version"] != EXPORTER:
        raise ValueError(f"Unsupported build exporter {manifest['exporter_version']!r}.")
    range_ = manifest["quality"]["common_range"]
    roles = {"calendar": {"exchange_calendar"}, "raw_bars": {"price_archive"},
             "corporate_actions": ACTION_KINDS | {DIVIDEND_QUERY}, "derived": EVIDENCE_KINDS}
    provider_market = manifest["rules"]["replay"] in MARKET_REPLAY_VERSIONS
    if provider_market:
        roles["raw_bars"] = MARKET_EVIDENCE_KINDS
        roles["derived"] = MARKET_EVIDENCE_KINDS | ACTION_KINDS | {DIVIDEND_QUERY}
    sources = {}
    for kind in KINDS:
        evidence = [item for item in manifest["evidence"] if item["kind"] in roles[kind]]
        latest = evidence or manifest["evidence"]
        sources[kind] = {
            "source": "operator-local-market-replay" if provider_market else "operator-local-replay",
            "version": manifest["rules"]["replay"],
            "coverage_start": range_["start"], "coverage_end": range_["end"],
            "available_at": max((item["available_at"] for item in latest), key=lambda value: evidence_instant(value, "available_at")),
            "collected_at": max((item["collected_at"] for item in latest), key=lambda value: evidence_instant(value, "collected_at")),
            "availability_evidence": ";".join(item["id"] for item in evidence) or (
                "no supplied corporate-action evidence" if provider_market else "no fixture announcements"
            ),
        }
    snapshot = {
        "schema_version": 1, "data_kind": manifest["data_kind"], "raw_price_basis": "unadjusted",
        "stock_pool": manifest["stock_pool"], "sources": sources,
        "symbol_coverage": manifest["quality"]["symbol_coverage"],
        "derivation_rule_version": manifest["rules"]["derivation"],
        **rows,
    }
    return provider_snapshot_payload(manifest, snapshot) if provider_market else snapshot
