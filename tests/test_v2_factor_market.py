"""Worked synthetic ETF and stock calculations via the public operator CLI."""

import json

import pytest
from cli_helpers import repo_root
from factor_helpers import sample


@pytest.mark.parametrize("prefix,price,unit", [("", "close", "CNY/share"), ("etf_", "etf_close", "CNY/unit")])
def test_daily_volatility_is_population_dispersion_of_returns(factor, prefix, price, unit):
    fixture = json.loads(sample([8, 12, 9, 9, 0, 5]))
    fixture["fields"] = {price: fixture["fields"]["close"]}
    result = factor("expression", "--scope", "builtin", "--factor", prefix + "volatility",
                    "--parameters", '{"days":2}', "--sample", json.dumps(fixture))
    definition = result["resolution"]["definition"]
    assert definition["inputs"][price]["unit"] == unit
    assert definition["output"]["unit"] == "ratio"
    assert result["plan"]["history"] == 3
    assert [r["value"] for r in result["rows"]] == [None, None, .375, .125, .5, None]
    assert result["rows"][-1]["reason"] == "zero_denominator"


@pytest.mark.parametrize("prefix,unit", [("", "shares"), ("etf_", "units")])
def test_volume_weighted_return_uses_same_session_volume_and_matching_units(factor, prefix, unit):
    args = ("expression", "--factor", prefix + "price_volume", "--parameters", '{"days":2}', "--sample")
    fixture = json.loads(sample([8, 12, 9, 18, 9, 5], volume=[99, 3, 1, 0, 0, 7],
                                 quote_status=["observed"] * 5 + ["stale"]))
    fixture["fields"] = {prefix + name: values for name, values in fixture["fields"].items()}
    result = factor(*args, json.dumps(fixture))
    definition = result["resolution"]["definition"]
    assert definition["inputs"][prefix + "volume"]["unit"] == unit
    assert definition["output"]["unit"] == "ratio"
    # (3 × .5 + 1 × -.25) / 4. Volume of the initial reference date is not used.
    assert [r["value"] for r in result["rows"]] == [None, None, .3125, -.25, None, None]
    assert [r["reason"] for r in result["rows"]][-2:] == ["zero_denominator", "stale"]
    fixture["fields"]["amount"] = fixture["fields"].pop(prefix + "volume")
    assert factor(*args, json.dumps(fixture), code=2)["status"] == "blocked"


@pytest.fixture
def pair():
    return json.loads((repo_root() / "examples/factor-spread-synthetic.json").read_text())


def spread(factor, pair, *, name="etf_stock_spread", lag=1, code=0):
    return factor("expression", "--scope", "builtin", "--factor", name,
                  "--parameters", json.dumps({"lag_days": lag}), "--sample", json.dumps(pair), code=code)


def test_pair_uses_ordered_identities_and_lags_the_right_daily_return_only(factor, pair):
    result = spread(factor, pair)
    assert result["data_kind"] == result["scope"] == "synthetic"
    assert result["shape"] == "Pair" and not result["decision_input"]
    assert result["assets"] == ["Z-ETF", "A-STOCK"]
    assert [c["unit"] for c in result["rows"][0]["cells"]] == ["CNY/unit", "CNY/share"]
    assert result["plan"]["history"] == 3
    assert result["resolution"]["definition"]["output"]["unit"] == "ratio"
    # Jan 7: -.25 - .25; Jan 8: 1 - (-.2), despite no stock quote on Jan 8.
    assert [r["value"] for r in result["rows"]] == pytest.approx([None, None, -.5, 1.2])
    assert result["rows"][2]["right_session"] == "2026-01-06"
    same_day = spread(factor, pair, lag=0)
    assert same_day["plan"]["history"] == 2
    assert [r["value"] for r in same_day["rows"]] == pytest.approx([None, .25, -.05, None])
    assert result["resolution"]["calculation_id"] != same_day["resolution"]["calculation_id"]
    pair["series"].reverse()
    assert spread(factor, pair, code=2)["status"] == "blocked"
    inverse = spread(factor, pair, name="stock_etf_spread", lag=0)
    assert inverse["pair_id"] != same_day["pair_id"]
    assert [r["value"] for r in inverse["rows"]] == pytest.approx([None, -.25, .05, None])


def test_pair_lag_never_compresses_an_empty_session_or_backfills_a_late_quote(factor, pair):
    pair["series"][0]["observations"].pop(1)
    late = pair["series"][1]["observations"][1]
    late["available_at"] = "2026-01-06T15:31:01+08:00"
    result = spread(factor, pair)
    assert [r["reason"] for r in result["rows"]] == [
        "warmup", "warmup", "no_visible_observation", "no_visible_observation"
    ]
    assert result["rows"][1]["cells"][1]["economic_at"] is None
    assert result["rows"][2]["right_session"] == "2026-01-06"
    late["raw"] = 99
    assert spread(factor, pair) == result
    for lag in (-1, True, .5):
        assert spread(factor, pair, lag=lag, code=2)["status"] == "blocked"


@pytest.mark.parametrize("asset,field", [("etf", "etf_close"), ("stock", "close")])
def test_order_matters_even_for_same_unit_pair(factor, pair, asset, field):
    name = f"{asset}_{asset}_spread"
    for series in pair["series"]:
        series["field"] = field
    first = spread(factor, pair, name=name)
    pair["series"].reverse()
    reverse = spread(factor, pair, name=name)
    assert first["resolution"] == reverse["resolution"]
    assert first["pair_id"] != reverse["pair_id"]
    assert reverse["rows"][2]["value"] == pytest.approx(-.7)
    pair["series"][0]["asset"] = pair["series"][1]["asset"]
    assert spread(factor, pair, name=name, code=2)["status"] == "blocked"


@pytest.mark.parametrize("op,unit,first", [
    ("cs_rank", "ratio", [5/6, 1/3, 5/6]),
    ("cs_zscore", "score", [.7071067811865475, -1.414213562373095, .7071067811865475]),
])
def test_cross_section_preserves_input_order_ties_and_the_complete_clock(factor, pair, op, unit, first):
    pair["series"].append({**pair["series"][0], "asset": "C-ETF"})
    args = ("align", "--mode", "union", "--operator", op, "--sample")
    assert factor(*args, json.dumps(pair), code=2)["status"] == "blocked"  # unlike close units
    pair["series"][1]["field"] = "etf_close"
    pair["series"][1]["observations"][1]["raw"] = 12
    pair["series"][0]["observations"].pop()
    report = factor(*args, json.dumps(pair))
    row = report["rows"][0]["outputs"]
    assert [r["asset"] for r in row] == ["Z-ETF", "A-STOCK", "C-ETF"]
    assert all(r["unit"] == unit for r in row)
    assert [r["value"] for r in row] == pytest.approx(first)
    if op == "cs_zscore":
        assert all(r["reason"] == "zero_denominator" for r in report["rows"][1]["outputs"])
    assert len(report["rows"]) == 4
    assert all(r["reason"] == "no_visible_observation" for r in report["rows"][-1]["outputs"])


def test_cross_section_rejects_misaligned_bases_and_nondecision_clocks(factor, pair):
    pair["series"][1]["field"] = "etf_close"
    first = pair["series"][0]["observations"][0]
    first["pit_adjusted"] = {"effective_at": first["economic_at"],
                             "available_at": first["available_at"], "value": 1}
    args = ("align", "--operator", "cs_rank", "--sample", json.dumps(pair))
    mixed = factor(*args, "--mode", "union")["rows"][0]
    assert all(r["reason"] == "mixed_price_basis" and r["value"] is None for r in mixed["outputs"])
    for flags in (("--mode", "intersection"), ("--mode", "union", "--purpose", "label"),
                  ("--mode", "asof", "--max-age-seconds", "99999"), ("--mode", "union", "--shape", "Pair")):
        assert factor(*args, *flags, code=2)["status"] == "blocked"


def test_pair_pins_and_zero_denominator_do_not_switch_declared_basis(factor, pair):
    factor_spec = factor("resolve", "--factor", "etf_stock_spread")
    plan = factor("expression", "--factor", "etf_stock_spread", "--version", factor_spec["version"])
    assert plan["status"] == "planned" and plan["plan"]["history"] == 3
    first = pair["series"][1]["observations"][0]
    first["raw"] = 0
    first["pit_adjusted"] = {"effective_at": first["economic_at"],
                             "available_at": first["available_at"], "value": 1}
    report = spread(factor, pair)
    assert report["rows"][2]["reason"] == "zero_denominator"
    assert report["basis"] == "raw"
    assert report["plan"] == plan["plan"]
    pair["series"].pop()
    assert spread(factor, pair, code=2)["status"] == "blocked"
