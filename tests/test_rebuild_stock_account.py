from decimal import Decimal

from prajna import app, decision, engine


def test_stock_first_close_fractional_benchmark_and_terminal_signal():
    assert decision.stock_target({"A": -1}, "A") == {}
    assert decision.stock_target({"A": 0}, "A") == {}
    assert decision.stock_target({"B": .1}, "B") == {"B": "1"}
    first = engine.index_value(None, {"A": 3, "B": 7}, "100000")
    later = engine.index_value(first, {"A": 6, "B": 7}, "100000")
    assert Decimal(later["nav"]) == 150000


def test_open_stop_reads_no_future_and_resume_never_reopens_old_fills(monkeypatch):
    import sqlite3
    from contextlib import closing

    import pyarrow as pa

    from prajna import stock_window

    days = ["2025-01-0" + str(i) for i in range(1, 6)]
    grant = dict(calendar=days, symbols=["A"], period=2)
    seen = []

    def read(root, window, *, days, symbols, fields, before_read):
        before_read(None)
        seen.append((days, fields))
        return pa.Table.from_pylist([dict(symbol=s, session=d, **dict.fromkeys(fields, 100))
                                     for s in symbols for d in days])

    monkeypatch.setattr(stock_window, "read_window", read)
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("ATTACH ':memory:' AS owner; CREATE TABLE owner.usage(mode,symbol,day,fields)")
        db.executemany("INSERT INTO owner.usage VALUES ('discovery','A',?,3)", [(day,) for day in days])
        app._stock_panel(None, {}, grant, db, lambda: True, 0, 1)
        assert seen == [(days[2:3], ("open_e4",))]
        seen.clear()
        app._stock_panel(None, {}, grant, db, lambda: True, 1, 3)
        assert seen == [(days[:3], ("close_e4",)), (days[3:4], ("open_e4",))]


def test_admitted_stock_volume_is_not_a_strategy_input(monkeypatch):
    import sqlite3
    from contextlib import closing

    import pyarrow as pa

    from prajna import stock_window

    days = ["2025-01-02", "2025-01-03", "2025-01-06"]
    selected = []

    def read(root, window, *, days, symbols, fields, before_read):
        selected.append(fields)
        return pa.Table.from_pylist([dict(symbol=s, session=d, **dict.fromkeys(fields, 100))
                                     for s in symbols for d in days])

    monkeypatch.setattr(stock_window, "read_window", read)
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("ATTACH ':memory:' AS owner; CREATE TABLE owner.usage(mode,symbol,day,fields)")
        db.executemany("INSERT INTO owner.usage VALUES ('discovery','A',?,3)", [(day,) for day in days])
        app._stock_panel(None, {}, dict(calendar=days, symbols=["A"], period=1), db, lambda: True, 0, 4)
    assert selected == [("close_e4",), ("open_e4", "close_e4")]
