"""Synthetic single-asset windows only. No source, project, or strategy loading."""
import pytest

from prajna.features import evaluate, market_formula, required_history

DAYS = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]


def rows(formula, *, status=None, parameters=None, **fields):
    days = DAYS[:len(next(iter(fields.values())))]
    visible = {k: [d+"T15:30:00+08:00" for d in days] for k in fields}
    return evaluate(formula, days, fields, available_at=visible, parameters=parameters, quote_status=status)


def test_lagged_trailing_window_is_prefix_invariant():
    formula = "where(close > rolling_mean(lag(close, n), 2) and not st, close / rolling_mean(lag(close, n), 2) - 1, 0)"
    assert required_history(formula, {"n": 1}) == 3
    full = rows(formula, close=[2, 4, 6, 100], st=[False, False, False, True], parameters={"n": 1})
    assert [row["value"] for row in full] == [None, None, 1, 0]
    assert full[:3] == rows(formula, close=[2, 4, 6], st=[False]*3, parameters={"n": 1})


@pytest.mark.parametrize("etf", [True, False])
def test_market_price_volume_and_downside_risk(etf):
    key = "etf_" if etf else ""
    fields = {key+"close": [10, 12, 9]}
    def result(name, **extra):
        return rows(market_formula(name, etf=etf), **fields, **extra, parameters={"days": 2})[-1]["value"]
    assert result("volatility") == pytest.approx(0.225)
    assert result("downside_risk") == pytest.approx((0.25**2 / 2)**0.5)
    assert result("trend") == pytest.approx(9 / 10.5 - 1)
    assert result("breakout") is False
    assert result("price_volume", **{key+"volume": [0, 3, 1]}) == pytest.approx(0.0875)


def test_missing_stale_suspended_and_late_quotes_are_not_marks():
    result = rows("rolling_sum(close, 2)", close=[1, None, 2, 6])
    assert [r["reason"] for r in result] == ["warmup", "missing_input:close", "missing_input:close", None]
    assert result[-1]["value"] == 8
    result = rows("close", close=[1, 1], status=["stale", "suspended"])
    assert [r["reason"] for r in result] == ["stale", "suspended"]
    result = evaluate("close", DAYS[:2], {"close": [4, 5]},
                      available_at={"close": [DAYS[0]+"T15:31:01+08:00", None]})
    assert all(r["reason"] == "no_visible_observation" and r["value"] is None for r in result)
    assert rows("close / lag(close, 1)", close=[0, 2])[-1]["reason"] == "zero_denominator"


@pytest.mark.parametrize("formula", ["lag(close, -1)", "lag(close, True)", "close + volume", "close[0]",
                                     "adjusted_close", "open('x')", "rolling_sum(st, 2)", "log(close)"])
def test_only_causal_typed_operators(formula):
    with pytest.raises(ValueError):
        required_history(formula)


@pytest.mark.parametrize(("operator", "expected"), [
    ("rolling_mean", 3), ("rolling_std", 1), ("rolling_sum", 6), ("rolling_rank", 1),
    ("rolling_min", 2), ("rolling_max", 4), ("rolling_median", 3), ("rolling_mad", 1),
    ("rolling_range", 2), ("rolling_zscore", 1), ("rolling_rms", 10**0.5),
    ("decay_linear", 10/3), ("decay_exponential", 3.5),
])
def test_trailing_endpoint_never_changes_with_future_input(operator, expected):
    formula = f"{operator}(close, 2)"
    report = rows(formula, close=[2, 4, 6])
    assert report[0]["reason"] == "warmup"
    assert report[1]["value"] == pytest.approx(expected)
    assert report[:2] == rows(formula, close=[2, 4, 700])[:2]


def test_status_and_basis_cannot_turn_a_suspended_mark_into_a_quote():
    report = rows("where(suspended, previous_close, close)", suspended=[True, False],
                  previous_close=[2, 3], close=[999, 4])
    assert [r["value"] for r in report] == [2, 4]
    with pytest.raises(ValueError, match="Contradictory"):
        rows("where(suspended, 0, close)", close=[3], suspended=[True], status=["observed"])
    with pytest.raises(ValueError, match="timezone"):
        evaluate("close", DAYS[:1], {"close": [3]}, available_at={"close": [DAYS[0]+"T15:00:00"]})
