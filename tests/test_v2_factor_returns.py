"""Hand-calculated synthetic close ratios via prajna-factor expression."""

import json

import pytest
from factor_helpers import sample


def test_returns_default_one_period_vs_original_momentum_default_twenty(factor):
    result = factor("expression", "--factor", "returns", "--sample", sample([8, 12, 9, 9]))
    assert result["scope"] == result["data_kind"] == "synthetic"
    assert result["plan"]["history"] == 2
    assert [r["value"] for r in result["rows"]] == [None, .5, -.25, 0]
    original = factor("resolve", "--factor", "momentum")
    assert original["version"] == "f10c2df54c71384634f826663e8cc9013bd8b83876b8f35fc02a7588db9d23c4"
    assert original["calculation_id"] == "16587cd30494adf877ae7c5beff7188d305d0101d5a11992fa71713c173c932f"


def test_two_period_directions_and_window_endpoints(factor):
    args = ("--parameters", '{"days":2}', "--sample", sample([8, 12, 10, 9, 10]))
    returns, momentum, reversal = [
        factor("expression", "--scope", "builtin", "--factor", name, *args)
        for name in ("returns", "momentum", "reversal")
    ]
    for result in (returns, momentum, reversal):
        assert result["plan"]["history"] == 3
        assert [r["reason"] for r in result["rows"]] == ["warmup", "warmup", None, None, None]
    assert returns["rows"] == momentum["rows"]
    assert [r["value"] for r in momentum["rows"]] == [None, None, .25, -.25, 0]
    assert [r["value"] for r in reversal["rows"]] == [None, None, -.25, .25, 0]
    assert returns["resolution"]["version"] != momentum["resolution"]["version"]
    assert returns["resolution"]["calculation_id"] == momentum["resolution"]["calculation_id"]
    assert returns["resolution"]["calculation_id"] != reversal["resolution"]["calculation_id"]


def test_halt_and_stale_marks_never_enter_current_or_lagged_close(factor):
    # A gap remains a session. At t=2 the two observed endpoints are 8 and 10.
    status = ["observed", "suspended", "observed", "observed", "stale", "observed", "observed"]
    for placeholder in (None, 8, 999):
        fixture = sample([8, placeholder, 10, 10, placeholder, 15, 15], quote_status=status)
        args = ("--parameters", '{"days":2}', "--sample", fixture)
        for name, sign in [("returns", 1), ("momentum", 1), ("reversal", -1)]:
            rows = factor("expression", "--factor", name, *args)["rows"]
            assert [r["value"] for r in rows] == [None, None, .25*sign, None, None, .5*sign, None]
            assert [r["reason"] for r in rows] == [
                "warmup", "warmup", None, "suspended", "stale", None, "stale",
            ]


def test_etf_uses_distinct_price_unit_and_same_lag_and_gap_policy(factor):
    fixture = json.loads(sample([4, 4, 6, 3], quote_status=["observed", "suspended", "observed", "observed"]))
    args = ("--parameters", '{"days":1}', "--sample")
    factor("expression", "--factor", "etf_returns", *args, json.dumps(fixture), code=2)
    fixture["fields"] = {"etf_close": fixture["fields"]["close"]}
    for name, last in [("etf_returns", -.5), ("etf_momentum", -.5), ("etf_reversal", .5)]:
        report = factor("expression", "--factor", name, *args, json.dumps(fixture))
        assert report["resolution"]["definition"]["inputs"]["etf_close"]["unit"] == "CNY/unit"
        assert [r["value"] for r in report["rows"]] == [None, None, None, last]
        assert [r["reason"] for r in report["rows"]] == ["warmup", "suspended", "suspended", None]


def test_explicit_halt_field_also_vetoes_carried_marks_in_declared_expression(factor):
    definition = factor("resolve", "--factor", "returns")["definition"]
    definition["inputs"]["suspended"] = {"type": "boolean", "unit": "flag"}
    factor("register", "--factor", "declared", "--definition", json.dumps(definition))
    args = ("expression", "--factor", "declared", "--sample")
    fields = {"suspended": [False, True, False, False]}
    values = [8, 8, 10, 15]
    report = factor(*args, sample(values, **fields))
    assert [r["reason"] for r in report["rows"]] == ["warmup", "suspended", "suspended", None]
    assert report["rows"][-1]["value"] == .5
    factor(*args, sample(values, **fields, quote_status=["observed"]*4), code=2)


@pytest.mark.parametrize("status", [None, "observed", [], ["observed"], ["observed", True],
                                    ["stale", "trading"], ["observed", {}]])
def test_quote_status_is_closed_and_session_aligned(factor, status):
    fixture = dict(json.loads(sample([8, 10])), quote_status=status)
    assert factor("expression", "--factor", "returns", "--sample", json.dumps(fixture), code=2)["status"] == "blocked"


@pytest.mark.parametrize("name,history", [("returns", 2), ("momentum", 21), ("reversal", 6)])
def test_default_warmup_includes_today_and_lag_and_refuses_invalid_horizon(factor, name, history):
    args = ("expression", "--factor", name, "--scope", "builtin")
    report = factor(*args, "--sample", sample([4] * history))
    assert report["plan"]["history"] == history
    assert [r["reason"] for r in report["rows"]] == ["warmup"] * (history - 1) + [None]
    assert report["rows"][-1]["value"] == 0
    for days in (-1, 0, .5, True):
        factor(*args, "--parameters", json.dumps({"days": days}), code=2)


def test_missing_quote_blocks_a_full_rolling_window_but_not_the_st_flag(factor):
    definition = factor("resolve", "--factor", "returns")["definition"]
    definition["inputs"]["st"] = {"type": "boolean", "unit": "flag"}
    definition["formula"] = "where(st, 0, close / rolling_mean(close, days) - 1)"
    factor("register", "--factor", "rolling_example", "--definition", json.dumps(definition))
    fixture = sample([8, 8, 8, 24], st=[False, True, False, False],
                     quote_status=["observed", "missing", "observed", "observed"])
    rows = factor("expression", "--factor", "rolling_example", "--parameters", '{"days":2}',
                  "--sample", fixture)["rows"]
    assert [r["reason"] for r in rows] == ["warmup", None, "missing", None]
    assert [r["value"] for r in rows] == [None, 0, None, .5]
