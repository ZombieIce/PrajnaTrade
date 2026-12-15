"""One synthetic ETF/Mainboard clock for the three #255 factor families."""

import json

import pytest
from cli_helpers import repo_root


@pytest.fixture
def market():
    return json.loads((repo_root() / "examples/factor-market-clock-synthetic.json").read_text())


def test_raw_alignment_keeps_the_deadline_but_hides_the_late_close(factor, market):
    args = ("align", "--mode", "union", "--basis", "raw", "--sample")
    report = factor(*args, json.dumps(market))
    assert report["data_kind"] == report["scope"] == "synthetic"
    assert report["decision_input"] is False
    assert report["assets"] == ["Z-ETF", "A-MAIN"]
    assert [r["decision_at"] for r in report["rows"]] == market["decisions"]
    assert [[c["value"] for c in r["cells"]] for r in report["rows"]] == [
        [8, 4], [12, 5], [9, 4], [18, None], [18, 8], [9, 12], [9, 6],
    ]
    timely, late = report["rows"][3]["cells"]
    assert (timely["unit"], late["unit"]) == ("CNY/unit", "CNY/share")
    assert timely["usable_at"] == "2026-01-08T15:31:00+08:00"
    assert late["reason"] == "no_visible_observation"
    assert late["economic_at"] is late["available_at"] is late["usable_at"] is None
    late_quote = market["series"][1]["observations"][3]
    late_quote["raw"] = 999
    assert factor(*args, json.dumps(market)) == report
    late_quote["available_at"] = "2026-01-08T15:31:00+08:00"
    on_time = factor(*args, json.dumps(market))
    assert on_time["rows"][3]["cells"][1]["value"] == 999


@pytest.mark.parametrize("side,prefix,weights,dispersion,weighted", [
    # ETF returns: +1/2, -1/4, +1, 0, -1/2, 0. Two zero weights do not imply zero return.
    (0, "etf_", [99, 3, 1, 0, 0, 2, 2],
     [.375, .625, .5, .25, .25], [.3125, -.25, None, -.5, -.25]),
    # Stock: +1/4, -1/5, gap, gap, +1/2, -1/2. A missing close masks three windows.
    (1, "", [99, 1, 3, 0, 0, 3, 1],
     [.225, None, None, None, .5], [-.0875, None, None, None, .25]),
])
def test_two_return_windows_use_only_visible_closes(factor, market, side, prefix, weights,
                                                    dispersion, weighted):
    aligned = factor("align", "--mode", "union", "--basis", "raw", "--sample", json.dumps(market))
    cells = [row["cells"][side] for row in aligned["rows"]]
    sessions = [row["session"] for row in aligned["rows"]]
    for family, expected in (("volatility", dispersion), ("price_volume", weighted)):
        fields = {prefix + "close": [cell["value"] for cell in cells]}
        sample = {"scope": "synthetic", "sessions": sessions, "fields": fields}
        if family == "price_volume":
            fields[prefix + "volume"] = weights
        args = ("expression", "--scope", "builtin", "--factor", prefix + family,
                "--parameters", '{"days":2}', "--sample")
        report = factor(*args, json.dumps(sample))
        assert report["scope"] == report["data_kind"] == "synthetic"
        assert report["plan"]["history"] == 3
        definition = report["resolution"]["definition"]
        assert definition["output"]["unit"] == "ratio"
        assert definition["inputs"][prefix + "close"]["unit"] == cells[0]["unit"]
        rows = report["rows"]
        assert [r["session"] for r in rows] == sessions
        assert [r["value"] for r in rows] == pytest.approx([None, None, *expected])
        reasons = [None] * 5
        if side == 1:
            reasons[1:4] = ["missing_input:close"] * 3
        elif family == "price_volume":
            reasons[2] = "zero_denominator"
        assert [r["reason"] for r in rows] == ["warmup", "warmup", *reasons]
        if family == "price_volume":
            assert definition["inputs"][prefix + "volume"]["unit"] == ("units" if prefix else "shares")
            fields["volume" if prefix else "etf_volume"] = fields.pop(prefix + "volume")
            assert factor(*args, json.dumps(sample), code=2)["status"] == "blocked"


def test_pair_lags_keep_the_frozen_clock_and_ordered_identity(factor, market):
    def preview(lag, name="etf_stock_spread", code=0):
        return factor("expression", "--scope", "builtin", "--factor", name,
                      "--parameters", json.dumps({"lag_days": lag}),
                      "--sample", json.dumps(market), code=code)

    expected = {
        0: [None, .25, -.05, None, None, -1, .5],
        1: [None, None, -.5, 1.2, None, None, -.5],
        2: [None, None, None, .75, .2, None, None],
    }
    reports = {lag: preview(lag) for lag in expected}
    sessions = [d[:10] for d in market["decisions"]]
    for lag, report in reports.items():
        assert report["decision_input"] is False
        assert report["scope"] == report["data_kind"] == "synthetic"
        assert report["assets"] == ["Z-ETF", "A-MAIN"]
        assert report["plan"]["history"] == lag + 2
        rows = report["rows"]
        assert [r["session"] for r in rows] == sessions
        assert [r["right_session"] for r in rows] == [None] * lag + sessions[:len(rows) - lag]
        assert [r["value"] for r in rows] == pytest.approx(expected[lag])
        assert [r["reason"] for r in rows] == [
            "warmup" if i <= lag else "no_visible_observation" if value is None else None
            for i, value in enumerate(expected[lag])
        ]
    assert len({r["pair_id"] for r in reports.values()}) == 1
    assert len({r["resolution"]["calculation_id"] for r in reports.values()}) == 3
    market["series"][1]["observations"][3]["raw"] = 999
    for lag, report in reports.items():
        assert preview(lag) == report
    # Extending the clock past the weekend must not revise earlier decisions.
    decisions = market["decisions"]
    market["decisions"] = decisions[:5]
    assert preview(1)["rows"] == reports[1]["rows"][:5]
    market["decisions"] = decisions
    market["series"].reverse()
    assert preview(1, code=2)["status"] == "blocked"
    inverse = preview(1, "stock_etf_spread")
    assert inverse["pair_id"] != reports[1]["pair_id"]
    # Reversal moves the lag onto the ETF. Jan 13: -1/2 - (-1/2) = 0, not +1/2.
    assert [r["value"] for r in inverse["rows"]] == pytest.approx(
        [None, None, -.7, None, None, .5, 0]
    )
    assert inverse["rows"][-1]["reason"] is None
