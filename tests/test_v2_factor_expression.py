"""Synthetic expression plans and previews at the prajna-factor seam."""

import json

import pytest


def sample(close, **other):
    return json.dumps({
        "scope": "synthetic",
        "sessions": [f"2026-01-{i+1:02d}" for i in range(len(close))],
        "fields": {"close": close, **other},
    })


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
