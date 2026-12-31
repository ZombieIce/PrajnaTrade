from prajna.engine import initial, step


def test_payment_close_cannot_fund_open():
    state = initial("1000", precision="exact", lot=100, fee_rate=0)
    state = step(state, "2026-01-05", "close", {"A": 10}, {"A": "1"})
    state = step(state, "2026-01-06", "open", {"A": 10})
    state = step(state, "2026-01-06", "close", {"A": 10}, {"B": "1"},
                 dividends={"A": ("2026-01-07", "2026-01-07", "1", "close")})
    state = step(state, "2026-01-07", "open", {"A": 10, "B": 11})
    assert not state["positions"] and state["cash"] == "1000" and state["nav"] == "1100"
    assert state["remaining"] == {"B": 100}
    state = step(state, "2026-01-07", "close", {"B": 11}, retry=True)
    assert state["cash"] == "1100" and not state["receivables"]
    state = step(state, "2026-01-08", "open", {"B": 11})
    assert state["positions"] == {"B": 100}


def test_split_while_suspended_preserves_economic_value_and_fifo():
    state = initial("1000", precision="exact", lot=100, fee_rate=0)
    state = step(state, "2026-01-05", "close", {"A": 10}, {"A": "1"})
    state = step(state, "2026-01-06", "open", {"A": 10})
    state = step(state, "2026-01-06", "close", {"A": 10})
    state = step(state, "2026-01-07", "open", {}, suspended={"A": "10"}, splits={"A": (2, 1)})
    assert state["positions"] == {"A": 200} and state["nav"] == "1000"
    assert state["lots"] == {"A": [["2026-01-06", 200]]}


def test_opening_exit_sells_post_conversion_quantity():
    state = initial("1000", precision="exact", lot=100, fee_rate=0)
    state = step(state, "2026-01-05", "close", {"A": 10}, {"A": "1"})
    state = step(state, "2026-01-06", "open", {"A": 10})
    state = step(state, "2026-01-06", "close", {"A": 10}, {})
    for n, d, price, units in [(2, 1, 5, 200), (1, 2, 20, 50)]:
        sold = step(state, "2026-01-07", "open", {"A": price}, splits={"A": (n, d)})
        assert sold["fills"][0]["quantity"] == -units
        assert not sold["positions"] and not sold["lots"]


def test_phase_fee_override_keeps_schedule_and_transfer_charge():
    schedule = [dict(effective_from="2025-01-01", fee_rate="0.001", min_commission=0,
                     sell_tax_rate=0, transfer_fee_rate="0.0001")]
    state = step(initial(schedule=schedule), "2026-01-05", "close", {"A": 10}, "A")
    bought = step(state, "2026-01-06", "open", {"A": 10}, fee_rate=0)
    assert bought["fills"][0]["fee"] == "0.10"
    assert bought["rules"]["schedule"] == schedule


def test_three_retries_and_pause_without_completed_leg_drift():
    from prajna.engine import portfolio_step

    state = initial("2000", precision="exact", lot=100, fee_rate=0)
    prices = {"A": 10, "B": 10}
    state = portfolio_step(state, "2026-01-05", "close", prices, {"A": ".5", "B": ".5"}, {})
    for day in ("2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"):
        state = portfolio_step(state, day, "open", {"A": 11 if state["positions"] else 10}, None, {"B": 10})
        assert state["positions"] == {"A": 100}
        state = portfolio_step(state, day, "close", prices, None, {})
    assert state["paused"] and state["retries"] == 3 and not state["pending"]
    state = portfolio_step(state, "2026-01-12", "open", prices, None, {})
    assert not state["fills"] and state["paused"]


def test_equal_thirds_do_not_lose_a_whole_lot():
    from prajna.engine import equal_target

    prices = dict.fromkeys("ABC", 10)
    book = initial("3000", lot=100, precision="exact", fee_rate=0)
    signal = step(book, "2026-01-05", "close", prices, equal_target(prices))
    opened = step(signal, "2026-01-06", "open", prices)
    assert opened["positions"] == dict.fromkeys(prices, 100)


def test_three_accounts_require_completed_construction():
    from prajna.engine import portfolio_step, portfolio_complete

    marks = {"A": 10}
    state = initial("1000", precision="exact", lot=100, fee_rate=0)
    state = portfolio_step(state, "2026-01-30", "close", marks, {"A": 1}, {})
    state = portfolio_step(state, "2026-02-02", "open", {}, None, marks)
    state = portfolio_step(state, "2026-02-02", "close", marks, None, {})
    done = portfolio_step(state, "2026-03-02", "open", marks, None, {})
    assert done["constructed"] == "2026-03-02"
    row = dict(state=done, benchmark=done, buy_hold=done)
    assert portfolio_complete(row)
    assert not portfolio_complete(dict(row, buy_hold=state))
    assert not portfolio_complete(dict(row, benchmark=dict(done, paused=True)))
    assert not portfolio_complete(dict(row, decision={"allocation_error": "invalid_model"}))


def test_fee_inclusive_target_excludes_unfundable_lot_from_shortfall():
    book = initial("2000.50", lot=100, precision="exact", fee_rate="0.0005", budget="notional")
    signal = step(book, "2026-01-05", "close", {"A": 10}, {"A": 1})
    bought = step(signal, "2026-01-06", "open", {"A": 10})
    assert bought["positions"] == {"A": 100} and "remaining" not in bought
    assert bought["orders"]["A"]["requested"] == 100
    signal = step(bought, "2026-01-06", "close", {"A": 10}, {"A": 1})
    held = step(signal, "2026-01-07", "open", {"A": 10})
    assert held["orders"]["A"]["reason"] == "lot_rounding_residual"


def test_halt_at_target_still_requires_attempt():
    book = initial("1000", lot=100, precision="exact", fee_rate=0)
    book = step(book, "2026-01-05", "close", {"A": 10}, {"A": 1})
    book = step(book, "2026-01-06", "open", {"A": 10})
    book = step(book, "2026-01-06", "close", {"A": 10}, {"A": 1})
    halted = step(book, "2026-01-07", "open", {}, suspended={"A": 10})
    assert halted["remaining"] == {"A": 0}


def test_sell_an_exact_lot_without_round_tripping_through_float_notional():
    from math import floor

    assert floor((17100 * 1.917 / 1.917 + 1e-12) / 100) == 170
    book = initial("34200", lot=100, precision="exact", fee_rate=0)
    book = step(book, "2026-01-05", "close", {"A": 1}, {"A": 1})
    book = step(book, "2026-01-06", "open", {"A": 1})
    book = step(book, "2026-01-06", "close", {"A": 1}, {"A": "0.5"})
    sold = step(book, "2026-01-07", "open", {"A": "1.917"})
    assert sold["fills"][0]["quantity"] == -17100
    assert sold["positions"] == {"A": 17100}
