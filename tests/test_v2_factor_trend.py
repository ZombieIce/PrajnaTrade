"""Synthetic close-only factor comparisons through the operator CLI."""

import json

import pytest
from factor_helpers import sample


def preview(factor, name, close, days=2):
    return factor("expression", "--scope", "builtin", "--factor", name,
                  "--parameters", json.dumps({"days": days}), "--sample", sample(close))


def test_trend_includes_today_and_drops_the_oldest_close(factor):
    report = preview(factor, "trend", [10, 8, 12, 12, 9])
    assert report["resolution"]["definition"]["family"] == "trend"
    assert report["plan"]["history"] == 2
    assert [row["reason"] for row in report["rows"]] == ["warmup", None, None, None, None]
    assert [row["value"] for row in report["rows"]] == pytest.approx([None, -1/9, 1/5, 0, -1/7])


def test_breakout_excludes_today_from_the_high_and_requires_strict_improvement(factor):
    report = preview(factor, "breakout", [10, 8, 12, 12, 9, 10, 11])
    definition = report["resolution"]["definition"]
    assert definition["family"] == "breakout"
    assert definition["output"] == {"type": "boolean", "unit": "flag", "shape": "Asset"}
    assert report["plan"]["history"] == 3
    assert [row["value"] for row in report["rows"]] == [None, None, True, False, False, False, True]


def test_downside_risk_zero_target_uses_all_returns_not_just_losses(factor):
    # Returns: -20%, +50%, 0%, -25%, -25%. The last two losses have
    # zero dispersion around their mean but non-zero loss against zero.
    report = preview(factor, "downside_risk", [10, 8, 12, 12, 9, 6.75])
    assert report["resolution"]["definition"]["family"] == "risk"
    assert report["plan"]["history"] == 3
    assert [row["value"] for row in report["rows"]] == pytest.approx(
        [None, None, 0.14142135623731, 0, 0.17677669529664, 0.25]
    )


@pytest.mark.parametrize("name, history, constant", [
    ("trend", 3, 0), ("breakout", 4, False), ("downside_risk", 4, 0),
])
def test_constant_fractional_prices_and_missing_at_window_boundaries(factor, name, history, constant):
    close = [0.1] * 4 + [None] + [0.1] * 4
    rows = preview(factor, name, close, days=3)["rows"]
    assert [r["reason"] for r in rows] == (
        ["warmup"] * (history-1) + [None] * (5-history)
        + ["missing_input:close"] * history + [None] * (5-history)
    )
    for row in rows:
        if row["reason"]:
            assert row["value"] is None
        else:
            assert row["value"] == constant


def test_zero_prices_distinguish_a_loss_from_undefined_ratios_and_ties(factor):
    close = [10, 0, 0, 5, 5]
    trend = preview(factor, "trend", close)["rows"]
    assert [r["value"] for r in trend] == [None, -1, None, 1, 0]
    assert trend[2]["reason"] == "zero_denominator"
    assert [r["value"] for r in preview(factor, "breakout", close)["rows"]] == [None, None, False, True, False]
    loss = preview(factor, "downside_risk", close, days=1)["rows"]
    assert [r["reason"] for r in loss] == ["warmup", None, "zero_denominator", "zero_denominator", None]
    assert [r["value"] for r in loss] == [None, 1, None, None, 0]


def test_rms_preserves_price_units_without_overflow_from_squaring(factor):
    definition = factor("resolve", "--factor", "downside_risk")["definition"]
    definition["formula"] = "rolling_rms(close, days)"
    factor("register", "--factor", "wrong_unit", "--definition", json.dumps(definition))
    assert factor("expression", "--factor", "wrong_unit", code=2)["status"] == "blocked"
    definition["output"]["unit"] = "CNY/share"
    factor("register", "--factor", "price_rms", "--definition", json.dumps(definition))
    result = factor("expression", "--factor", "price_rms", "--parameters", '{"days":4}',
                    "--sample", sample([1e308] * 4))
    assert result["rows"][-1]["value"] == pytest.approx(1e308)


@pytest.mark.parametrize("name", ["trend", "breakout", "downside_risk"])
def test_etf_uses_its_own_close_units_and_identical_window_rules(factor, name):
    values = [4, 2, 3, 5, None, 8, 8, 8]
    fixture = json.loads(sample(values))
    fixture["fields"] = {"etf_close": values}
    args = ("expression", "--factor", "etf_" + name, "--parameters", '{"days":2}', "--sample")
    factor(*args, sample(values), code=2)
    etf = factor(*args, json.dumps(fixture))
    equity = preview(factor, name, values)
    assert etf["resolution"]["definition"]["inputs"]["etf_close"]["unit"] == "CNY/unit"
    assert etf["resolution"]["calculation_id"] != equity["resolution"]["calculation_id"]
    assert [r["value"] for r in etf["rows"]] == [r["value"] for r in equity["rows"]]
    assert etf["rows"][5]["reason"] == "missing_input:etf_close"


@pytest.mark.parametrize("status", ["suspended", "stale"])
def test_carried_mark_invalidates_only_windows_that_consume_it(factor, status):
    fixture = sample([10, 999, 12, 12, 9], quote_status=["observed", status] + ["observed"] * 3)
    args = ("--parameters", '{"days":2}', "--sample", fixture)
    for name in ("trend", "breakout", "downside_risk"):
        rows = factor("expression", "--scope", "builtin", "--factor", name, *args)["rows"]
        assert [r["reason"] for r in rows] == (
            ["warmup", status, status, None, None] if name == "trend"
            else ["warmup", "warmup", status, status, None]
        )

# Independent scope fixture.
