"""Public synthetic factor alignment and shape examples."""

import json

import pytest
from cli_helpers import repo_root


@pytest.fixture
def sample():
    return json.loads((repo_root() / "examples/factor-alignment-synthetic.json").read_text())


def align(factor, sample, *flags, mode="union", code=0):
    return factor("align", "--sample", json.dumps(sample), "--mode", mode, *flags, code=code)


def values(report):
    return [[cell["value"] for cell in row["cells"]] for row in report["rows"]]


def test_asset_axes_keep_input_order_and_never_promote_a_future_quote(factor, sample):
    report = align(factor, sample)
    assert report["scope"] == report["data_kind"] == "synthetic"
    assert report["shape"] == "Asset" and report["assets"] == ["Z", "A"]
    assert values(report) == [[8, None], [12, 5], [None, 7]]
    first, missing = report["rows"][0]["cells"]
    assert first["unit"] == "CNY/unit" and first["asset"] == "Z"
    assert first["economic_at"] == "2026-01-05T07:00:00Z"
    assert first["available_at"] == "2026-01-05T07:30:00Z"
    assert first["lag_seconds"] == 1860
    assert missing["asset"] == "A" and missing["reason"] == "no_visible_observation"
    assert missing["economic_at"] is None
    assert values(align(factor, sample, mode="intersection")) == [[12, 5]]
    sparse = align(factor, sample, mode="independent")
    assert [(r["session"], r["cells"][0]["asset"]) for r in sparse["rows"]] == [
        ("2026-01-05", "Z"), ("2026-01-06", "Z"), ("2026-01-06", "A"), ("2026-01-07", "A"),
    ]
    assert values(sparse) == [[8], [12], [5], [7]]


def test_backward_asof_uses_economic_age_and_only_known_observations(factor, sample):
    bound = ("--max-age-seconds", "88260")  # one day plus 31 minutes, inclusive
    report = align(factor, sample, *bound, mode="asof")
    assert report["max_age_seconds"] == 88260
    assert values(report) == [[8, None], [12, 5], [12, 7], [None, 7]]
    stale, carried = report["rows"][-1]["cells"]
    assert stale["reason"] == "stale" and stale["lag_seconds"] == 174660
    assert carried["lag_seconds"] == 88260 and carried["economic_at"].startswith("2026-01-07")
    delayed = sample["series"][0]["observations"][1]
    delayed["available_at"] = "2026-01-06T07:31:00.000001Z"
    assert values(align(factor, sample, *bound, mode="asof")) == [[8, None], [8, 5], [12, 7], [None, 7]]
    assert values(align(factor, sample)) == [[8, None], [None, 5], [None, 7]]
    sample["series"][0]["observations"][0]["available_at"] = "2026-01-07T07:29:00Z"
    assert values(align(factor, sample, *bound, mode="asof")) == [[None, None], [None, 5], [12, 7], [None, 7]]
    for mode, flags in (("asof", ()), ("asof", ("--max-age-seconds", "-1")), ("union", bound), ("nearest", ())):
        assert align(factor, sample, *flags, mode=mode, code=2)["status"] == "blocked"


def test_adjusted_inputs_require_effect_and_publication_and_never_relabel_review_as_decision(factor, sample):
    first = sample["series"][0]["observations"][0]
    evidence = {"effective_at": first["economic_at"], "available_at": first["available_at"], "value": 9}
    first["pit_adjusted"] = {**evidence, "available_at": "2026-01-05T15:31:01+08:00"}
    first["total_return"] = {**evidence, "value": .25}
    first["retrospective"] = {**evidence, "value": 10}
    bound = ("--max-age-seconds", "88260")
    sample["series"][0]["observations"].pop()
    auto = align(factor, sample, *bound, mode="asof")
    a, b = (row["cells"][0] for row in auto["rows"][:2])
    assert (a["value"], a["basis"]) == (8, "raw")
    assert (b["value"], b["basis"]) == (9, "pit_adjusted")
    assert b["basis_available_at"] == "2026-01-05T15:31:01+08:00"
    explicit = align(factor, sample, "--basis", "pit_adjusted")["rows"][0]["cells"][0]
    assert explicit["value"] is None and explicit["reason"] == "missing_basis_evidence"
    assert explicit["basis_available_at"] is None
    first["pit_adjusted"] = {**evidence, "effective_at": "2026-01-06T07:00:00Z"}
    assert values(align(factor, sample))[0][0] == 8
    total = align(factor, sample, "--basis", "total_return")
    assert values(total) == [[.25, None], [None, None], [None, None]]
    assert total["rows"][0]["cells"][0]["unit"] == "ratio"
    review = ("--basis", "retrospective")
    assert align(factor, sample, *review, code=2)["status"] == "blocked"
    for purpose in ("label", "review"):
        result = align(factor, sample, *review, "--purpose", purpose)
        assert result["purpose"] == purpose and values(result)[0][0] == 10
        assert result["decision_input"] is False


def test_joint_outputs_preserve_left_right_and_matrix_axes_and_missing_values(factor, sample):
    pair = align(factor, sample, "--shape", "Pair")
    assert pair["shape"] == "Pair"
    assert pair["rows"][1]["output"] == {
        "left": "Z", "right": "A", "value": 7, "unit": "CNY/unit", "reason": None,
    }
    market = align(factor, sample, "--shape", "Market")
    assert [r["output"]["value"] for r in market["rows"]] == [None, 8.5, None]
    assert market["rows"][0]["output"]["reason"] == "no_visible_observation"
    matrix = align(factor, sample, "--shape", "Matrix")
    shared = matrix["rows"][1]["output"]
    assert shared["row_ids"] == shared["column_ids"] == ["Z", "A"]
    assert shared["values"] == [[0, 7], [-7, 0]]
    first = matrix["rows"][0]["output"]
    assert first["values"] == [[0, None], [None, None]]
    assert first["reasons"][0][1] == "no_visible_observation"
    assert align(factor, sample, "--shape", "Pair", mode="independent", code=2)["status"] == "blocked"
    sample["series"][1]["field"] = "close"
    mixed = align(factor, sample, "--shape", "Pair")["rows"][1]["output"]
    assert mixed["reason"] == "incompatible_units" and mixed["value"] is None


def test_axis_does_not_depend_on_invisible_events_and_rejects_ambiguous_clocks(factor, sample):
    sample["decisions"] = sample["decisions"][:1]
    report = align(factor, sample)
    source = sample["series"][0]["observations"][0]
    sample["series"][0]["observations"].pop()
    sample["series"][1]["observations"] = []
    assert align(factor, sample) == report
    sample["series"][1]["observations"] = [{**source, "available_at": "2026-01-05T07:32:00Z"}]
    assert align(factor, sample) == report
    invalid = [
        {"scope": "real"}, {"label": 1}, {"series": []}, {"series": None},
        {"series": sample["series"] * 2}, {"decisions": ["2026-01-05T15:31:00"]},
        {"decisions": ["2026-01-05T07:31:00Z", "2026-01-05T15:32:00+08:00"]},
        {"decisions": ["2026-01-06T15:00:00+08:00", "2026-01-05T15:00:00+08:00"]},
        {"decisions": []}, {"decisions": None},
    ]
    for bad in invalid:
        assert align(factor, {**sample, **bad}, code=2)["status"] == "blocked"
    s = sample["series"][0]
    for bad in (
        {"asset": " "}, {"field": "adjusted_close"}, {"observations": [source, source]}, {"observations": None},
        *({"observations": [{**source, **bad}]} for bad in [
            {"raw": True}, {"raw": float("nan")}, {"available_at": "2026-01-05T06:59:00Z"},
            {"economic_at": "2026-01-05T06:59:00Z"}, {"available_at": "2026-01-05T07:30:00"},
            {"total_return": {"value": .25}}, {"label": 100}, {"role": "carried_valuation"},
        ]),
    ):
        assert align(factor, {**sample, "series": [{**s, **bad}]}, code=2)["status"] == "blocked"


def test_adjustment_visibility_is_not_the_raw_quote_clock_or_a_joint_raw_price(factor, sample):
    quote = sample["series"][0]["observations"][1]
    quote["available_at"] = "2026-01-06T07:10:00Z"
    quote["pit_adjusted"] = {
        "value": 11, "effective_at": "2026-01-06T07:00:00Z", "available_at": "2026-01-06T07:20:00Z",
    }
    report = align(factor, sample, "--shape", "Pair", mode="intersection")
    assert report["status"] == "preview"
    row = report["rows"][0]
    assert row["cells"][0]["usable_at"] == "2026-01-06T15:20:00+08:00"
    assert row["output"]["value"] is None and row["output"]["reason"] == "mixed_price_basis"
    raw = align(factor, sample, "--shape", "Pair", "--basis", "raw", mode="intersection")["rows"][0]
    assert raw["cells"][0]["usable_at"] == "2026-01-06T15:10:00+08:00"
    assert raw["output"]["value"] == 7


def single_quote(decision, raw):
    return {"scope": "synthetic", "decisions": [decision], "series": [
        {"asset": "Z", "field": "etf_close", "observations": [raw]},
    ]}


def test_published_after_the_clock_repeats_is_still_future(factor):
    # Synthetic Shanghai fall-back: the second 01:10 is 40 minutes after the first 01:30.
    first = "1991-09-15T01:30:00+09:00"
    second = "1991-09-15T01:10:00+08:00"
    stamp = "1991-09-14T15:00:00+09:00"
    raw = {"economic_at": stamp, "available_at": second, "raw": 8}
    sample = single_quote(first, raw)
    bound = ("--max-age-seconds", "40200")
    result = align(factor, sample, *bound, mode="asof")
    cell = result["rows"][0]["cells"][0]
    assert cell["reason"] == "no_visible_observation"
    assert cell["available_at"] is cell["value"] is None
    sample["decisions"] = [second]
    visible = align(factor, sample, *bound, mode="asof")["rows"][0]["cells"][0]
    assert (visible["value"], visible["usable_at"], visible["lag_seconds"]) == (8, second, 40200)


@pytest.mark.parametrize("basis", ["pit_adjusted", "total_return"])
@pytest.mark.parametrize("later_clock", ["effective_at", "available_at"])
def test_adjustment_needs_both_instants_across_a_repeated_hour(factor, basis, later_clock):
    first = "1991-09-15T01:30:00+09:00"
    second = "1991-09-15T01:10:00+08:00"
    stamp = "1991-09-14T15:00:00+09:00"
    packet = {"effective_at": first, "available_at": first, "value": 9}
    packet[later_clock] = second
    raw = {"economic_at": stamp, "available_at": stamp, "raw": 8, basis: packet}
    sample = single_quote(first, raw)
    flags = ("--max-age-seconds", "40200", "--basis", basis)
    cell = align(factor, sample, *flags, mode="asof")["rows"][0]["cells"][0]
    assert cell["reason"] == "missing_basis_evidence"
    assert cell["value"] is cell["usable_at"] is cell["basis_available_at"] is cell["basis_effective_at"] is None
    sample["decisions"] = [second]
    visible = align(factor, sample, *flags, mode="asof")["rows"][0]["cells"][0]
    assert (visible["value"], visible["usable_at"]) == (9, second)


@pytest.mark.parametrize(("stamp", "decision", "bound", "seconds", "stale"), [
    ("1991-09-14T15:00:00+09:00", "1991-09-15T15:00:00+08:00", 86400, 90000, True),
    ("1991-04-13T15:00:00+08:00", "1991-04-14T15:00:00+09:00", 82800, 82800, False),
    # Extreme synthetic span: float seconds round the extra microsecond away.
    ("2026-01-05T15:00:00+08:00", "2626-01-05T15:00:00.000001+08:00", 18934128000, 18934128000, True),
])
def test_asof_bound_uses_elapsed_time_not_wall_clock_or_display_precision(factor, stamp, decision, bound, seconds, stale):
    raw = {"economic_at": stamp, "available_at": stamp, "raw": 8}
    sample = single_quote(decision, raw)
    report = align(factor, sample, "--max-age-seconds", str(bound), mode="asof")
    cell = report["rows"][0]["cells"][0]
    assert cell["lag_seconds"] == seconds
    assert (cell["value"], cell["reason"]) == ((None, "stale") if stale else (8, None))
