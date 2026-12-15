"""Synthetic expression plans and previews at the prajna-factor seam."""

import json

import pytest
from factor_helpers import sample


def test_builtin_uses_bound_window_and_explicit_historical_version(factor):
    resolved = factor("resolve", "--factor", "momentum", "--parameters", '{"days":2}')
    args = ("expression", "--factor", "momentum", "--version", resolved["version"], "--parameters", '{"days":2}')
    plan = factor(*args)
    assert plan["status"] == "planned" and plan["resolution"] == resolved
    assert plan["plan"]["history"] == 3
    assert [node["window"] for node in plan["plan"]["nodes"] if node["op"] == "lag"] == [2]
    result = factor(*args, "--sample", sample([2, 8, 3, 2]))
    assert result["plan"] == plan["plan"]
    assert result["scope"] == result["data_kind"] == "synthetic"
    assert [r["value"] for r in result["rows"]] == [None, None, .5, -.75]
    assert [r["reason"] for r in result["rows"]] == ["warmup", "warmup", None, None]


def test_preview_requires_exact_typed_inputs_on_closed_synthetic_axis(factor):
    good = json.loads(sample([2, 3]))
    for changes in (
        {"scope": "real"}, {"validation": []}, {"fields": {}}, {"fields": []},
        {"fields": {"close": [2, 3], "label": [0, 1]}},
        {"sessions": ["2026-01-01"] * 2}, {"sessions": ["2026-01-02", "2026-01-01"]},
        {"sessions": ["bad", "worse"]}, {"sessions": []}, {"sessions": None},
        *({"fields": {"close": values}} for values in ([1], True, [2, True], [2, "3"], [float("nan"), 1])),
    ):
        invalid = json.dumps({**good, **changes})
        assert factor("expression", "--factor", "momentum", "--sample", invalid, code=2)["status"] == "blocked"


def declare(factor, formula, *, name="test", **overrides):
    original = factor("resolve", "--factor", "momentum")["definition"]
    spec = dict(original, formula=formula, **overrides)
    return factor("register", "--factor", name, "--definition", json.dumps(spec))


def test_nested_windows_boolean_condition_and_reused_intermediate(factor):
    avg = "rolling_mean(lag(close, days), 2)"
    formula = f"where(close > {avg} and not st, (close - {avg}) / {avg}, 0)"
    inputs = {"close": {"type": "number", "unit": "CNY/share"}, "st": {"type": "boolean", "unit": "flag"}}
    declare(factor, formula, inputs=inputs)
    args = ("expression", "--factor", "test", "--parameters", '{"days":1}', "--sample")
    result = factor(*args, sample([2, 4, 6, 10, 8], st=[False, False, False, True, False]))
    assert result["plan"]["history"] == 3
    assert sum(n["op"] == "rolling_mean" for n in result["plan"]["nodes"]) == 1
    assert [r["value"] for r in result["rows"]] == [None, None, 1, 0, 0]
    assert factor(*args, sample([2, 4, 6], st=[False]*3))["rows"] == result["rows"][:3]


@pytest.mark.parametrize("formula,overrides", [
    ("close + st", {}), ("rolling_mean(st, 2)", {}), ("not close", {}),
    ("close and st", {}), ("where(close, 1, 0)", {}), ("where(st, close, st)", {}),
    ("close > volume", {}), ("close + volume", {}), ("close / volume", {}),
    ("close", {}), ("st", {}), ("close / close", {"output": {"shape": "Asset", "type": "integer", "unit": "ratio"}}),
    ("close > 0", {}), ("close == True", {}), ("lag(st, 1) > 0", {}),
    ("lag(close, days) / close", {"history": 20}),
    ("close / lag(close, days)", {"parameters": {"days": {"type": "number", "default": 2}}}),
])
def test_incompatible_type_unit_or_declared_history_blocked_at_plan(factor, formula, overrides):
    inputs = {"close": {"type": "number", "unit": "CNY/share"}, "st": {"type": "boolean", "unit": "flag"},
              "volume": {"type": "number", "unit": "shares"}}
    declare(factor, formula, inputs=inputs, **overrides)
    assert factor("expression", "--factor", "test", code=2)["status"] == "blocked"


def test_boolean_output_and_scalar_parameter(factor):
    params = {"threshold": {"type": "number", "default": 3}}
    declare(factor, "lag(close, 1) >= threshold or close == 0", parameters=params,
            output={"shape": "Asset", "type": "boolean", "unit": "flag"})
    result = factor("expression", "--factor", "test", "--sample", sample([2, 3, 1, 0]))
    assert [r["value"] for r in result["rows"]] == [None, False, True, True]


@pytest.mark.parametrize("formula", [
    "future / close", "adjusted_close / close", "lag(close, -1) / close",
    "lead(close, 1) / close", "close[-1] / close", "lag(close, 0) / close",
    "lag(close, True) / close", "lag(close, 1.0) / close", "lag(close, close) / close",
    "lag(close, days - 1) / close", "rolling_mean(close, 0) / close",
    "rolling_mean(close, 3, center=True) / close", "abs(close.__class__) / close",
    "close / __import__('sys')", "(lambda: close)() / close", "1e999 * close / close",
    "close / close + 0" + " + 0"*200,
    "where(True, close / close, lag(close, -1))", "close / close # ignored",
])
def test_no_dynamic_code_future_shift_unknown_reference_or_unbounded_tree(factor, formula):
    declare(factor, formula)
    assert factor("expression", "--factor", "test", code=2)["status"] == "blocked"


@pytest.mark.parametrize("overrides", [
    {"kind": "python", "history": 21}, {"timing": "open"}, {"price_basis": "retrospective"},
    {"quality": "reject_missing"}, {"output": {"shape": "Pair", "type": "number", "unit": "ratio"}},
    {"dependencies": {"upstream": {"base": "1"*64}, "compute": {"expression": "1"}}},
    {"dependencies": {"upstream": {}, "compute": {"expression": "2"}}},
    {"inputs": {"adjusted_close": {"type": "number", "unit": "CNY/share"}}},
    {"inputs": {"pit_adjusted_close": {"type": "number", "unit": "CNY/share"}}},
    {"parameters": {"volume": {"type": "integer", "default": 1}}},
])
def test_unsupported_semantics_are_not_silently_substituted(factor, overrides):
    field = next(iter(overrides.get("inputs", {"close": {}})))
    declare(factor, f"{field} / {field}", **overrides)
    assert factor("expression", "--factor", "test", code=2)["status"] == "blocked"


def test_rejects_negative_bound_lag_even_when_declaration_allows_it(factor):
    declare(factor, "lag(close, days) / close", parameters={"days": {"type": "integer", "default": 1}})
    factor("expression", "--factor", "test", "--parameters", '{"days":-1}', code=2)


def test_row_reasons_zero_division_missing_nonfinite_and_lag_of_gap(factor):
    result = factor("expression", "--factor", "momentum", "--parameters", '{"days":1}',
                    "--sample", sample([0, 1, None, 1e-200, 1e200, 1e200]))
    assert [(r["value"], r["reason"]) for r in result["rows"]] == [
        (None, "warmup"), (None, "zero_denominator"), (None, "missing_input:close"),
        (None, "missing_input:close"), (None, "non_finite"), (0, None),
    ]


def test_null_in_full_window_is_not_skipped_or_forward_filled(factor):
    declare(factor, "close / rolling_mean(close, 2)")
    rows = factor("expression", "--factor", "test", "--sample", sample([1, None, 2, 6]))["rows"]
    assert [r["reason"] for r in rows] == ["warmup", "missing_input:close", "missing_input:close", None]
    assert rows[-1]["value"] == 1.5


@pytest.mark.parametrize("formula,expected", [
    ("abs(-close) * 2 + 1", [5, 9, 13]),
    ("rolling_sum(close, 2)", [None, 6, 10]),
    ("rolling_min(close, 2)", [None, 2, 4]),
    ("rolling_max(close, 2)", [None, 4, 6]),
    ("rolling_std(close, 2)", [None, 1, 1]),
    ("where(close < 4 or (close <= 6 and close != 4), +close, -1)", [2, -1, 6]),
])
def test_single_asset_arithmetic_and_trailing_endpoints(factor, formula, expected):
    declare(factor, formula, output={"shape": "Asset", "type": "number", "unit": "CNY/share"})
    rows = factor("expression", "--factor", "test", "--sample", sample([2, 4, 6]))["rows"]
    assert [r["value"] for r in rows] == expected


def test_reject_unit_product_not_representable_in_catalog(factor):
    declare(factor, "close * close", output={"shape": "Asset", "type": "number", "unit": "CNY/share"})
    factor("expression", "--factor", "test", code=2)


def test_serialized_example_exact_version_replay_after_upgrade(factor):
    from cli_helpers import repo_root

    examples = repo_root() / "examples"
    first = (examples / "factor-expression-synthetic.json").read_text()
    fixture = (examples / "factor-sample-synthetic.json").read_text()
    name = ("--factor", "demo")
    registration = factor("register", *name, "--definition", first)
    args = ("expression", *name, "--version", registration["version"], "--sample", fixture)
    preview = factor(*args)
    assert [row["value"] for row in preview["rows"]] == [None, None, 1, 0]
    factor("upgrade", *name, "--previous", registration["version"], "--definition",
           first.replace("lag(close, days)", "lag(close, 2)"))
    assert factor(*args) == preview
    assert factor("expression", *name, "--sample", fixture)["plan"]["history"] == 4


def test_expression_consumer_rechecks_pin_before_preview(factor):
    from prajna_core.factor.expression import expression_preview

    resolved = factor("resolve", "--factor", "momentum")
    pinned = factor("expression", "--factor", "momentum")
    assert expression_preview(resolved) == pinned
    for changed in ({"parameters": {"days": 1}}, {"calculation_id": "0"*64}, {"version": "0"*64}):
        with pytest.raises(ValueError):
            expression_preview({**resolved, **changed})


def composite(factor, name, formula, **parents):
    return declare(factor, formula, name=name, inputs={}, parameters={},
                   dependencies={"compute": {"expression": "1"},
                                 "upstream": {k: v["version"] for k, v in parents.items()}})


def test_composite_shares_pinned_inputs_and_adds_rolling_and_lag_history(factor):
    daily = declare(factor, "close / lag(close, 1) - 1", name="daily")
    mean = composite(factor, "avg", "rolling_mean(daily, 2)", daily=daily)
    composite(factor, "signal", "lag(avg, 1) + daily", avg=mean, daily=daily)
    result = factor("expression", "--factor", "signal", "--sample", sample([2, 4, 2, 6, 9]))
    assert [r["value"] for r in result["rows"]] == [None, None, None, 2.25, 1.25]
    assert result["plan"]["history"] == 4
    assert sum(n["op"] == "field" for n in result["plan"]["nodes"]) == 1
    assert sum(n["op"] == "div" for n in result["plan"]["nodes"]) == 1
    assert [x["version"] for x in result["plan"]["upstream"]] == [daily["version"], mean["version"]]
    assert result["scope"] == result["data_kind"] == "synthetic"


@pytest.mark.parametrize("whole,floating", [("early", "late"), ("late", "early")])
def test_composite_reuses_only_identical_numeric_bindings_in_either_alias_order(factor, whole, floating):
    # 2**53 + 1 is exact for integers, but rounds back to 2**53 in binary64.
    formula = "(9007199254740992 + k - 9007199254740992) * (close / close)"
    bindings = {}
    for name, alias, value in (("whole", whole, 1), ("floating", floating, 1.0)):
        bindings[alias] = declare(factor, formula, name=name, parameters={"k": {"type": "number", "default": value}})
        factor("alias", "--factor", name, "--alias", alias)
    factor("alias", "--factor", "whole", "--alias", "twin")
    composite(factor, "spread", f"{whole} - {floating} + twin", twin=bindings[whole], **bindings)
    result = factor("expression", "--factor", "spread", "--sample", sample([2]))
    assert result["rows"][0]["value"] == 2
    entries = {node["symbol"]: node for node in result["plan"]["upstream"]}
    for key in ("calculation_id", "root"):
        assert entries["twin"][key] == entries[whole][key] != entries[floating][key]


def test_composite_field_mapping_and_parameters_do_not_alias_across_inputs(factor):
    price = {"type": "number", "unit": "CNY/share"}
    first = declare(factor, "close / lag(close, days)", name="first",
                    parameters={"days": {"type": "integer", "default": 1}})
    second = declare(factor, "open / lag(open, days)", name="second", inputs={"open": price},
                     parameters={"days": {"type": "integer", "default": 1}})
    later = declare(factor, "close / lag(close, days)", name="later",
                    parameters={"days": {"type": "integer", "default": 2}})
    composite(factor, "combined", "first - second + later", first=first, second=second, later=later)
    args = ("expression", "--factor", "combined", "--sample")
    result = factor(*args, sample([1, 2, 8], open=[1, 3, 6]))
    assert [r["value"] for r in result["rows"]] == [None, None, 10]
    assert len({n["root"] for n in result["plan"]["upstream"]}) == 3
    assert factor(*args, sample([1, 2, 8], open=[1, 3, 9]))["rows"][-1]["value"] == 9
    masked = sample([1, 2, 8], open=[1, 3, 6], quote_status=["observed", "suspended", "observed"])
    assert factor(*args, masked)["rows"][-1]["reason"] == "suspended"
    factor(*args, sample([1, 2, 8]), code=2)
    factor(*args, sample([1, 2, 8], open=[1, 3, 9], label=[1, 2, 3]), code=2)


@pytest.mark.parametrize("formula,overrides", [
    ("where(False, lag(close, -1), close) / close", {}),
    ("close / lag(close, 1)", {"history": 1}),
    ("close / missing", {}),
    ("close / close", {"quality": "skip"}),
    ("close / close", {"price_basis": "retrospective"}),
    ("close / close", {"timing": "future"}),
    ("close / close", {"kind": "python", "history": 1}),
    ("close / close", {"output": {"shape": "Asset", "type": "boolean", "unit": "flag"}}),
    ("close > 0", {"output": {"shape": "Asset", "type": "boolean", "unit": "flag"}}),
])
def test_composite_checks_every_reachable_declaration_even_in_an_inactive_branch(factor, formula, overrides):
    child = declare(factor, formula, name="child", **overrides)
    composite(factor, "signal", "where(False, child + 1, 0)", child=child)
    factor("expression", "--factor", "signal", code=2)


def test_expression_replays_study_pins_without_following_a_replacement_or_an_archive(factor):
    from prajna_core.factor.expression import expression_preview

    daily = declare(factor, "close / lag(close, 1)", name="daily")
    composite(factor, "combo", "daily + 1", daily=daily)
    args = ("expression", "--factor", "combo", "--sample", sample([1, 2, 4]))
    pinned = factor("start", "--factor", "combo")
    before = factor(*args)
    assert before["rows"][-1]["value"] == 3
    factor("upgrade", "--factor", "daily", "--previous", daily["version"],
           "--definition", json.dumps(dict(daily["definition"], formula="lag(close, 1) / close")))
    assert factor(*args) == before
    factor("deprecate", "--factor", "daily", "--version", daily["version"])
    factor("archive", "--factor", "daily", "--version", daily["version"])
    factor(*args, code=2)
    replay = factor("resume", "--study", pinned["study_id"])
    preview = expression_preview(replay["resolution"], json.loads(args[-1]), upstream=replay["upstream"])
    assert preview == before
    for broken in ([], [dict(daily, version="1"*64)], [dict(daily, calculation_id="2"*64)]):
        with pytest.raises(ValueError):
            expression_preview(replay["resolution"], upstream=broken)


def test_composite_reports_exact_union_and_rejects_conflicting_field_specs(factor):
    def ratio(name, kind):
        return declare(factor, "close / lag(close, 1)", name=name,
                       inputs={"close": {"type": kind, "unit": "CNY/share"}})

    numeric = ratio("numeric", "number")
    integer = ratio("integer", "integer")
    composite(factor, "typed", "numeric + 1", numeric=numeric)
    plan = factor("expression", "--factor", "typed")["plan"]
    assert plan["inputs"] == {"close": {"type": "number", "unit": "CNY/share"}}
    composite(factor, "conflict", "numeric + integer", numeric=numeric, integer=integer)
    factor("expression", "--factor", "conflict", code=2)


def test_unbound_back_edge_unused_dependency_and_field_shadow_fail_closed(factor):
    # A back-reference cannot become a recursive latest lookup, even via an alias.
    first = composite(factor, "first", "second", second={"version": "a"*64})
    composite(factor, "second", "first", first=first)
    factor("expression", "--factor", "second", code=2)
    price = declare(factor, "close / close", name="price")
    declare(factor, "close / close", name="unused",
            dependencies={"compute": {"expression": "1"}, "upstream": {"price": price["version"]}})
    factor("expression", "--factor", "unused", code=2)
    factor("alias", "--factor", "price", "--alias", "close")
    composite(factor, "ambiguous", "close", close=price)
    factor("expression", "--factor", "ambiguous", code=2)
