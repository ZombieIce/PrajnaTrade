import pytest

from prajna.factor import momentum, select


def test_visible_window_and_pool_rerank():
    closes = {"A": [100] * 20 + [103], "B": [100] * 20 + [105]}
    scores = momentum(closes)
    assert scores == pytest.approx({"A": 0.03, "B": 0.05})
    assert list(scores) == ["B", "A"]
    assert select(scores) == "B"
    single = momentum({"A": closes["A"]})
    assert single == {"A": scores["A"]}
    assert select(single) == "A"


def test_decision_uses_visible_prefix_only():
    history = {"A": [80, 100, 103, 1], "B": [90, 100, 105, 200]}

    def decision(end):
        return select(momentum({k: v[:end] for k, v in history.items()}, period=1))

    assert decision(3) == decision(4) == "B"
    history["A"][3] = 500
    assert decision(3) == "B"
    assert decision(4) == "A"


def test_equal_returns_use_symbol_and_select_handles_unordered_scores():
    assert list(momentum({"B": [2, 1], "A": [4, 2]}, 1)) == ["A", "B"]
    assert select({"B": -0.5, "A": -0.5}) == "A"
    assert select({"A": 0, "B": 0.05}) == "B"


@pytest.mark.parametrize("bad", [None, 0, -1, True, float("nan"), float("inf")])
def test_missing_or_invalid_close_inside_window_rejects_entire_pool(bad):
    with pytest.raises(ValueError, match="B"):
        momentum({"A": [1, 2, 3], "B": [1, bad, 3]}, period=2)


def test_incomplete_inputs_rejected():
    with pytest.raises(ValueError, match="A"):
        momentum({"A": [100] * 20})
    with pytest.raises(ValueError):
        momentum({})
    with pytest.raises(ValueError):
        momentum({"A": [100]}, period=0)
    with pytest.raises(ValueError):
        select({})
    with pytest.raises(ValueError):
        select({"A": float("nan")})
