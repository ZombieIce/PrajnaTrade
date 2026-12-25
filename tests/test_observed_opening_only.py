"""Pure original-matcher opening seam; invented bars, no economic authority."""
from dataclasses import replace

import pytest
from test_v2_observed_daily import DAYS, replay_options, synthetic_panel

from prajna_core.adapters.observed_replay import ObservedReplay


def test_terminal_opening_matches_whole_day_without_close_or_second_step():
    dates = DAYS[:2]
    panel = synthetic_panel(dates, {})
    options = {**replay_options(), "open_ended": True, "transaction_cost_bps": 1, "slippage_bps": 2}
    baseline = ObservedReplay(panel, **options)
    first, normal = baseline.step(), baseline.step()
    # Make final-day close structurally absent for this one opening, not an
    # invented zero/late value, and prove a later decision cannot be invoked.
    no_close = replace(panel, bars={key: ({k: v for k, v in row.items() if k != "close"} if key[0] == dates[1] else row)
                                    for key, row in panel.bars.items()})
    partial = ObservedReplay(no_close, **options)
    assert partial.step() == first
    partial.decision = lambda *_a, **_kw: pytest.fail("Opening-only seam requested a close decision")
    opened = partial.opening_snapshot()
    assert opened["date"] == dates[1] and opened["pending_order"] == first["signal"]
    assert opened["attempt"] == normal["attempt"] and opened["fills"] == normal["fills"]
    assert opened["cash"] == normal["equity"]["cash"] and opened["shares"] == normal["equity"]["shares"]
    assert "nav" not in opened and "equity" not in opened and "signal" not in opened
    assert partial.index == 1 and len(partial.series) == 1
    with pytest.raises(ValueError, match="interrupted"):
        partial.step()
    with pytest.raises(ValueError, match="interrupted"):
        partial.opening_snapshot()
    with pytest.raises(ValueError, match="not finished"):
        partial.result()


def test_rebuild_prior_and_resume_immutable_open_without_duplicate_match(monkeypatch):
    dates = DAYS[:2]
    panel = synthetic_panel(dates, {})
    options = {**replay_options(), "open_ended": True, "transaction_cost_bps": 1, "slippage_bps": 2}
    baseline = ObservedReplay(panel, **options)
    first, normal = baseline.step(), baseline.step()
    partial = ObservedReplay(panel, **options)
    assert partial.step() == first
    opened = partial.opening_snapshot()
    assert set(opened["starting"]) == set(panel.symbols)
    fresh = ObservedReplay(panel, **options)
    assert fresh.step() == first
    monkeypatch.setattr(fresh, "_settle_opening", lambda: pytest.fail("D opening repeated"))
    assert fresh.closing_snapshot(opened) == normal
    assert fresh.account.lots.evidence() == opened["lots"]
    assert fresh.fills == baseline.fills and fresh.series == baseline.series
    with pytest.raises(ValueError, match="fresh price-only prefix"):
        fresh.closing_snapshot(opened)


def test_incomplete_recovery_valuation_stops_before_close_strategy(monkeypatch):
    from prajna_core.adapters.observed_replay import IncompleteClosingValuation, ObservedPanel

    panel = synthetic_panel(DAYS[:2], {})
    options = {**replay_options(), "open_ended": True}
    partial = ObservedReplay(panel, **options)
    partial.step()
    opened = partial.opening_snapshot()
    assert any(opened["shares"].values())
    recovered = ObservedReplay(panel, **options)
    recovered.step()
    original = ObservedPanel.mark

    def missing(self, symbol, index, cutoff):
        row = original(self, symbol, index, cutoff)
        return {**row, "price": None} if index == 1 else row

    monkeypatch.setattr(ObservedPanel, "mark", missing)
    monkeypatch.setattr(recovered, "_close", lambda *_: pytest.fail("Unavailable valuation emitted a close signal"))
    with pytest.raises(IncompleteClosingValuation, match="估值证据不足"):
        recovered.closing_snapshot(opened)
    assert recovered.failed and recovered.index == 1
    with pytest.raises(ValueError, match="interrupted"):
        recovered.step()


def test_native_group_continuation_owns_intent_and_windows_copy():
    from fractions import Fraction
    from types import SimpleNamespace

    from prajna_core.data import etf_portfolio

    original = {"retries": 1, "paused": False, "intent": {"weights": {"511260": 1.0}, "purpose": "initial", "cycle": None},
                "windows": [{"session": "2025-03-21", "window": 120}], "reason": None,
                "band_cash": {"cash": "123/7", "booked": "2025-03-21", "paid": "0"}}
    group = SimpleNamespace(band_cash=SimpleNamespace())
    etf_portfolio._restore_continuation_group(group, original)
    assert etf_portfolio._continuation_group(group) == original
    assert group.pending.cycle is None and group.band_cash.cash == Fraction(123, 7)
    group.windows[0]["window"] = 119
    group.windows.append({"session": "2025-03-24"})
    assert original["windows"] == [{"session": "2025-03-21", "window": 120}]
