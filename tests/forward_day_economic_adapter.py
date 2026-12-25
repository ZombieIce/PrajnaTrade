"""Explicitly test-only bridge from invented B2 day observations to the old native engine.

Never imported by production. The test caller must obtain typed days through
B2's actual checked reader with an invented provider fixture. This is not a
holder of account/Data authority, market adapter, activation, or account-day
writer. The only output is a labelled synthetic in-memory projection.
"""
from dataclasses import dataclass

from prajna_core.data.etf_portfolio import (
    run_shadow_forward_drill_sessions,
    run_shadow_forward_phase_sessions,
)
from prajna_core.market.pit import observed_signal_clock

_FIELDS = ("etf_open", "opening_suspended", "etf_close", "previous_close", "closing_suspended", "share_event_coverage")
_NATIVE_FIELDS = ("etf_close", "etf_open", "suspended")


class FixtureInputHold(ValueError):
    """The invented input is not suitable for the existing native seam."""


def _facts(facts):
    mapped = {}
    for fact in facts:
        key = (fact.session, fact.symbol, fact.field)
        if key in mapped and mapped[key] != fact:
            raise FixtureInputHold("conflicting_day_facts")
        mapped[key] = fact
    return mapped


def _check_exact(mapped, dates, symbols):
    wanted = {(day, symbol, field) for day in dates for symbol in symbols for field in _FIELDS}
    if set(mapped) != wanted:
        raise FixtureInputHold("incomplete_or_excess_day_facts")


def _check_day(day):
    # This type is still not an authority object. Merely constructing one is
    # never a real execution grant. A test-only caller uses the actual B2
    # reader and invented source fixture, not arbitrary input payloads.
    from prajna_core.data.etf_forward_day_availability import ForwardDayAvailability

    if type(day) is not ForwardDayAvailability:
        raise FixtureInputHold("expected_checked_typed_fixture_day")
    if (day.actual_forward is not False or day.status != "ready"
            or day.opening_ready is not True or day.decision_ready is not True):
        raise FixtureInputHold(day.reason or "day_inputs_not_ready")


def _observation(fact, field):
    # Preserve the actual-shaped evidence even for the invented data: no
    # change of query time to effective time or historical backdating.
    return {"session": fact.session, "symbol": fact.symbol, "field": field,
            "grade": "L1", "record_id": fact.fact_digest, "effective_at": fact.effective_at,
            "release": {"upper": fact.queryable_observed_by}, "value": fact.value, "unit": fact.unit}


def _native_rows(mapped, dates, symbols, *, phase_status=False):
    observations, events = [], []
    for day in dates:
        for symbol in symbols:
            opening, close, opening_status, closing_status, event = (
                mapped[day, symbol, field] for field in (
                    "etf_open", "etf_close", "opening_suspended", "closing_suspended", "share_event_coverage",
                )
            )
            if not phase_status and opening_status.value != closing_status.value:
                # The old native panel has exactly one suspension cell.
                # Never silently collapse distinct opening/closing evidence.
                raise FixtureInputHold("native_opening_closing_status_differ")
            for quote, halt in ((opening, opening_status), (close, closing_status)):
                if type(halt.value) is not bool:
                    raise FixtureInputHold("unknown_suspension_state")
                if halt.value != (quote.value is None):
                    raise FixtureInputHold("halt_with_inconsistent_prices" if halt.value else "active_with_missing_price")
                if quote.value is not None:
                    observations.append(_observation(quote, quote.field))
            if phase_status:
                observations.extend(_observation(fact, fact.field) for fact in (opening_status, closing_status))
            else:
                observations.append(_observation(opening_status, "suspended"))
            for term in event.value:
                if term.effective_date != day:
                    raise FixtureInputHold("event_outside_current_session")
                events.append(term.to_json())
    return observations, events


def _checked_projection(first, second=None, *, symbols, warmup_count, phase_status=False):
    symbols = sorted(symbols)
    if not phase_status:
        _check_day(first)
    calendar = list(first.calendar)
    index = calendar.index(first.day)
    if index < warmup_count:
        raise FixtureInputHold("insufficient_exact_warmup")
    history_dates = calendar[index - warmup_count:index]
    warmup = _facts(first.warmup)
    _check_exact(warmup, history_dates, symbols)
    first_facts = _facts((*first.opening, *first.closing))
    _check_exact(first_facts, [first.day], symbols)
    all_facts = {**warmup, **first_facts}
    scoring = [first.day]
    if second is not None:
        if not phase_status:
            _check_day(second)
        if (list(second.calendar) != calendar or second.scope_digest != first.scope_digest
                or calendar[index + 1:index + 2] != [second.day]):
            raise FixtureInputHold("different_account_scope_or_nonconsecutive_day")
        # The second day's separately checked warmup can overlap the
        # first's independent prehistory or D. Never replace a prior
        # admitted observation with it or implicitly accept a correction.
        next_history = calendar[index + 1 - warmup_count:index + 1]
        later_history = _facts(second.warmup)
        _check_exact(later_history, next_history, symbols)
        for key, fact in later_history.items():
            if key in all_facts and (fact.value, fact.unit) != (all_facts[key].value, all_facts[key].unit):
                raise FixtureInputHold("overlapping_warmup_value_changed")
        next_facts = _facts((*second.opening, *second.closing))
        _check_exact(next_facts, [second.day], symbols)
        if {f.source_version for f in next_facts.values()} != {f.source_version for f in first_facts.values()}:
            raise FixtureInputHold("forward_source_version_changed")
        all_facts.update(next_facts)
        scoring.append(second.day)
    rows, events = _native_rows(all_facts, [*history_dates, *scoring], symbols, phase_status=phase_status)
    return {
        "scope": ("native_etf_shadow_forward_phase_projection_v1" if phase_status
                  else "native_etf_shadow_forward_drill_projection_v1"),
        "purpose": ("synthetic_forward_phase_economic_rehearsal" if phase_status
                    else "synthetic_forward_drill_economic_rehearsal"), "data_kind": "synthetic", "actual_forward": False,
        "status": "completed", "clock": observed_signal_clock(), "formal_validation_eligible": False,
        "shadow_eligible": False, "selection": {"fields": (["etf_close", "etf_open", "opening_suspended", "closing_suspended"]
                                  if phase_status else list(_NATIVE_FIELDS)), "symbols": symbols},
        "warmup": history_dates, "dev_calendar": scoring, "observations": rows, "share_events": events, "gaps": [],
        "cycle_id": "invented-b2-day-economic-rehearsal", "version_id": "fixture-two-day",
        "frozen_id": "fixture-not-a-real-freeze",
    }


def fixture_economic_prefix(first, second=None, *, package, parameters, identity, checkpoint):
    """Pure offline invented one/two-day economics, never actual account state."""
    try:
        projection = _checked_projection(
            first, second, symbols=identity["account_roles"]["candidate"]["members"],
            warmup_count=identity["warmup_sessions"],
        )
    except FixtureInputHold as error:
        return {"status": "hold", "reason": str(error), "days": None, "performance": None, "actual_forward": False}
    days = run_shadow_forward_drill_sessions(
        projection, package, parameters, options=identity["cost_rules"], checkpoint=checkpoint,
        account_roles=identity["account_roles"],
    )
    return {"status": "synthetic_fixture_economic_rehearsal", "days": days, "actual_forward": False}


@dataclass(frozen=True)
class _PairedPhase:
    day: str
    calendar: tuple
    scope_digest: str
    opening: tuple
    closing: tuple
    warmup: tuple
    activation_digest: str
    last_complete_digest: str | None
    historical_authorization_id: str


def _pair_phases(opening, closing):
    from prajna_core.data.etf_forward_day_availability import ForwardPhaseAvailability

    for value, phase in ((opening, "opening"), (closing, "closing")):
        if type(value) is not ForwardPhaseAvailability or value.phase != phase:
            raise FixtureInputHold("expected_checked_phase_fixture")
        if value.actual_forward is not False or value.status != "ready" or value.ready is not True:
            raise FixtureInputHold(value.reason or "phase_inputs_not_ready")
    for field in ("day", "scope_digest", "calendar_digest", "calendar", "source_version", "data_authorization_id", "activation_digest"):
        if not getattr(opening, field) or getattr(opening, field) != getattr(closing, field):
            raise FixtureInputHold("phase_binding_mismatch")
    if (opening.last_complete_digest != closing.last_complete_digest or opening.opening_digest is not None
            or not closing.opening_digest):
        raise FixtureInputHold("phase_head_binding_mismatch")
    if opening.warmup or opening.historical_authorization_id or not closing.historical_authorization_id:
        raise FixtureInputHold("phase_warmup_scope_mismatch")
    if {f.field for f in opening.facts} != {"etf_open", "opening_suspended", "share_event_coverage"} or (
            {f.field for f in closing.facts} != {"etf_close", "closing_suspended", "previous_close", "share_event_coverage"}):
        raise FixtureInputHold("phase_field_scope_mismatch")
    # The two independently received attestations can have different receipts.
    # We keep the opening event only if the later attestation agrees in value.
    initial_events = {(f.session, f.symbol): (f.value, f.unit) for f in opening.facts if f.field == "share_event_coverage"}
    final_events = {(f.session, f.symbol): (f.value, f.unit) for f in closing.facts if f.field == "share_event_coverage"}
    if initial_events != final_events:
        raise FixtureInputHold("phase_event_coverage_conflict")
    return _PairedPhase(opening.day, opening.calendar, opening.scope_digest, opening.facts,
                        tuple(f for f in closing.facts if f.field != "share_event_coverage"), closing.warmup,
                        opening.activation_digest, opening.last_complete_digest, closing.historical_authorization_id)


def fixture_phase_economic_prefix(first, second=None, *, package, parameters, identity, checkpoint):
    """Two independently read phase packets, never an actual activation or ledger write."""
    try:
        initial = _pair_phases(*first)
        following = _pair_phases(*second) if second is not None else None
        if initial.last_complete_digest is not None or (following is not None and (
                not following.last_complete_digest or following.activation_digest != initial.activation_digest
                or following.historical_authorization_id != initial.historical_authorization_id)):
            raise FixtureInputHold("phase_activation_or_fixed_history_mismatch")
        projection = _checked_projection(
            initial, following,
            symbols=identity["account_roles"]["candidate"]["members"], warmup_count=identity["warmup_sessions"],
            phase_status=True,
        )
    except FixtureInputHold as error:
        return {"status": "hold", "reason": str(error), "days": None, "performance": None, "actual_forward": False}
    days = run_shadow_forward_phase_sessions(projection, package, parameters, options=identity["cost_rules"],
                                             checkpoint=checkpoint, account_roles=identity["account_roles"])
    return {"status": "synthetic_fixture_economic_rehearsal", "days": days, "actual_forward": False}
