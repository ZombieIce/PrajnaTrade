"""P0. Freeze v2 economics before assessing ADR 0007 on the same base."""
import json
import sys
from datetime import date, datetime

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from rebuild_fixture import STOCK_ACCOUNT
from single_data.test_single_stock_cash import FACT
from test_rebuild_stock_window import control
from test_rebuild_stock_window import sample as sample

from prajna import app, engine, stock_window
from prajna.contracts import TargetAllocationIntent
from prajna.contracts.schema import canonical_json
from prajna.data.daily_lake import DailyLake, Shard
from prajna.data.daily_parquet import SCHEMA, file_digest
from prajna.data.stock_terms import publish
from prajna.decision import decide, settled
from prajna.market.pit import observed_signal_clock, observed_signal_cutoff
from prajna.portfolio import Portfolio


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_stock_named_daily_ledger(tmp_path, sample, monkeypatch, capsys, tmp_path_factory):
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(tmp_path_factory.mktemp("owner")))
    control(tmp_path, data_kind="synthetic")
    symbol, = sample["symbols"]

    def call(operation):
        monkeypatch.setattr(sys, "argv", [
            "prajna-discovery", "--root", str(tmp_path.with_name(tmp_path.name + "-reports")), operation, "three",
            "--stock-workspace", str(tmp_path), "--period", "1", "--strategy", "momentum",
        ])
        app.main()
        return json.loads(capsys.readouterr().out)

    reads = []
    read = stock_window.read_window

    def count_reads(root, window, *, before_read, **scope):
        def count(part):
            reads.append(part)
            return before_read(part)
        return read(root, window, before_read=count, **scope)

    monkeypatch.setattr(stock_window, "read_window", count_reads)
    result = call("run")
    first_reads = len(reads)
    assert first_reads > 0
    assert call("show") == result
    assert len(reads) == first_reads
    actual = [(r["day"], r["phase"], r["scores"], r["target"], r["state"]["fills"],
               r["state"]["positions"], r["state"]["cash"], r["state"]["nav"])
              for r in result["rows"]]
    fill = dict(symbol=symbol, quantity=9900, price="10", fee="49.5000")
    assert actual == [
        ("2025-01-03", "open", {}, None, [], {}, "100000", "100000"),
        ("2025-01-03", "close", {symbol: 100003 / 100002 - 1}, {symbol: "1"}, [], {}, "100000", "100000"),
        ("2025-01-06", "open", {}, None, [fill], {symbol: 9900}, "950.5000", "99950.5000"),
        ("2025-01-06", "close", {}, None, [], {symbol: 9900}, "950.5000", "99956.4400"),
    ]


def test_etf_single_pool_half_weight_daily_feedback():
    days = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
    # Use the existing synthetic, unadjusted quote schema for every session.
    facts = []
    for day, price in zip(days, ["8", "10", "10", "12"], strict=True):
        for field in ("etf_open", "etf_close", "suspended"):
            facts.append(dict(session=day, symbol="A", field=field,
                              value=False if field == "suspended" else price,
                              available_at=day + "T15:01:00+08:00"))
    prices = Portfolio(dict(symbols=["A"], calendar=days, period=1),
                       dict(observations=facts, share_events=[]))
    book = engine.initial("2000", lot=100, precision="exact", fee_rate=0)
    memory = None
    trace = []
    def half(context, state, *, history):
        return TargetAllocationIntent(weights={"A": .5, "CASH": .5}), {"signal": context.signal_date}

    for index, day in enumerate(days[1:]):
        mark = {"A": [10, 10, 12][index]}
        book = engine.portfolio_step(book, day, "open", mark, None, {})
        memory = settled(memory, book)
        fills = book["fills"]
        book = engine.portfolio_step(book, day, "close", mark, None, {})
        target = None
        if day != days[-1]:
            target, memory = decide(prices, index, observed_signal_cutoff(day, observed_signal_clock()),
                                    1, book, half, memory)
            book["pending"] = target
            book.pop("no_decision", None)
        trace.append((memory["strategy_state"]["signal"], target, fills,
                      book["positions"], book["cash"], book["nav"]))
    assert trace == [
        (days[1], {"A": "0.5"}, [], {}, "2000", "2000"),
        (days[2], {"A": "0.5"}, [dict(symbol="A", quantity=100, price="10", fee="0")],
         {"A": 100}, "1000", "2000"),
        (days[2], None, [dict(symbol="A", quantity=-100, price="12", fee="0")],
         {}, "2200", "2200"),
    ]


def test_legacy_pending_prevents_another_callback_and_pauses_after_three_retries():
    from test_rebuild_portfolio import panel

    prices = panel()
    book = engine.initial("2000", lot=100, precision="exact", fee_rate=0)
    close = engine.portfolio_step(book, "2025-01-03", "close", {"A": 10}, {"A": "1"}, {})
    calls = []

    def callback(context, state, *, history):
        calls.append(context.signal_date)
        return TargetAllocationIntent(weights={"A": 1}), None

    cutoff = observed_signal_cutoff(close["day"], observed_signal_clock())
    _, memory = decide(prices, 0, cutoff, 1, close, callback)
    with pytest.raises(ValueError, match="outstanding opening"):
        decide(prices, 0, cutoff, 1, close, callback, memory)
    assert calls == [close["day"]]
    for attempt, day in enumerate(("2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09"), 1):
        opened = engine.portfolio_step(close, day, "open", {}, None, {"A": 10})
        close = engine.portfolio_step(opened, day, "close", {}, None, {"A": 10})
        assert close["retries"] == min(attempt, 3)
        assert bool(close.get("paused")) == (attempt == 4)
    assert close["pending"] is None


@pytest.mark.parametrize("budget,quantity,remaining", [
    ("shares", 200, {}), ("notional", 100, {}),
])
def test_legacy_half_weight_is_fraction_of_equity_and_budget_selects_fee_cap(budget, quantity, remaining):
    state = engine.initial("4001", lot=100, precision="exact", fee_rate=".001", budget=budget)
    state = engine.step(state, "2025-01-03", "close", {"A": 10}, {"A": ".5"})
    state = engine.step(state, "2025-01-06", "open", {"A": 10})
    assert state["positions"] == {"A": quantity}
    assert state.get("remaining", {}) == remaining


TRACE_DAYS = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09"]
STOCK = "000001.XSHE"


def named_run(root, work, days, *, late_price=False, late_event=False):
    """Publish actual synthetic objects plus reviewed terms and run the named study."""
    work.mkdir(mode=0o700)
    lake = DailyLake.create(work / "PrajnaData", lambda *_: True)
    dates = tuple(map(date.fromisoformat, days))
    stamp = datetime.fromisoformat(max(TRACE_DAYS[-1], days[-1]) + "T16:00:00+08:00")
    rows = []
    for i, day in enumerate(dates):
        close = 100000 + i * 10
        if late_price and str(day) > TRACE_DAYS[3]:
            close -= 200
        rows.append(dict(symbol=STOCK, session=day, open_e4=100000, close_e4=close,
                         high_e4=max(close, 100000), low_e4=min(close, 100000),
                         volume=100, amount_e4=10000000))
    path = work / "synthetic.parquet"
    pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), path, row_group_size=1,
                   compression="NONE", write_statistics=False)
    source = "quark-stock-1d"
    part = Shard(source, "sample", STOCK, dates, path.stat().st_size, file_digest(path),
                 stamp, stamp, stamp, file_digest(path))
    lake.publish(part, path)
    facts = []
    if late_event:
        facts.append(dict(FACT, symbol=STOCK, date=TRACE_DAYS[4], available_at=TRACE_DAYS[4] + "T12:00:00+08:00",
                          collected_at=stamp.isoformat(), record_date=TRACE_DAYS[4], ex_date=TRACE_DAYS[5],
                          pay_date=TRACE_DAYS[5], payment_phase="open"))
    with lake.writer():
        terms = publish(lake, [STOCK], dates, {STOCK: "b"*64}, facts, lake.scope,
                        limits={(STOCK, d): (9, 11) for d in dates}, evidence="e"*64)
    control(work, name="three", data_kind="synthetic", scope="development", active=True,
            approved=stamp.isoformat(), expires=None, symbols=[STOCK], source=source,
            fields=["open_e4", "close_e4", "volume"], warmup=days[:1], development=days[1:],
            sources={"2025": dict(origin=part.origin, received=stamp.isoformat(), approved=stamp.isoformat())},
            objects=[part.sha256], snapshot=terms["snapshot"], stock_terms=terms["id"], evidence="e"*64,
            study=dict(period=1, pricing="standard", time_basis="historical_replay", account=STOCK_ACCOUNT))
    report = app.execute(root, "three", workspace=work)
    return report, (part.sha256, terms["id"])


def normalized_days(result, through):
    """Keep all economic books, decision outputs and receipts. Omit only envelope identity."""
    grouped = {}
    for row in result["rows"]:
        if row["day"] > through:
            continue
        # The named stock path stores receipts (fills/orders) inside each economic book.
        assert {"day", "phase", "scores", "target", "state", "benchmark"} <= row.keys()
        grouped.setdefault(row["day"], []).append(row)
    return {day: canonical_json(phases).encode() for day, phases in grouped.items()}
