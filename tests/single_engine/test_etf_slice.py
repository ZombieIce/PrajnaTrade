import pytest

from prajna.clock import cutoff
from prajna.portfolio import Portfolio

DAYS = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]
S = "510300"
GRANT = dict(symbols=[S], calendar=DAYS, period=1, time_basis="point_in_time")


def projection(days, opening=False):
    records = []
    for d in days:
        for field, value in (("suspended", False), ("etf_open", "10"), ("etf_close", "11")):
            if opening and d == days[-1] and field == "etf_close":
                continue
            stamp = cutoff(d, "close" if field == "etf_close" else "open")
            records.append(dict(session=d, symbol=S, field=field, value=value, available_at=stamp.isoformat()))
    return dict(observations=records, share_events=[], exploration_only=True)


def test_incremental_open_only_and_bounded_history():
    days = DAYS[1:3]
    panel = Portfolio(GRANT, projection(days, True), days=days, opening=True)
    assert panel.quotes[DAYS[2], S] == (10, None)
    assert (DAYS[2], S) not in panel.marks and DAYS[3] not in panel.dates
    with pytest.raises(PermissionError):
        panel.decision_inputs(1, cutoff(DAYS[2], "close"), 1)
    with pytest.raises(PermissionError):
        Portfolio(GRANT, projection(days), days=days, opening=True)
    with pytest.raises(PermissionError):
        Portfolio(GRANT, projection(DAYS[1:]), days=days)
    panel = Portfolio(GRANT, projection(days), days=days)
    history, current = panel.decision_inputs(1, cutoff(DAYS[2], "close"), 1)
    assert history["bars"][0]["session"] == DAYS[1]
    assert current["same_session_bars"][S]["close"] == 11
    with pytest.raises(ValueError):
        panel.decision_inputs(1, cutoff(DAYS[2], "close"), 2)


@pytest.mark.parametrize("field", ["etf_open", "suspended", "etf_close"])
def test_each_economic_input_must_be_visible_at_its_own_phase(field):
    data = projection(DAYS)
    row = next(r for r in data["observations"] if r["field"] == field)
    row["available_at"] = DAYS[0] + ("T15:32:00+08:00" if field == "etf_close" else "T15:02:00+08:00")
    with pytest.raises(PermissionError):
        Portfolio(GRANT, data)


def test_suspended_open_retains_last_price_without_releasing_a_close():
    days = DAYS[:2]
    data = projection(days, True)
    data["observations"].pop()
    data["observations"][-1]["value"] = True
    data["share_events"] = [dict(symbol=S, effective_date=DAYS[1], ratio="2", full_day_halt=True)]
    panel = Portfolio(GRANT, data, days=days, opening=True)
    assert panel.suspended[DAYS[1], S] == 11
    assert panel.splits[DAYS[1]][S][:2] == (2, 1)
    with pytest.raises(PermissionError):
        panel.mark(S, 0, cutoff(DAYS[1], "open"))
