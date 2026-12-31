from prajna.engine import initial, step


def _signal(weights):
    book = initial("2000", lot=100, precision="exact", fee_rate="0.0005", budget="notional")
    return step(book, "2026-01-05", "close", {}, weights)


def test_halted_leg_has_an_order_record_even_at_zero_delta():
    signal = _signal({"A": "0.5", "B": "0.1"})
    halted = step(signal, "2026-01-06", "open", {}, suspended={"A": 10, "B": 10})
    assert halted["remaining"] == {"A": 100, "B": 0}
    assert halted["orders"] == {
        "A": dict(requested=100, filled=0, reason="suspended"),
        "B": dict(requested=0, filled=0, reason="suspended"),
    }


def test_limit_up_is_retryable_not_a_rounding_residual():
    signal = _signal({"A": "1"})
    blocked = step(signal, "2026-01-06", "open", {"A": 11},
                   price_limits={"A": dict(lower=9, upper=11, evidence="synthetic")})
    assert blocked["orders"]["A"] == dict(requested=100, filled=0, reason="limit_up")
    assert blocked["remaining"] == {"A": 100} and not blocked["fills"]
    retry = step(blocked, "2026-01-06", "close", {"A": 11}, retry=True)
    filled = step(retry, "2026-01-07", "open", {"A": 11})
    assert filled["positions"] == {"A": 100} and "remaining" not in filled


def test_unfundable_leg_does_not_dilute_other_fee_inclusive_budgets():
    signal = _signal({"A": "0.5003", "B": "0.4997"})
    bought = step(signal, "2026-01-06", "open", {"A": 10, "B": "9.994"})
    assert bought["positions"] == {"A": 100} and "remaining" not in bought
    assert bought["orders"] == {
        "A": dict(requested=100, filled=100, reason=None),
        "B": dict(requested=0, filled=0, reason="lot_rounding_residual"),
    }
