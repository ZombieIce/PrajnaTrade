"""Price-only breakout and volatility studies at the existing operator seam."""

import pytest
from cli_helpers import data_report
from test_v2_etf_momentum import authorize, request
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import SESSIONS, synthetic_release
from test_v2_native_etf_factor import native_cycle

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def bind(root, capsys, **kwargs):
    record_workspace(root)
    release, _ = synthetic_release(root, capsys, **kwargs)
    return native_cycle(lambda *args: data_report(root, capsys, *args), release)


def test_breakout_episode_dedup_spacing_and_maturity(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    # Reuse #413's hand-verifiable path; the final edge has no mature label.
    prices = dict(zip((("513300", day) for day in SESSIONS[2:10]),
                      ("9", "9", "9.1", "9.2", "9", "9.5", "9.4", "9.8"), strict=True))
    research, cycle = bind(tmp_path, capsys, closes=prices)
    req = request(factor, cycle, name="etf_breakout")
    with no_payload(monkeypatch):
        fit = authorize(factor, (*req, "--event-spacing", "5"), research)
    assert fit["signal_rule"] == {"rule": "price_breakout"}
    assert fit["event_policy"]["min_spacing_sessions"] == 5
    assert fit["selection"]["fields"] == ["etf_close", "suspended"]
    run = ("study-etf", *req, "--grant", fit["grant_id"])
    result = factor(*run)
    assert not result["formal_validation_eligible"] and not result["shadow_eligible"]
    assert result["price_event_signals"] == {"selected_on_decision_axis": 2,
                                               "ignored": {"continuing_episode": 1, "minimum_spacing": 1}}
    one, five, twenty = result["horizons"]
    event = one["price_events"]
    assert one["matched"] == 6 and one["selected"] == 3
    assert event["paired"] == 1 and event["losses"] == {"clipped": 1} and event["overlapping"] == 0
    assert event["mean"] == pytest.approx(.1 / 9.1)
    assert event["always_hold_mean"] == one["hold_mean"]
    assert event["event_minus_always_hold"] == pytest.approx(.1 / 9.1 - one["hold_mean"])
    assert five["price_events"]["paired"] == 1 and twenty["price_events"]["losses"] == {"clipped": 2}
    assert factor(*run, "--verify", result["receipt_id"]) == result


def test_predeclared_volatility_threshold_is_pinned_and_not_derived(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    research, cycle = bind(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"})
    req = request(factor, cycle, days=2, name="etf_volatility")
    with no_payload(monkeypatch):
        authorize(factor, req, research, code=2)
        authorize(factor, (*req, "--split-threshold", "NaN"), research, code=2)
        fit = authorize(factor, (*req, "--split-threshold", "0.04"), research)
    run = ("study-etf", *req, "--grant", fit["grant_id"])
    result = factor(*run)
    assert result["signal_rule"] == {"rule": "above", "threshold": .04}
    one = result["horizons"][0]
    assert one["matched"] == 6 and one["selected"] == 3
    assert one["selected_mean"] == pytest.approx(-1 / 33)
    assert one["other"] + one["selected"] == one["matched"]
    assert factor(*run, "--verify", result["receipt_id"]) == result


def test_false_to_true_events_are_causal_and_missing_breaks_continuity():
    from prajna_core.factor.etf_study_events import event_signals

    flags = [False, True, True, False, True, None, True, False, True]
    rows = [{"reason": "missing" if value is None else None, "value": value} for value in flags]
    accepted, ignored = event_signals(rows, 5)
    assert accepted == {1, 8}
    assert ignored == {"continuing_episode": 1, "minimum_spacing": 1, "unconfirmed_edge": 1}
    for cutoff in range(1, len(rows)):
        assert event_signals(rows[:cutoff], 5)[0] == {i for i in accepted if i < cutoff}
