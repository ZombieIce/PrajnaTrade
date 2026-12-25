"""Pure invented phase panel diagnostics; never account/market authority."""

import pytest

from prajna_core.data.etf_valuation import portfolio_panel
from prajna_core.market.pit import observed_signal_clock

_DAYS = ("2024-01-02", "2024-01-03")
_SYMBOL = "511260"


def _projection(*, phase=True, opening=True, opening_late=False, close="1", close_late=False, event=False):
    rows = []

    def cell(day, field, value, time, *, late=False):
        at = f"{day}T{time}:00+08:00"
        release = f"{day}T{'09:31' if time == '09:30' else '15:32'}:00+08:00" if late else at
        rows.append({"session": day, "symbol": _SYMBOL, "field": field, "value": value,
                     "unit": "flag" if 'suspended' in field else "CNY/unit", "grade": "L1",
                     "record_id": f"{day}/{field}", "effective_at": at, "release": {"upper": release}})

    for i, day in enumerate(_DAYS):
        if not i:
            cell(day, "etf_open", "1", "09:30")
        if close is not None or not i:
            cell(day, "etf_close", close if i else "1", "15:00", late=bool(i and close_late))
        if phase:
            if opening is not None or not i:
                cell(day, "opening_suspended", opening if i else False, "09:30", late=bool(i and opening_late))
            cell(day, "closing_suspended", False, "15:00")
        else:
            cell(day, "suspended", bool(i and opening), "09:30")
    return {"scope": "native_etf_shadow_forward_phase_projection_v1", "purpose": "synthetic_forward_phase_economic_rehearsal",
            "data_kind": "synthetic", "actual_forward": False, "clock": observed_signal_clock(),
            "dev_calendar": _DAYS, "observations": rows,
            "share_events": ([{"symbol": _SYMBOL, "record_date": _DAYS[0], "effective_date": _DAYS[1],
                               "known_on": "2023-12-29", "ratio": "2", "rounding": "floor", "full_day_halt": True,
                               "source": "https://www.sse.com.cn/disclosure/invented-phase-diagnostic"}] if event else [])}


@pytest.mark.parametrize("options, expected, reason, mark", [
    ({}, None, "suspended", 1),
    ({"opening": None}, "missing_open", "opening_status_unproven", 1),
    ({"opening": "unknown"}, "missing_open", "opening_status_unproven", 1),
    ({"opening_late": True}, "missing_open", "opening_status_unproven", 1),
    ({"opening": False}, "missing_open", "opening_price_unproven", 1),
    ({"close": None}, "missing_quote", "suspended", None),
    ({"close_late": True}, "missing_quote", "suspended", None),
    ({"close": "2"}, "anomalous_price_jump", "suspended", 2),
    ({"event": True}, "missing_event_evidence", "announced_full_day_halt", None),
    ({"phase": False}, "missing_open", "suspended", 1),
])
def test_resumed_close_only_clears_the_proven_opening_halt_diagnostic(options, expected, reason, mark):
    panel = portfolio_panel(_projection(**options), symbols=(_SYMBOL,), prehistory=[], phase_status=options.get("phase", True))
    key = _DAYS[1], _SYMBOL
    assert panel.evidence[key]["reason"] == reason
    assert panel.flags.get(_DAYS[1], {}).get(_SYMBOL) == expected
    assert panel.marks[key]["price"] == mark
    assert _SYMBOL not in panel.openings(_DAYS[1])[0]
    if expected is None:
        assert panel.bars[key]["signal_eligible"]
    if expected == "anomalous_price_jump":
        assert key in panel.jumps


def test_recovered_split_carry_uses_exact_opening_reference_without_reapplying_action():
    projection = _projection(close=None, event=True)
    projection["share_events"][0]["ratio"] = "1.5"
    for row in projection["observations"]:
        if row["session"] == _DAYS[1] and row["field"] == "closing_suspended":
            row["value"] = True
    normal = portfolio_panel(projection, symbols=(_SYMBOL,), prehistory=[], phase_status=True).for_ledger(capture_opening_references=True)
    assert normal.before_open(1, {_SYMBOL: 3}) == {_SYMBOL: 4}
    opening_only = {**projection, "observations": [row for row in projection["observations"]
                    if row["session"] != _DAYS[1] or row["field"] != "closing_suspended"]}
    partial = portfolio_panel(opening_only, symbols=(_SYMBOL,), prehistory=[], phase_status=True).for_ledger(capture_opening_references=True)
    assert partial.before_open(1, {_SYMBOL: 3}) == {_SYMBOL: 4}
    state = partial.opening_recovery_state(_DAYS[1])
    assert state == {"references": {_SYMBOL: "3/4"}, "unresolved": []}
    assert partial.carried == normal.carried  # Announced full-day halt is already known at open.
    recovered = portfolio_panel(projection, symbols=(_SYMBOL,), prehistory=[], phase_status=True).for_ledger(capture_opening_references=True)
    recovered.restore_opening_state(_DAYS[1], state, partial.changes)
    assert recovered.carried == normal.carried
    assert recovered.changes == normal.changes
    assert recovered.unit_value(_DAYS[1], _SYMBOL, 1) == normal.unit_value(_DAYS[1], _SYMBOL, 1)


def test_rolling_split_halt_uses_only_sealed_market_marks_and_account_carry():
    from copy import deepcopy

    from prajna_core.market.pit import session_cutoff

    first = _projection(close=None, event=True)
    first["share_events"][0]["ratio"] = "1.5"
    first["observations"][-1]["value"] = True
    # Prior sample has three old units, then the split rounds to four.
    base = portfolio_panel(first, symbols=(_SYMBOL,), prehistory=[], phase_status=True)
    before = base.for_ledger(capture_opening_references=True)
    assert before.before_open(1, {_SYMBOL: 3}) == {_SYMBOL: 4}
    market, state = base.market_valuation_archive(), before.continuation_state(_DAYS[1])
    day = "2024-01-04"
    full = deepcopy(first)
    full["dev_calendar"] = [*_DAYS, day]
    for field, value, clock, unit in (("etf_open", "0.7", "09:30", "CNY/unit"),
                                      ("opening_suspended", False, "09:30", "flag"),
                                      ("etf_close", "0.7", "15:00", "CNY/unit"),
                                      ("closing_suspended", False, "15:00", "flag")):
        stamp = f"{day}T{clock}:00+08:00"
        full["observations"].append({"session": day, "symbol": _SYMBOL, "field": field, "value": value,
                                     "unit": unit, "grade": "L1", "record_id": field,
                                     "effective_at": stamp, "release": {"upper": stamp}})
    normal = portfolio_panel(full, symbols=(_SYMBOL,), prehistory=[], phase_status=True).for_ledger()
    assert normal.before_open(1, {_SYMBOL: 3}) == {_SYMBOL: 4}
    assert normal.before_open(2, {_SYMBOL: 4}) == {}
    rolling = {**full, "dev_calendar": [_DAYS[1], day],
               "observations": [r for r in full["observations"] if r["session"] != _DAYS[0]]}
    recovered = portfolio_panel(rolling, symbols=(_SYMBOL,), prehistory=[], phase_status=True,
                                sealed_valuation={_DAYS[1]: market[_DAYS[1]]}).for_ledger(capture_opening_references=True)
    recovered.restore_continuation(_DAYS[1], state)
    assert recovered.before_open(1, {_SYMBOL: 4}) == {}
    assert recovered.mark(_SYMBOL, 1, session_cutoff(day, opening=True)) == normal.mark(_SYMBOL, 2, session_cutoff(day, opening=True))
    assert recovered.mark(_SYMBOL, 1, session_cutoff(day)) == normal.mark(_SYMBOL, 2, session_cutoff(day))
    assert recovered.factors[day, _SYMBOL] == normal.factors[day, _SYMBOL]
    assert recovered.changes == normal.changes
    with pytest.raises(ValueError, match="sealed rolling valuation"):
        portfolio_panel(rolling, symbols=(_SYMBOL,), prehistory=[], phase_status=True, sealed_valuation={})
