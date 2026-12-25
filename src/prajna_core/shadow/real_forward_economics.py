"""Pure economic consumer of owner-checked real phase facts; no authority or ledger writer."""

from datetime import datetime
from decimal import Decimal

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.etf_forward_day_availability import (
    ForwardObservedFact,
    ForwardPhaseAvailability,
    phase_fields,
)
from prajna_core.data.etf_portfolio import run_real_forward_phase_economics
from prajna_core.data.etf_threshold import REAL_FORWARD_PHASE_PURPOSE, REAL_FORWARD_PHASE_SCOPE
from prajna_core.data.etf_valuation import portfolio_panel
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff, session_cutoff


def _window(identity, phase, expected_prefix, resume_state):
    if (identity["data_kind"] != "real" or identity["mode"] != "forward"
            or not isinstance(phase, ForwardPhaseAvailability) or phase.status != "ready" or not phase.ready
            or phase.actual_forward is not False or phase.missing_fields or phase.late_fields
            or phase.calendar_digest != digest(list(phase.calendar))):
        raise ValueError("Expected owner-checked real phase facts, not economic authority")
    for name in ("scope_digest", "activation_digest", "source_version", "calendar_digest"):
        sha256_text(getattr(phase, name), name)
    calendar = list(phase.calendar)
    if calendar != sorted(set(calendar)) or phase.day not in calendar:
        raise ValueError("Expected authoritative phase calendar")
    n = identity["warmup_sessions"]
    index = calendar.index(phase.day)
    if type(n) is not int or n < 0 or index < n:
        raise ValueError("Missing exact fixed prehistory window")
    if expected_prefix:
        if resume_state is None or not index or expected_prefix[-1]["date"] != calendar[index-1] or phase.last_complete_digest is None:
            raise ValueError("Missing adjacent complete sealed continuation")
        sha256_text(phase.last_complete_digest, "prior complete digest")
        return calendar[index-max(n, 1):index-1], [calendar[index-1], phase.day]
    if resume_state is not None or phase.last_complete_digest is not None:
        raise ValueError("Genesis cannot inherit economic state")
    return calendar[index-n:index], [phase.day]


def _rows(facts, *, symbols, days, fields, source_version=None, use_cutoff=None, historical=False):
    records, events, seen = [], [], set()
    required = {(d, s, f) for d in days for s in symbols for f in fields}
    for fact in facts:
        if not isinstance(fact, ForwardObservedFact):
            raise ValueError("Only typed checked facts may enter economics")
        key = (fact.session, fact.symbol, fact.field)
        if key not in required or key in seen or (source_version is not None and fact.source_version != source_version):
            raise ValueError("Unexpected, duplicate or wrong-source economic fact")
        seen.add(key)
        for checksum in (fact.fact_digest, fact.source_version, fact.receipt_digest, fact.query_digest, fact.packet_digest):
            sha256_text(checksum, "economic fact proof")
        effective, received, queried = (datetime.fromisoformat(v) for v in (fact.effective_at, fact.received_at, fact.queryable_observed_by))
        if any(stamp.utcoffset() is None for stamp in (effective, received, queried)) or not effective <= received <= queried:
            raise ValueError("Economic fact chronology differs")
        signal = observed_signal_cutoff(fact.session, observed_signal_clock())
        opening = session_cutoff(fact.session, opening=True)
        if fact.field in ("etf_open", "opening_suspended") and effective != opening:
            raise ValueError("Not an actual opening fact")
        if fact.field in ("etf_close", "closing_suspended") and not signal.replace(hour=15, minute=0) <= effective <= signal:
            raise ValueError("Not a final close fact")
        if fact.field in ("previous_close", "share_event_coverage") and effective > opening:
            raise ValueError("Wrong reference or event coverage time")
        cutoff = use_cutoff if historical else (opening if fact.field in ("etf_open", "opening_suspended") else signal)
        if queried > cutoff:
            raise ValueError("Economic fact was not available by its actual use cutoff")
        if fact.field == "share_event_coverage":
            events.extend(term.to_json() for term in fact.value)
        elif fact.field != "previous_close" and fact.value is not None:
            records.append({"session": fact.session, "symbol": fact.symbol, "field": fact.field, "value": fact.value,
                            "unit": fact.unit, "record_id": fact.fact_digest, "grade": "L1", "effective_at": fact.effective_at,
                            "release": {"upper": fact.queryable_observed_by}})
    if seen != required:
        raise ValueError("Incomplete exact phase/member economic facts")
    return records, events


def _confirmed_carry(row, day, calendar):
    """Use only a positive native carried mark from an explicitly confirmed halt."""
    mark = row["mark"]
    price, source, age = mark["price"], mark["source_date"], mark["age_observed_days"]
    if (row["flag"] != "confirmed_halt" or price is None or source not in calendar or source >= day
            or type(age) is not int or age != calendar.index(day) - calendar.index(source)
            or mark["adjusted_close"] is not None or isinstance(price, bool)):
        return None
    amount = Decimal(str(price))
    return price if amount.is_finite() and amount > 0 else None


def _economic_projection(identity, phase, history, expected_prefix, resume_state, valuation_archive, *, opening=None, opening_facts=()):
    warmup, dates = _window(identity, phase, expected_prefix, resume_state)
    day = phase.day
    symbols = identity["account_roles"]["candidate"]["members"]
    if phase.phase != ("closing" if opening is not None else "opening") or not phase.data_authorization_id:
        raise ValueError("Wrong economic phase")
    fields = phase_fields(phase.phase)
    rows, events = _rows(phase.facts, symbols=symbols, days=[day], fields=fields, source_version=phase.source_version)
    if opening is None:
        if history or phase.warmup or phase.opening_digest is not None or opening_facts:
            raise ValueError("Opening cannot read any historical or closing body")
        if any(datetime.fromisoformat(f.queryable_observed_by) > session_cutoff(day, opening=True) for f in phase.facts):
            raise ValueError("Opening facts late")
    else:
        if (phase.opening_digest != digest(opening) or opening["day"] != day or opening["activation_digest"] != phase.activation_digest
                or opening["prior_complete_digest"] != phase.last_complete_digest):
            raise ValueError("Closing differs from immutable same-account opening")
        old_rows, old_events = _rows(opening_facts, symbols=symbols, days=[day], fields=phase_fields("opening"))
        if sorted(old_events, key=digest) != sorted(events, key=digest):
            raise ValueError("Opening/closing event coverage conflicts")
        # Only independently attested full-day halt from an actual event permits carry.
        full_halts = {event["symbol"] for event in events if event["full_day_halt"]}
        if any(f.field == "etf_close" and f.value is None and f.symbol not in full_halts for f in phase.facts):
            raise ValueError("收盘缺价且未证实全天停牌；保留开盘")
        if any(datetime.fromisoformat(f.queryable_observed_by) > session_cutoff(day, opening=True) for f in opening_facts):
            raise ValueError("Immutable opening contains late evidence")
        rows.extend(old_rows)
        if resume_state is None:
            if tuple(history) != phase.warmup or not phase.historical_authorization_id or phase.historical_source_version is None:
                raise ValueError("Closing historical input differs from its checked exact warmup")
            historical_rows, historical_events = _rows(history, symbols=symbols, days=warmup,
                fields=(*phase_fields("closing"), "etf_open", "opening_suspended"),
                source_version=phase.historical_source_version, use_cutoff=observed_signal_cutoff(day, identity["clock"]), historical=True)
            rows.extend(historical_rows)
            events.extend(historical_events)
        elif history or phase.warmup:
            raise ValueError("Incremental economics uses only sealed prior market valuation, not new historical body")
    if resume_state is not None and (valuation_archive is None or not set([*warmup, dates[0]]) <= set(valuation_archive)):
        raise ValueError("Missing sealed rolling market valuation archive")
    projection = {"scope": REAL_FORWARD_PHASE_SCOPE, "purpose": REAL_FORWARD_PHASE_PURPOSE, "data_kind": "real",
            "actual_forward": False, "formal_validation_eligible": False, "shadow_eligible": False,
            "status": "completed", "clock": identity["clock"], "warmup": warmup, "dev_calendar": dates,
            "selection": {"symbols": list(symbols), "fields": ["etf_open", "etf_close", "opening_suspended", "closing_suspended"]},
            "observations": rows, "share_events": events}
    if opening is not None:
        previous_day = phase.calendar[phase.calendar.index(day)-1] if phase.calendar.index(day) else None
        previous = {f.symbol: f.value for f in history if f.session == previous_day and f.field == "etf_close"}
        if resume_state is not None:
            previous = {s: row["mark"]["price"] if row["mark"]["source_date"] == previous_day
                        else _confirmed_carry(row, previous_day, phase.calendar)
                        for s, row in valuation_archive[previous_day].items()}
        elif any(value is None for value in previous.values()):
            # Historical flags at both endpoints alone do not attest all-day
            # suspension. Use the original valuation algorithm only for an
            # explicit covered full-day event in the independently checked tail.
            attested = {e["symbol"] for e in events if e["effective_date"] == previous_day and e["full_day_halt"]}
            if any(previous.get(symbol) is None for symbol in attested):
                panel = portfolio_panel(projection, symbols=symbols, prehistory=warmup, phase_status=True)
                sealed = panel.market_valuation_archive()[previous_day]
                covered = {(e["symbol"], e["effective_date"]) for e in events if e["full_day_halt"]}
                for symbol in attested:
                    if previous.get(symbol) is None:
                        row = sealed[symbol]
                        carry = _confirmed_carry(row, previous_day, phase.calendar)
                        origin = row["mark"]["source_date"]
                        if carry is not None and origin in warmup and all((symbol, d) in covered
                                for d in warmup[warmup.index(origin)+1:]):
                            previous[symbol] = carry
        if previous_day is not None and (warmup or resume_state is not None):
            if any(f.field == "previous_close" and (previous.get(f.symbol) is None
                   or Decimal(str(previous[f.symbol])) != Decimal(f.value)) for f in phase.facts):
                raise ValueError("Previous raw close differs from the verified historical or sealed forward mark")
    return projection


def real_forward_opening_economics(identity, package, parameters, *, phase, history=(), expected_prefix, resume_state,
                                   valuation_archive, checkpoint):
    """Calculate exactly the current opening from checked Data and sealed prior account state."""
    checkpoint()
    projection = _economic_projection(identity, phase, history, expected_prefix, resume_state, valuation_archive)
    return run_real_forward_phase_economics(projection, package, parameters, options=identity["cost_rules"], checkpoint=checkpoint,
        account_roles=identity["account_roles"], expected_prefix=expected_prefix, resume_state=resume_state, valuation_archive=valuation_archive)


def real_forward_closing_economics(identity, package, parameters, *, phase, opening, opening_facts, history, expected_prefix,
                                   resume_state, valuation_archive, checkpoint):
    """Calculate exactly the close; restore the immutable opening without rematching."""
    checkpoint()
    projection = _economic_projection(identity, phase, history, expected_prefix, resume_state, valuation_archive,
                                      opening=opening, opening_facts=opening_facts)
    return run_real_forward_phase_economics(projection, package, parameters, options=identity["cost_rules"], checkpoint=checkpoint,
        account_roles=identity["account_roles"], expected_prefix=expected_prefix, opening=opening["economic"],
        resume_state=resume_state, valuation_archive=valuation_archive)
