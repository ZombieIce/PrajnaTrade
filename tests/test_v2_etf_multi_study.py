"""Three ETF windows must match actual decision and exit dates, never compact gaps."""
from datetime import datetime

import pytest

from prajna_core.factor.alignment import Cell
from prajna_core.factor.etf_multi_study import common_windows


def asset(symbol, dates, step, missing=()):
    decisions, cells, status = [], [], []
    for i, day in enumerate(dates):
        clock = day + "T15:31:00+08:00"
        ok = day not in missing
        decisions.append({"session": day, "reason": None if ok else "missing", "value": (1 if i % 2 == 0 else -1) if ok else None})
        cells.append(Cell(asset=symbol, field="etf_close", unit="CNY/unit", basis="raw", economic_at=clock,
                          available_at=clock, usable_at=clock, lag_seconds=None, value=10.0 + step * i,
                          reason=None) if ok else None)
        status.append("observed" if ok else "missing")
    return decisions, cells, status


def test_date_intersection_keeps_each_own_baseline_and_exit():
    dates = ["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09", "2025-01-10"]
    series = {
        "A": asset("A", dates, 1),
        "B": asset("B", dates, 2, missing=(dates[1],)),
        "C": asset("C", dates[1:], 3),
    }
    result = common_windows(series, fit_at=datetime.fromisoformat(dates[-1]+"T15:31:00+08:00"), lookback=2, diagnostics=None, horizons=(1, 5))
    one, five = result
    assert one["matched"] == 2
    assert one["first_signal"] == dates[2] and one["last_exit"] == dates[4]
    rows = one["assets"]
    assert rows["A"]["matched"] == rows["B"]["matched"] == rows["C"]["matched"] == 2
    assert rows["A"]["losses"]["other_asset_unavailable"] == 2
    assert rows["B"]["losses"] == {"exit:missing": 1, "signal:missing": 1}
    assert rows["A"]["hold_mean"] == pytest.approx((13/12-1 + 14/13-1)/2)
    assert rows["B"]["hold_mean"] == pytest.approx((16/14-1 + 18/16-1)/2)
    assert rows["C"]["hold_mean"] == pytest.approx((16/13-1 + 19/16-1)/2)
    assert five["matched"] == 0 and all(w["hold_mean"] is None for w in five["assets"].values())


def test_equal_signal_date_different_exit_not_a_match():
    a = ["2025-01-06", "2025-01-07", "2025-01-08"]
    b = ["2025-01-06", "2025-01-08"]
    result = common_windows({"A": asset("A", a, 1), "B": asset("B", b, 2)},
                            fit_at=datetime.fromisoformat(a[-1]+"T15:31:00+08:00"),
                            lookback=2, diagnostics=None, horizons=(1,))[0]
    assert result["matched"] == 0
    assert result["assets"]["A"]["losses"]["other_asset_unavailable"] == 2
