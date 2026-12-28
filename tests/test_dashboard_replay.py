"""Offline public examples. No user strategy, credentials, market or account."""

import json

import pytest

from prajna_core.shadow.dashboard_replay import replay


def test_monthly_pair_has_common_cash_start_distinct_fills_and_same_final_marks():
    example = replay()
    assert json.loads(json.dumps(example, allow_nan=False)) == example
    assert example["data_kind"] == "synthetic"
    assert example["symbols"] == [
        "159980", "159981", "159985", "510360", "510880", "511010",
        "511260", "512100", "513300", "513500", "513520", "518880",
    ]
    assert {s: w for s, w in example["weights"].items() if w} == {
        "510880": .125, "513500": .20, "511010": .30, "518880": .225, "159985": .15,
    }
    assert (example["frequency"], example["band"]) == ("monthly", .1)
    assert [s["date"] for s in example["signals"]] == ["2026-11-02", "2026-12-01"]
    assert not example["pending"]
    curve = example["curve"]
    assert len(curve) == 40
    assert curve[0]["tracking"] == curve[0]["backtest"] == 1_000_000
    assert curve[-1]["date"] == "2026-12-25"
    assert curve[-1]["tracking"] != curve[-1]["backtest"]
    assert example["previous_nav"] == curve[-2]["tracking"]
    for key in ("cash", "positions", "costs", "closes"):
        assert example[key] == curve[-1][key]
    for point in curve:
        marked = sum(q * point["closes"][s] for s, q in point["positions"].items())
        assert point["tracking"] == pytest.approx(point["cash"] + marked, abs=1e-6)
    for series in ("tracking", "backtest"):
        trades = example["trades" if series == "tracking" else "backtest_trades"]
        assert {f["date"] for f in trades} == {"2026-11-03", "2026-12-02"}
        assert {f["side"] for f in trades} == {"买入", "卖出"}
        buys = {f["symbol"]: f for f in trades if f["date"] == "2026-11-03"}
        assert set(buys) == {"510880", "513500", "511010", "518880", "159985"}
        reference = 2.114 if series == "tracking" else 2.108
        assert buys["513500"]["price"] == pytest.approx(reference * 1.0002)
        assert buys["513500"]["quantity"] == (94_600 if series == "tracking" else 94_800)
        if series == "tracking":
            assert curve[1]["costs"]["513500"] == pytest.approx(reference * 1.0002 * 1.0001)
        cash = 1_000_000
        held = dict.fromkeys(example["symbols"], 0)
        for trade in trades:
            quantity = trade["quantity"]
            assert quantity > 0 and quantity % 100 == 0
            signed = quantity if trade["side"] == "买入" else -quantity
            held[trade["symbol"]] += signed
            cash -= signed * trade["price"] + trade["fee"]
            assert trade["fee"] == pytest.approx(quantity * trade["price"] / 10_000)
        assert curve[-1][series] == pytest.approx(
            cash + sum(q * example["closes"][s] for s, q in held.items()), abs=1e-6,
        )


def test_ten_examples_share_prices_and_have_independent_books_and_true_pending_signals():
    rows = [replay(i) for i in range(10)]
    assert len({tuple(row["weights"].values()) for row in rows}) == 10
    assert len({row["curve"][-1]["tracking"] for row in rows}) == 10
    assert [i for i, row in enumerate(rows) if row["positions"]["512100"]] == [8]
    assert [i for i, row in enumerate(rows) if row["pending"]] == [3, 7]
    for row in rows:
        assert row["closes"] == rows[0]["closes"]
        assert sum(row["weights"].values()) == pytest.approx(1)
        assert [s["date"] for s in row["signals"]] == [
            "2026-11-02", "2026-12-25" if row["frequency"] == "band" else "2026-12-01",
        ]
        if not row["pending"]:
            continue
        assert row["frequency"] == "band" and row["signals"][-1]["date"] == "2026-12-25"
        assert row["trades"][-1]["date"] < row["signals"][-1]["date"]
        assert any(
            abs(q * row["closes"][s] / row["curve"][-1]["tracking"] - row["weights"][s]) > row["band"]
            for s, q in row["positions"].items()
        )
        for leg in row["pending"]:
            assert leg["quantity"] > 0 and leg["quantity"] % 100 == 0
            assert leg["side"] in ("买入", "卖出")
    rows[3]["closes"]["513500"] = -1
    assert replay() == rows[0]


def test_sample_index_cannot_be_used_as_an_external_strategy():
    with pytest.raises(ValueError):
        replay(10)
