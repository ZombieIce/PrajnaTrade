"""Small exact operation examples via registered expressions and timed alignment."""

import json

import pytest
from factor_helpers import sample


def calculate(factor, formula, unit, values, *, code=0):
    declaration = factor("resolve", "--factor", "returns")["definition"]
    declaration["formula"] = formula
    declaration["output"]["unit"] = unit
    factor("register", "--factor", "worked", "--definition", json.dumps(declaration))
    return factor("expression", "--factor", "worked", "--sample", sample(values), code=code)


@pytest.mark.parametrize("formula,unit,expected", [
    ("minimum(close, 2)", "CNY/share", [1, 2, 2]),
    ("maximum(close, 2)", "CNY/share", [2, 4, 9]),
    ("sign(close - 4)", "ratio", [-1, 0, 1]),
    ("sqrt(close / lag(close, 1))", "ratio", [None, 2, 1.5]),
    ("log(close / lag(close, 1))", "ratio", [None, 1.38629436112, .81093021622]),
    ("exp(close / lag(close, 1))", "ratio", [None, 54.5981500331, 9.48773583636]),
])
def test_scalar_domain_and_units(factor, formula, unit, expected):
    report = calculate(factor, formula, unit, [1, 4, 9])
    assert [r["value"] for r in report["rows"]] == pytest.approx(expected)


@pytest.mark.parametrize("formula", ["sqrt(close)", "exp(close)", "log(close)", "sign(close > 0)",
                                    "minimum(close, False)", "maximum(close)"])
def test_scalar_dimension_or_arity_error_blocks_before_execution(factor, formula):
    assert calculate(factor, formula, "ratio", [1], code=2)["status"] == "blocked"


@pytest.mark.parametrize("op,reasons", [
    ("sqrt", ["warmup", "domain_error", None, "zero_denominator"]),
    ("log", ["warmup", "domain_error", "domain_error", "zero_denominator"]),
    ("exp", ["warmup", None, None, "zero_denominator"]),
])
def test_domain_failure_does_not_substitute_zero(factor, op, reasons):
    rows = calculate(factor, f"{op}(close / lag(close, 1))", "ratio", [1, -1, 0, 2])["rows"]
    assert [r["reason"] for r in rows] == reasons


@pytest.mark.parametrize("op,expected", [
    ("rolling_median", 4),
    ("rolling_mad", 2),
    ("rolling_range", 6),
    ("decay_linear", 30 / 6),  # old to new weights 1, 2, 3
    ("decay_exponential", 34 / 7),  # finite span 3, weights 1, 2, 4
])
def test_full_trailing_units_weights_and_gap_propagation(factor, op, expected):
    report = calculate(factor, f"{op}(close, 3)", "CNY/share", [2, 8, 4, None])
    assert report["plan"]["history"] == 3
    assert [r["value"] for r in report["rows"]] == pytest.approx([None, None, expected, None])
    assert report["rows"][-1]["reason"] == "missing_input:close"


@pytest.mark.parametrize("op,unit,values,last_reason", [
    ("rolling_rank", "ratio", [None, None, 5/6, 2/3], None),
    ("rolling_zscore", "score", [None, None, .7071067811865475, None], "zero_denominator"),
])
def test_trailing_rank_ties_and_constant_zscore(factor, op, unit, values, last_reason):
    rows = calculate(factor, f"{op}(close, 3)", unit, [2, 8, 8, 8])["rows"]
    assert [r["value"] for r in rows] == pytest.approx(values)
    assert rows[-1]["reason"] == last_reason


def test_inventory_distinguishes_expression_grammar_from_aligned_operations(factor):
    report = factor("coverage")
    assert report["scope"] == report["data_kind"] == "synthetic"
    assert set(report["families"]) == {
        "returns", "momentum", "trend", "reversal", "volatility", "risk",
        "price_volume", "breakout", "cross_asset",
    }
    for family, names in report["families"].items():
        for name in names:
            planned = factor("expression", "--scope", "builtin", "--factor", name)
            assert planned["resolution"]["definition"]["family"] == family
    ops = report["operators"]
    assert ops["pair"] == ["return_spread"]
    assert ops["cross_section"] == ["cs_rank", "cs_zscore"]
    assert len(set(ops["asset"])) == 37
    assert {"decay_linear", "decay_exponential", "where", "lag", "rolling_mad"} <= set(ops["asset"])
    assert len(set().union(*ops.values())) == report["operator_count"] == 40
