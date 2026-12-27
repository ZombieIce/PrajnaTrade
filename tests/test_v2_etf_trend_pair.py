"""The two close-only signals must use precisely the same matured cohort."""

import pytest
from cli_helpers import data_report
from test_v2_etf_momentum import authorize, request
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import SESSIONS, synthetic_release
from test_v2_native_etf_factor import native_cycle

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_paired_trend_signal_uses_common_mature_labels_and_verifies(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    prices = {("513300", SESSIONS[i]): "9.9" if i % 2 else "9" for i in range(1, 10)}
    release, _ = synthetic_release(tmp_path, capsys, closes=prices)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = request(factor, cycle, days=2)
    trend = request(factor, cycle, days=2, name="etf_trend")
    with no_payload(monkeypatch):
        fit = authorize(factor, (*req, "--compare-study", trend[1], "--diagnostics"), research)
    assert fit["selection"]["fields"] == ["etf_close", "suspended"]
    assert fit["selection"]["symbols"] == ["513300"]
    assert not fit["formal_validation_eligible"] and not fit["shadow_eligible"]
    report = factor("study-etf", *req, "--grant", fit["grant_id"])
    assert report["paired_study"]["study_id"] == trend[1]
    assert report["paired_study"]["factor"] == "etf_trend"
    assert report["warmup_used"] == 2
    one, five, twenty = report["horizons"]
    assert one["matched"] == 6 and one["positive"] == 0
    assert one["trend"]["positive"] == 3 and one["direction_disagreement"] == 3
    assert one["trend"]["positive_mean"] == pytest.approx(9 / 9.9 - 1)
    assert one["trend"]["timing_mean"] == pytest.approx((9 / 9.9 - 1) / 2)
    assert one["hold_mean"] == pytest.approx(((9 / 9.9 - 1) + (9.9 / 9 - 1)) / 2)
    assert one["diagnostics"]["effective_pairs"] == one["trend"]["diagnostics"]["effective_pairs"] == 6
    assert five["matched"] == 2 and twenty["clipped"] == 7
    assert factor("study-etf", *req, "--grant", fit["grant_id"], "--verify", report["receipt_id"]) == report
    wrong = request(factor, cycle, days=3, name="etf_trend")
    authorize(factor, (*req, "--compare-study", wrong[1]), research, code=2)
    authorize(factor, (*req, "--compare-study", req[1]), research, code=2)


def test_companion_missing_slot_is_not_compacted_or_counted_twice():
    from datetime import datetime

    from prajna_core.factor import etf_study
    from prajna_core.factor.alignment import Cell

    dates = SESSIONS[:5]
    clocks = [day + "T15:31:00+08:00" for day in dates]
    cells = [Cell(asset="513300", field="etf_close", unit="CNY/unit", basis="raw", economic_at=t,
                  available_at=t, usable_at=t, lag_seconds=None, value=9.0 + i, reason=None)
             for i, t in enumerate(clocks)]
    momentum = [{"session": d, "reason": None, "value": 1.0} for d in dates]
    trend = [{"session": d, "reason": None, "value": -1.0} for d in dates]
    trend[1] = {"session": dates[1], "reason": "missing", "value": None}
    momentum[2] = {"session": dates[2], "reason": "missing", "value": None}
    trend[2] = {"session": dates[2], "reason": "missing", "value": None}
    result = etf_study.study_window(1, momentum, cells, ["observed"] * 5, 5, datetime.fromisoformat(clocks[-1]), None, 2, trend)
    assert result["losses"] == {"trend:missing": 1, "signal:missing": 1}
    assert result["matched"] == 2 and result["clipped"] == 1
    assert result["positive"] == result["trend"]["nonpositive"] == result["direction_disagreement"] == 2
    # No compacting dates: the labels start at indices 0 and 3, not 0 and 1.
    assert result["hold_mean"] == pytest.approx(((10 / 9 - 1) + (13 / 12 - 1)) / 2)
