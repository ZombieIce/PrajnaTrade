"""A single-target switch waits for the old position to exit."""

import json

import pytest

from prajna.engine import initial, step


@pytest.mark.parametrize(("cash", "free", "final"), [
    ("1100", "99.00", "197.10"),
    ("10000", "8999.00", "9097.10"),
])
def test_suspension_defers_switch_regardless_of_buying_power(cash, free, final):
    order = step(initial(cash), "2026-01-05", "close", {}, "A")
    bought = step(order, "2026-01-06", "open", {"A": 10})
    switch = step(bought, "2026-01-06", "close", {"A": 10, "B": 9}, "B")
    halted = step(switch, "2026-01-07", "open", {"B": 9}, suspended={"A": 10})
    assert halted["positions"] == {"A": 100} and not halted["fills"]
    assert halted["cash"] == free and halted["nav"] == switch["nav"]
    assert halted["pending"] == "B" and halted["remaining"] == {"A": -100, "B": 100}
    late = step(halted, "2026-01-07", "close", {"B": 9}, suspended={"A": 10}, decide=False)
    resumed = step(json.loads(json.dumps(late)), "2026-01-08", "open", {"A": 10, "B": 9})
    assert [(f["symbol"], f["quantity"]) for f in resumed["fills"]] == [("A", -100), ("B", 100)]
    assert resumed["positions"] == {"B": 100} and resumed["cash"] == final
    assert "remaining" not in resumed and resumed["pending"] is None


def test_partial_exit_is_preserved_before_retrying_switch():
    order = step(initial("1100"), "2026-01-05", "close", {}, "A")
    bought = step(order, "2026-01-06", "open", {"A": 10})
    switch = step(bought, "2026-01-06", "close", {"A": 10}, "B")
    partial = step(switch, "2026-01-07", "open", {"A": 10, "B": 9}, fill_limits={"A": 40})
    assert partial["positions"] == {"A": 60} and partial["cash"] == "498.60"
    assert partial["remaining"] == {"A": -60, "B": 100}
    retry = step(partial, "2026-01-07", "close", {"A": 10}, retry=True)
    full = step(retry, "2026-01-08", "open", {"A": 10, "B": 9})
    assert [f["quantity"] for f in full["fills"]] == [-60, 100]
    assert full["positions"] == {"B": 100} and full["cash"] == "197.10"
