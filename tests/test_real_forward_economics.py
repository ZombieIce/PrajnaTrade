"""Invented facts only; exercising the real-shaped pure computation proves no authorization."""

from contextlib import contextmanager
from dataclasses import replace

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_portfolio
from prajna_core.data.etf_forward_day_availability import (
    ForwardObservedFact,
    ForwardPhaseAvailability,
    ShareEvent,
    phase_fields,
)
from prajna_core.data.etf_threshold import daily_panel
from prajna_core.data.etf_valuation import portfolio_panel
from prajna_core.market.pit import observed_signal_clock
from prajna_core.registry.portfolio import create_portfolio_package
from prajna_core.registry.portfolio_example import decide
from prajna_core.shadow import real_forward_economics
from prajna_core.shadow.real_forward_economics import (
    real_forward_closing_economics,
    real_forward_opening_economics,
)

SYMBOLS = ["511260", "513300", "518880"]
DAYS = ["2025-03-19", "2025-03-20", "2025-03-21", "2025-03-24", "2025-03-25"]
CLOCK = observed_signal_clock()
H = "a" * 64


def _facts(day, fields, *, queried=None, source=H):
    result = []
    for symbol in SYMBOLS:
        for field in fields:
            unit = "flag" if field.endswith("suspended") else "share_events" if field == "share_event_coverage" else "CNY/unit"
            value = False if unit == "flag" else () if unit == "share_events" else "10"
            effective = f"{day}T{'15:00' if field in ('etf_close', 'closing_suspended') else '09:30'}:00+08:00"
            result.append(ForwardObservedFact(day, symbol, field, value, unit, source, H, digest([day, symbol, field]), H, H,
                                              effective, queried or effective, queried or effective))
    return tuple(result)


def _phase(day, kind, *, head=None, opening=None, history=()):
    return ForwardPhaseAvailability(day, kind, "ready", "fixture", "虚构", scope_digest=H, calendar_digest=digest(DAYS),
        calendar=tuple(DAYS), facts=_facts(day, phase_fields(kind)), warmup=history, data_authorization_id="invented",
        historical_authorization_id="invented-history" if kind == "closing" else None, source_version=H,
        historical_source_version=H if kind == "closing" else None, activation_digest=H, last_complete_digest=head,
        opening_digest=digest(opening) if opening else None, ready=True)


def _identity(package):
    return {"data_kind": "real", "mode": "forward", "clock": CLOCK, "warmup_sessions": 2,
            "cost_rules": {"initial_cash": 40000, "transaction_cost_bps": 1, "slippage_bps": 2},
            "account_roles": {"candidate": {"variant": package.manifest.strategy_id, "members": SYMBOLS,
                                            "strategy_identity": package.identity().to_json()},
                              "benchmark": {"variant": "monthly_equal_weight", "members": SYMBOLS},
                              "buy_hold": {"variant": "buy_and_hold", "members": SYMBOLS}}}


def _open(identity, package, phase, *, prefix=(), resume=None, archive=None):
    return real_forward_opening_economics(identity, package, None, phase=phase, expected_prefix=prefix,
            resume_state=resume, valuation_archive=archive, checkpoint=lambda: None)


def _close(identity, package, phase, opening, opening_facts, *, history=(), prefix=(), resume=None, archive=None):
    return real_forward_closing_economics(identity, package, None, phase=phase, opening=opening, opening_facts=opening_facts,
            history=history, expected_prefix=prefix, resume_state=resume, valuation_archive=archive, checkpoint=lambda: None)


def _record(phase, result):
    return {"scope": "named_real_forward_opening_v1", "data_kind": "real", "day": phase.day, "activation_digest": H,
            "prior_complete_digest": phase.last_complete_digest, "economic": result}


def test_opening_rejects_missing_or_late_and_scope_before_engine(tmp_path):
    package = create_portfolio_package(tmp_path, "real_shape_fixture", SYMBOLS, template="fixed")
    identity = _identity(package)
    phase = _phase(DAYS[2], "opening")
    for bad in (replace(phase, facts=phase.facts[:-1]), replace(phase, ready=False),
                replace(phase, facts=(replace(phase.facts[0], queryable_observed_by=f"{DAYS[2]}T09:31:00+08:00"), *phase.facts[1:])),
                replace(phase, facts=(replace(phase.facts[0], source_version="b"*64), *phase.facts[1:]))):
        with pytest.raises(ValueError):
            _open(identity, package, bad)
    with pytest.raises(ValueError, match="real phase"):
        _open({**identity, "data_kind": "synthetic"}, package, phase)
    with pytest.raises(ValueError, match="synthetic price-only"):
        daily_panel({"data_kind": "real", "scope": "forged", "actual_forward": False}, phase_status=True)
    legacy = {"scope": "native_etf_discovery_projection_v1", "data_kind": "real", "dev_calendar": [DAYS[2]],
              "observations": [], "clock": CLOCK}
    assert portfolio_panel(legacy, symbols=SYMBOLS, prehistory=()).modeled is True
    with pytest.raises(ValueError, match="synthetic price-only"):
        portfolio_panel(legacy, symbols=SYMBOLS, prehistory=(), phase_status=True)


@pytest.fixture
def invented_runner(monkeypatch):
    # Fixture decision executes the shipped pure strategy function; this test
    # checks the original economic matcher, not OS plugin isolation.
    class FixtureRunner:
        def check_available(self):
            pass

        @contextmanager
        def replay(self, package, params, **_kwargs):
            def invented_decision(context, state, *, history=None):
                return decide(context, state, params)
            yield invented_decision

    monkeypatch.setattr(etf_portfolio, "RestrictedRunner", FixtureRunner)


def test_invented_adjacent_native_phase_real_shape(tmp_path, invented_runner):
    package = create_portfolio_package(tmp_path, "real_shape_fixture", SYMBOLS, template="fixed")
    identity = _identity(package)
    first = _phase(DAYS[2], "opening")
    op1 = _open(identity, package, first)
    assert all(book["cash"] == 40000 and not book["fills"] for book in op1["accounts"].values())
    # Same invented opening through the pre-existing synthetic-only engine;
    # compare complete three-book output including cash, fills and retry state.
    synthetic = {"scope": "native_etf_shadow_forward_phase_projection_v1", "purpose": "synthetic_forward_phase_economic_rehearsal",
                 "data_kind": "synthetic", "actual_forward": False, "status": "completed", "formal_validation_eligible": False,
                 "shadow_eligible": False, "clock": CLOCK, "warmup": DAYS[:2], "dev_calendar": [DAYS[2]],
                 "selection": {"symbols": SYMBOLS, "fields": ["etf_open", "etf_close", "opening_suspended", "closing_suspended"]},
                 "observations": [{"session": f.session, "symbol": f.symbol, "field": f.field, "value": f.value,
                                   "unit": f.unit, "record_id": f.fact_digest, "grade": "L1", "effective_at": f.effective_at,
                                   "release": {"upper": f.queryable_observed_by}} for f in first.facts if f.field != "share_event_coverage"]}
    same = etf_portfolio.run_shadow_forward_opening(synthetic, package, None, options=identity["cost_rules"],
                  checkpoint=lambda: None, account_roles=identity["account_roles"], expected_prefix=[])
    assert same == op1
    with pytest.raises(ValueError, match="separate|distinct"):
        etf_portfolio.run_real_forward_phase_economics(synthetic, package, None, options=identity["cost_rules"],
                  checkpoint=lambda: None, account_roles=identity["account_roles"], expected_prefix=[])
    stored = _record(first, op1)
    history = tuple(f for day in DAYS[:2] for f in _facts(day, (*phase_fields("closing"), "etf_open", "opening_suspended"),
                                                          queried=f"{DAYS[2]}T15:20:00+08:00"))
    close1 = _phase(DAYS[2], "closing", opening=stored, history=history)
    late = (replace(history[0], queryable_observed_by=f"{DAYS[2]}T15:32:00+08:00"), *history[1:])
    with pytest.raises(ValueError, match="cutoff"):
        _close(identity, package, replace(close1, warmup=late), stored, first.facts, history=late)
    with pytest.raises(ValueError, match="warmup"):
        _close(identity, package, replace(close1, historical_authorization_id=None), stored, first.facts, history=history)
    with pytest.raises(ValueError, match="Incomplete"):
        _close(identity, package, replace(close1, warmup=history[:-1]), stored, first.facts, history=history[:-1])
    completed = _close(identity, package, close1, stored, first.facts, history=history)
    resume = completed.pop("resume_state")
    archive = completed.pop("valuation_archive")
    assert all(a["equity"]["nav"] == 40000 and a["signal"] for a in completed["accounts"].values())
    second = _phase(DAYS[3], "opening", head=H)
    op2 = _open(identity, package, second, prefix=[completed], resume=resume, archive=archive)
    assert all(book["fills"] and sum(f["fee"] for f in book["fills"]) > 0 for book in op2["accounts"].values())
    stored2 = _record(second, op2)
    close2 = _phase(DAYS[3], "closing", head=H, opening=stored2)
    no_price = tuple(replace(f, value=None) if f.field == "etf_close" and f.symbol == SYMBOLS[0] else
                     replace(f, value=True) if f.field == "closing_suspended" and f.symbol == SYMBOLS[0] else f for f in close2.facts)
    with pytest.raises(ValueError, match="缺价"):
        _close(identity, package, replace(close2, facts=no_price), stored2, second.facts, prefix=[completed], resume=resume, archive=archive)
    with pytest.raises(ValueError, match="immutable"):
        _close(identity, package, replace(close2, opening_digest="b"*64), stored2, second.facts, prefix=[completed], resume=resume, archive=archive)
    completed2 = _close(identity, package, close2, stored2, second.facts, prefix=[completed], resume=resume, archive=archive)
    assert all(completed2["accounts"][role]["fills"] == op2["accounts"][role]["fills"] for role in op2["accounts"])
    # New-real incremental output contains only D+1's verified market archive.
    delta = completed2.pop("valuation_archive")
    resume2 = completed2.pop("resume_state")
    assert set(delta) == {DAYS[3]} and set(delta[DAYS[3]]) == set(SYMBOLS)
    assert all(row["mark"]["source_date"] == DAYS[3] and row["factor"] == "1" for row in delta[DAYS[3]].values())
    assert set(archive) == set(DAYS[:3])  # original archived window not mutated
    synthetic2 = {**synthetic, "warmup": [DAYS[1]], "dev_calendar": DAYS[2:4],
                  "observations": [{"session": f.session, "symbol": f.symbol, "field": f.field, "value": f.value,
                                    "unit": f.unit, "record_id": f.fact_digest, "grade": "L1", "effective_at": f.effective_at,
                                    "release": {"upper": f.queryable_observed_by}} for f in (*second.facts, *close2.facts)
                                    if f.field not in ("share_event_coverage", "previous_close")]}
    old = etf_portfolio.run_shadow_forward_closing(synthetic2, package, None, options=identity["cost_rules"],
                checkpoint=lambda: None, account_roles=identity["account_roles"], expected_prefix=[completed],
                opening=op2, resume_state=resume, valuation_archive=archive)
    assert old["valuation_archive"] is None
    assert old["accounts"] == completed2["accounts"] and old["resume_state"] == resume2
    third = _phase(DAYS[4], "opening", head="b"*64)
    with pytest.raises(ValueError, match="Missing sealed"):
        _open(identity, package, third, prefix=[completed, completed2], resume=resume2, archive=archive)
    combined = archive | delta
    op3 = _open(identity, package, third, prefix=[completed, completed2], resume=resume2, archive=combined)
    assert op3["date"] == DAYS[4]
    third_close = _phase(DAYS[4], "closing", head="b"*64, opening=_record(third, op3))
    end = _close(identity, package, third_close, _record(third, op3), third.facts,
                 prefix=[completed, completed2], resume=resume2, archive=combined)
    assert set(end["valuation_archive"]) == {DAYS[4]}
    assert end["date"] == DAYS[4] and all(end["accounts"][r]["fills"] == op3["accounts"][r]["fills"] for r in op3["accounts"])
    assert set(combined) == set(DAYS[:4])



def _halt(facts, day, *, ratio="2"):
    symbol = SYMBOLS[0]
    record = DAYS[DAYS.index(day)-1]
    known = "2025-03-18"
    event = ShareEvent(symbol, record, day, known, ratio, "floor", True, "https://www.sse.com.cn/disclosure/invented")
    return tuple(replace(f, value=(event,) if f.field == "share_event_coverage" else
                         None if f.field in ("etf_open", "etf_close") else True if f.field.endswith("suspended") else f.value)
                 if f.symbol == symbol and f.session == day else f for f in facts)


def _reference(phase, price):
    return replace(phase, facts=tuple(replace(f, value=price) if f.field == "previous_close" and f.symbol == SYMBOLS[0] else f
                                     for f in phase.facts))


def test_sealed_split_halt_reference_after_reopening(tmp_path, invented_runner, monkeypatch):
    package = create_portfolio_package(tmp_path, "halt_fixture", SYMBOLS, template="fixed")
    identity = _identity(package)
    first = _phase(DAYS[2], "opening")
    first = replace(first, facts=_halt(first.facts, first.day))
    op1 = _open(identity, package, first)
    stored = _record(first, op1)
    history = tuple(f for day in DAYS[:2] for f in _facts(day, (*phase_fields("closing"), "etf_open", "opening_suspended"),
                                                          queried=f"{first.day}T15:20:00+08:00"))
    closing = _phase(first.day, "closing", opening=stored, history=history)
    closing = replace(closing, facts=_halt(closing.facts, first.day))
    complete = _close(identity, package, closing, stored, first.facts, history=history)
    resume = complete.pop("resume_state")
    archive = complete.pop("valuation_archive")
    mark = archive[first.day][SYMBOLS[0]]
    assert mark == {"mark": {"source_date": DAYS[1], "age_observed_days": 1, "price": 5.0, "adjusted_close": None},
                    "factor": "2", "flag": "confirmed_halt"}
    second = _phase(DAYS[3], "opening", head=H)
    op2 = _open(identity, package, second, prefix=[complete], resume=resume, archive=archive)
    stored2 = _record(second, op2)
    close2 = _reference(_phase(second.day, "closing", head=H, opening=stored2), "5")
    result = _close(identity, package, close2, stored2, second.facts, prefix=[complete], resume=resume, archive=archive)
    assert result["date"] == second.day
    with pytest.raises(ValueError, match="Previous raw close"):
        _close(identity, package, _reference(close2, "10"), stored2, second.facts, prefix=[complete], resume=resume, archive=archive)
    # Isolate the previous-close check using a deliberately varied detached
    # archive, not a statement that a provider supplied ordinary halt proof.
    ordinary_mark = {**mark, "factor": "1", "mark": {**mark["mark"], "price": 10.0}}
    ordinary_archive = {**archive, first.day: {**archive[first.day], SYMBOLS[0]: ordinary_mark}}
    with monkeypatch.context() as fixture_only:
        # Ordinary full-halt proof is not provided by today's real Data
        # contract. Check only the detached reference seam, not a fabricated
        # account continuation or claimed economic result.
        fixture_only.setattr(real_forward_economics, "run_real_forward_phase_economics", lambda *_a, **_kw: "fixture-accepted")
        assert _close(identity, package, _reference(close2, "10"), stored2, second.facts,
                      prefix=[complete], resume=resume, archive=ordinary_archive) == "fixture-accepted"
        with pytest.raises(ValueError, match="Previous raw close"):
            _close(identity, package, close2, stored2, second.facts, prefix=[complete], resume=resume, archive=ordinary_archive)
    for corrupt in ({**mark, "flag": None}, {**mark, "mark": {**mark["mark"], "age_observed_days": 0}},
                    {**mark, "mark": {**mark["mark"], "price": None}}):
        bad = {**archive, first.day: {**archive[first.day], SYMBOLS[0]: corrupt}}
        with pytest.raises(ValueError, match="Previous raw close"):
            _close(identity, package, close2, stored2, second.facts, prefix=[complete], resume=resume, archive=bad)
    with pytest.raises(ValueError, match="Missing sealed"):
        _close(identity, package, close2, stored2, second.facts, prefix=[complete], resume=resume,
               archive={d: rows for d, rows in archive.items() if d != first.day})


def test_historical_tail_split_halt_reference_is_not_dual_status_guess(tmp_path, invented_runner):
    package = create_portfolio_package(tmp_path, "warmup_halt_fixture", SYMBOLS, template="fixed")
    identity = _identity(package)
    first = _phase(DAYS[2], "opening")
    stored = _record(first, _open(identity, package, first))
    history = tuple(f for day in DAYS[:2] for f in _facts(day, (*phase_fields("closing"), "etf_open", "opening_suspended"),
                                                          queried=f"{first.day}T15:20:00+08:00"))
    history = _halt(history, DAYS[1])
    close = _reference(_phase(first.day, "closing", opening=stored, history=history), "5")
    result = _close(identity, package, close, stored, first.facts, history=history)
    assert result["valuation_archive"][DAYS[1]][SYMBOLS[0]]["mark"]["price"] == 5
    with pytest.raises(ValueError, match="Previous raw close"):
        _close(identity, package, _reference(close, "10"), stored, first.facts, history=history)
    no_event = tuple(replace(f, value=()) if f.session == DAYS[1] and f.symbol == SYMBOLS[0]
                     and f.field == "share_event_coverage" else f for f in history)
    with pytest.raises(ValueError, match="Previous raw close"):
        _close(identity, package, replace(close, warmup=no_event), stored, first.facts, history=no_event)


    # An earlier dual-status-only session cannot form part of an explicitly
    # covered historical carry chain just because the last session has notice.
    later = _phase(DAYS[3], "opening")
    longer = {**identity, "warmup_sessions": 3}
    later_store = _record(later, _open(longer, package, later))
    longer_history = tuple(f for day in DAYS[:3] for f in _facts(day, (*phase_fields("closing"), "etf_open", "opening_suspended"),
                                                               queried=f"{later.day}T15:20:00+08:00"))
    longer_history = _halt(_halt(longer_history, DAYS[1]), DAYS[2])
    longer_history = tuple(replace(f, value=()) if f.session == DAYS[1] and f.symbol == SYMBOLS[0]
                           and f.field == "share_event_coverage" else f for f in longer_history)
    later_close = _reference(_phase(later.day, "closing", opening=later_store, history=longer_history), "5")
    with pytest.raises(ValueError, match="Previous raw close"):
        _close(longer, package, later_close, later_store, later.facts, history=longer_history)
