import json

import pytest

from prajna.factor import rank_returns
from prajna.features import compare, definition

DAYS = ["2025-01-02", "2025-01-03", "2025-01-06"]


def panel(closes):
    return dict(fields={"close": closes}, available_at={"close": [d+"T15:30:00+08:00" for d in DAYS[:len(closes)]]})


def test_same_window_frozen_parameters_and_subpool():
    definitions = [definition("momentum", 1), definition("momentum", 2), definition("reversal", 1)]
    prices = {"A": [99, 100, 103], "B": [99, 100, 95], "C": [98, 100, 100]}
    panels = {s: panel(p) for s, p in prices.items()}
    reports = compare(definitions, DAYS, panels, start=DAYS[-1])
    assert len({r["id"] for r in reports}) == 3
    for report in reports:
        spec = report["definition"]
        scores = rank_returns(prices, spec["parameters"]["days"], spec["name"])
        assert {row["symbol"]: row["value"] for row in report["rows"]} == scores
        assert len(report["rows"]) == 3
    frozen = json.loads(json.dumps(reports[0]))
    definitions[0]["parameters"]["days"] = 2
    assert reports[0] == frozen
    subset, = compare([frozen["definition"]], DAYS, {"B": panels["B"]}, start=DAYS[-1])
    assert subset["rows"] == [frozen["rows"][1]] and subset["id"] == frozen["id"]


def test_no_future_or_label_inputs():
    quote = panel([100, 103, 105])
    args = [definition("momentum", 1)], DAYS, {"A": quote}
    first, = compare(*args, start=DAYS[1])
    quote["fields"]["close"][-1] = 999
    quote["available_at"]["close"][-1] = DAYS[-1]+"T15:32:00+08:00"
    retry, = compare(*args, start=DAYS[1])
    assert retry["rows"][0] == first["rows"][0]
    assert retry["rows"][1]["value"] is None
    quote["fields"]["forward_return"] = [1, 1, 1]
    with pytest.raises(ValueError):
        compare(*args, start=DAYS[1])


@pytest.mark.parametrize("etf", [False, True])
def test_mature_horizons_never_change_signal(etf):
    from prajna.factor import fixed_scores

    field = "etf_close" if etf else "close"
    spec = definition("momentum", 1, etf=etf)
    prices = [100, 103, 108.15]
    stamps = [day + "T15:31:00+08:00" for day in DAYS]

    def panels(n):
        return {"A": dict(fields={field: prices[:n]}, available_at={field: stamps[:n]})}

    report, = compare([spec], DAYS, panels(3), start=DAYS[1], horizons=[1, 2])
    first, immature = report["horizons"]
    assert first == dict(sessions=1, count=1, immature=1, unavailable=0, mean_return=pytest.approx(.05), mean_product=pytest.approx(.0015))
    assert immature == dict(sessions=2, count=0, immature=2, unavailable=0, mean_return=None, mean_product=None)
    prices[-1] = 1
    assert fixed_scores(spec, DAYS[:2], panels(2)) == pytest.approx({"A": .03})
    stamps[-1] = DAYS[-1]+"T15:32:00+08:00"
    retry, = compare([spec], DAYS, panels(3), start=DAYS[1], horizons=[1])
    assert retry["horizons"][0]["count"] == 0 and retry["id"] == report["id"]
    with pytest.raises(ValueError):
        fixed_scores(spec, DAYS, panels(3))
    for invalid in (report, dict(spec, eligibility=True), dict(spec, parameters=dict(days=1, label=7))):
        with pytest.raises(ValueError):
            fixed_scores(invalid, DAYS[:2], panels(2))
    for invalid in ([0], [True], [1, 1]):
        with pytest.raises(ValueError):
            compare([spec], DAYS, panels(3), start=DAYS[1], horizons=invalid)


def test_compare_projects_each_close_once_and_refuses_research_parameters(monkeypatch):
    from prajna.features import expression

    calls = []
    project = expression._column

    def record(*args):
        calls.append(args[0])
        return project(*args)

    monkeypatch.setattr(expression, "_column", record)
    inputs = {"A": panel([100, 103, 105])}
    compare([definition("momentum", 1), definition("reversal", 1)], DAYS, inputs, start=DAYS[1], horizons=[1])
    assert calls == ["close"]
    for key in ("forward_return", "score", "eligibility", "rating", "favorite", "outcomes", "lag"):
        spec = dict(name="bad", formula=f"close + {key}", parameters={key: 1})
        with pytest.raises(ValueError):
            compare([spec], DAYS, inputs, start=DAYS[1])


def test_check_inputs_before_usage_or_opening():
    from prajna.features.comparison import check_inputs

    stock = definition("momentum", 2)
    callback = definition("reversal", 1, etf=True)
    flag = dict(stock, formula="close > lag(close, days)")
    check_inputs(None, [1], etf=True)
    check_inputs([stock], (), etf=False, history=3)
    check_inputs([callback], (), etf=True, history=2)
    check_inputs([flag], (), etf=False)
    for specs, horizons, history in (
        (None, [1, 1], None), ([], (), None), ((stock,), (), None),
        ([stock], (), 2), ([flag], (), 3), ([callback], (), 2), ([callback], (), None),
    ):
        with pytest.raises(ValueError):
            check_inputs(specs, horizons, etf=False, history=history)


@pytest.mark.parametrize("summary", ["mean_return", "mean_product"])
def test_horizon_statistics_cannot_be_bound_into_a_decision(summary):
    from prajna.factor import fixed_scores

    spec = definition("momentum", 1)
    quotes = {"A": panel([100, 103, 108])}
    report, = compare([spec], DAYS, quotes, start=DAYS[1], horizons=[1])
    fitted = dict(spec, formula=spec["formula"] + " + " + summary,
                  parameters={**spec["parameters"], summary: report["horizons"][0][summary]})
    with pytest.raises(ValueError, match="factor parameters"):
        fixed_scores(fitted, DAYS[:2], {"A": panel([100, 103])})


def test_same_expression_ten_twenty_and_reason_counts():
    from datetime import date, timedelta

    days = [str(date(2025, 1, 1) + timedelta(days=i)) for i in range(23)]
    prices = [100+i for i in range(23)]
    visibility = [day+"T15:30:00+08:00" for day in days]
    defs = [definition("momentum", n) for n in (10, 20)]
    data = {"A": dict(fields={"close": prices}, available_at={"close": visibility})}
    ten, twenty = compare(defs, days, data, start=days[0], horizons=[1])
    assert ten["rows"][19]["value"] == pytest.approx(119/109 - 1)
    assert twenty["rows"][19]["reason"] == "warmup"
    assert twenty["rows"][20]["value"] == pytest.approx(120/100 - 1)
    prices[21] = None
    visibility[22] = days[22]+"T16:00:00+08:00"
    _, damaged = compare(defs, days, data, start=days[20], horizons=[1])
    assert [r["reason"] for r in damaged["rows"]] == [None, "missing_input:close", "no_visible_observation"]
    assert damaged["horizons"][0] == dict(sessions=1, count=0, immature=1, unavailable=2,
                                          mean_return=None, mean_product=None)
