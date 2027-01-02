"""T2. Frozen-time evidence and invariance under changes strictly after the cutoff."""
import json
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from rebuild_fixture import STOCK_ACCOUNT
from single_data.test_single_daily_lake import sample as daily_shard
from single_data.test_single_stock_cash import FACT
from single_data.test_single_tdx_daily import A, B, build_tdx_zip, packet
from test_rebuild_stock_window import control

from prajna import app
from prajna.clock import cutoff
from prajna.contracts.schema import canonical_json
from prajna.data.daily_lake import DailyLake, Shard
from prajna.data.daily_parquet import SCHEMA, file_digest
from prajna.data.etf_events import validated_events
from prajna.data.market_daily import Listing, trading_days
from prajna.data.stock_terms import publish
from prajna.engine import initial, step
from prajna.portfolio import Portfolio

DAYS = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09"]
STOCK = "000001.XSHE"
T = DAYS[3]


def named_run(root, work, days, *, late_price=False, late_event=False):
    """Publish actual synthetic objects plus reviewed terms and run the named study."""
    work.mkdir(mode=0o700)
    lake = DailyLake.create(work / "PrajnaData", lambda *_: True)
    dates = tuple(map(date.fromisoformat, days))
    stamp = datetime.fromisoformat(max(DAYS[-1], days[-1]) + "T16:00:00+08:00")
    rows = []
    for i, day in enumerate(dates):
        close = 100000 + i * 10
        if late_price and str(day) > T:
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
        facts.append(dict(FACT, symbol=STOCK, date=DAYS[4], available_at=DAYS[4] + "T12:00:00+08:00",
                          collected_at=stamp.isoformat(), record_date=DAYS[4], ex_date=DAYS[5],
                          pay_date=DAYS[5], payment_phase="open"))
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


@pytest.fixture(scope="module")
def snapshots(tmp_path_factory):
    from pytest import MonkeyPatch

    root = tmp_path_factory.mktemp("prefix")
    with MonkeyPatch.context() as patch:
        patch.setenv("PRAJNA_DATA_DIR", str(tmp_path_factory.mktemp("owner")))
        cases = {"full": (DAYS, {}), "short": (DAYS[:4], {}), "price": (DAYS, {"late_price": True}),
                 "event": (DAYS, {"late_event": True})}
        return {k: named_run(root / (k+"-report"), root / k, dates, **kwargs)
                for k, (dates, kwargs) in cases.items()}


@pytest.mark.parametrize("change", ["price", "event", "short"])
def test_daily_prefix_decisions_receipts_and_books(snapshots, change):
    original = normalized_days(snapshots["full"][0], T)
    changed = normalized_days(snapshots[change][0], T)
    assert list(original) == list(changed) == DAYS[1:4]
    assert any(r["state"]["fills"] for r in snapshots["full"][0]["rows"] if r["day"] <= T)
    if change != "short":
        assert normalized_days(snapshots["full"][0], DAYS[-1]) != normalized_days(snapshots[change][0], DAYS[-1])
    for day, frozen in original.items():
        assert changed[day] == frozen, f"changed decision, state, receipt or economic result on {day}"


def test_changed_frozen_input_has_distinct_saved_head(snapshots):
    # v2 binding and state.sqlite ledger head; the v3 spec/run IDs are checked separately in T7.
    assert len({identity for _, identity in snapshots.values()}) == len(snapshots)
    assert len({report["head"] for report, _ in snapshots.values()}) == len(snapshots)


def panel(days, *, symbols=("A",), facts=None, events=()):
    if facts is None:
        facts = bars(days)
    return Portfolio(dict(symbols=list(symbols), calendar=days, period=0, time_basis="point_in_time"),
                     dict(observations=facts, share_events=events, exploration_only=False))


def bars(days, symbol="A"):
    return [dict(symbol=symbol, session=day, field=field, value=value,
                 effective_at=day + ("T15:00:00" if field == "etf_close" else "T09:30:00") + "+08:00",
                 available_at=cutoff(day, "close" if field == "etf_close" else "open").isoformat())
            for day in days for field, value in (("suspended", False), ("etf_open", "10"), ("etf_close", "11"))]


@pytest.mark.parametrize("change", ["late-effective", "missing-effective", "late-available", "missing-available",
                                    "unfinished-period"])
def test_ineligible_close_never_enters_decision(change):
    days = DAYS[:2]
    facts = bars(days)
    close = facts[-1]
    if change == "unfinished-period":
        close["effective_at"] = days[-1] + "T16:00:00+08:00"
        close["available_at"] = days[-1] + "T15:00:00+08:00"
    elif change.startswith("late"):
        close[change.split("-")[1] + "_at"] = days[-1] + "T15:32:00+08:00"
    else:
        del close[change.split("-")[1] + "_at"]
    try:
        _, current = panel(days, facts=facts).decision_inputs(1, cutoff(days[1], "close"), 1)
    except PermissionError:
        return  # A required input may explicitly reject the run.
    assert "A" not in current["same_session_bars"]


def test_future_listing_does_not_block_or_change_earlier_members():
    baseline = panel(DAYS[:4])
    dates = tuple(map(date.fromisoformat, DAYS))
    listings = {"A": Listing(dates[0]), "B": Listing(dates[4])}
    listed_days = trading_days(dates, listings, set())
    facts = [row for symbol, sessions in listed_days.items() for row in bars(list(map(str, sessions)), symbol)]
    extended = panel(DAYS, symbols=tuple(listings), facts=facts)
    for i, day in enumerate(DAYS[:4]):
        as_of = cutoff(day, "close")
        assert canonical_json(extended.decision_inputs(i, as_of, i)) == canonical_json(
            baseline.decision_inputs(i, as_of, i))
    _, current = extended.decision_inputs(4, cutoff(DAYS[4], "close"), 0)
    assert set(current["same_session_bars"]) == {"A", "B"}


def test_known_halt_is_valuation_only_in_current_and_later_history():
    days = DAYS[:3]
    facts = [r for r in bars(days) if r["session"] != days[1] or r["field"] == "suspended"]
    next(r for r in facts if r["session"] == days[1])["value"] = True
    prices = panel(days, facts=facts)
    _, at_halt = prices.decision_inputs(1, cutoff(days[1], "close"), 1)
    assert at_halt["same_session_bars"] == {}
    assert at_halt["same_session_valuations"]["A"]["source_date"] == days[0]
    history, _ = prices.decision_inputs(2, cutoff(days[2], "close"), 2)
    assert history["bars"][-1]["rows"] == [] and (days[1], "A") not in prices.quotes


@pytest.mark.parametrize("missing", ["none", "terms", "status", "open", "close", "halt-conflict"])
def test_conversion_needs_terms_status_and_both_quotes_before_matching(missing):
    days = DAYS[:2]
    terms = dict(symbol="A", record_date=days[0], effective_date=days[1], known_on="2024-12-30",
                 ratio="2", rounding="floor", full_day_halt=missing == "halt-conflict",
                 source="https://www.sse.com.cn/disclosure/synthetic")
    if missing == "terms":
        terms.pop("rounding")
    events = validated_events([terms], ["A"], days)
    fields = {"status": "suspended", "open": "etf_open", "close": "etf_close"}
    facts = [r for r in bars(days) if not (r["session"] == days[1] and r["field"] == fields.get(missing))]
    if missing == "terms":
        assert events == [dict(symbol="A", effective_date=days[1], reason="missing_event_evidence")]
        return
    if missing != "none":
        with pytest.raises((PermissionError, ValueError)):
            panel(days, facts=facts, events=events)
        return
    prices = panel(days, facts=facts, events=events)
    state = dict(initial("0", fee_rate=0, precision="exact", lot=100), day=days[0], phase="close",
                 positions={"A": 100}, lots={"A": [[days[0], 100]]}, pending={})
    opened = step(state, days[1], "open", {"A": prices.quotes[days[1], "A"][0]},
                  splits=prices.splits[days[1]])
    assert [f["quantity"] for f in opened["fills"]] == [-200]
    assert not opened["positions"] and Decimal(opened["cash"]) == 2000


def test_daily_open_received_at_1510_only_confirms_the_previous_decision(tmp_path):
    day = DAYS[1]
    def asof(clock):
        return datetime.fromisoformat(f"{day}T{clock}:00+08:00")
    part, path = daily_shard(tmp_path, (date.fromisoformat(day),), (100000,))
    part = replace(part, public=asof("15:01"), received=asof("15:10"), approved=asof("15:10"))
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    snapshot = lake.publish(part, path)
    previous = step(initial("2000", fee_rate=0), DAYS[0], "close", {STOCK: 9}, STOCK)
    with pytest.raises(ValueError, match="unavailable coverage"):
        lake.read(STOCK, part.sessions, ("open_e4",), as_of=asof("15:05"), version=snapshot)
    late = lake.read(STOCK, part.sessions, ("open_e4",), as_of=asof("15:31"), version=snapshot)
    price = Decimal(late["open_e4"][0].as_py()) / 10000
    opened = step(previous, day, "open", {STOCK: price})
    assert previous["pending"] == STOCK and previous["fills"] == []
    assert opened["positions"] == {STOCK: 100}
    assert [(f["symbol"], Decimal(f["price"])) for f in opened["fills"]] == [(STOCK, 10)]


def test_late_revision_changes_subsequent_view_only(tmp_path):
    days = tuple(map(date.fromisoformat, DAYS[:2]))
    old, old_path = daily_shard(tmp_path, days, (100000, 105000))
    known = cutoff(DAYS[1], "close")
    old = replace(old, public=known, received=known, approved=known)
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    original = lake.publish(old, old_path)
    frozen = lake.read(STOCK, days, ("close_e4",), as_of=known, version=original)
    fixed, fixed_path = daily_shard(tmp_path, days, (110000, 105000))
    arrived = datetime.fromisoformat(DAYS[2] + "T00:00:00+08:00")
    fixed = replace(fixed, public=arrived, received=arrived, approved=arrived)
    revision = lake.publish(fixed, fixed_path, replaces=old.sha256)
    before = datetime.fromisoformat(DAYS[1] + "T23:59:59.999999+08:00")
    with pytest.raises(ValueError, match="unavailable coverage"):
        lake.read(STOCK, days, ("close_e4",), as_of=before, version=revision)
    assert lake.read(STOCK, days, ("close_e4",), as_of=arrived, version=original).equals(frozen)
    assert frozen["close_e4"].to_pylist() == [100000, 105000]
    assert lake.read(STOCK, days, ("close_e4",), as_of=arrived, version=revision)["close_e4"].to_pylist() == [
        110000, 105000]


def test_daily_prefix_with_changed_suffix_market_membership(tmp_path, monkeypatch, tmp_path_factory):
    """Perturb a dated market packet, leaving the named B-only research scope fixed."""
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(tmp_path_factory.mktemp("owner")))

    def run(work, add_member):
        inbox = work / ".prajna" / "intake"
        for directory in (work, inbox.parent, inbox):
            directory.mkdir(mode=0o700)
        deliveries = []
        for i, day in enumerate(DAYS):
            present = add_member and day > T
            rows = packet(price=9 + i / 4)
            if not present:
                rows["sh"] = [r for r in rows["sh"] if r["code"] != A[:6]]
            path = inbox / (day + ".zip")
            path.write_bytes(build_tdx_zip(day, rows))
            stamp = day + "T15:01:00+08:00"
            deliveries.append(dict(kind="tdx", path=path.name, day=day, previous_session=(
                DAYS[i-1] if i else "2024-12-31"), sha256=file_digest(path), stocks=[A, B] if present else [B],
                evidence="e"*64, received=stamp, approved=stamp))
        plan = dict(active=True, name="three", etf=False, universe=[A, B], deliveries=deliveries, admission=dict(
            symbols=[B], data_kind="synthetic", study=dict(account=STOCK_ACCOUNT, period=1, pricing="raw",
                                                          time_basis="point_in_time"),
            approved=stamp, warmup=DAYS[:1], development=DAYS[1:]))
        path = inbox / "three.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(plan))
        return app.execute(work.with_name(work.name + "-out"), "three", workspace=work), deliveries

    original, before = run(tmp_path / "original", False)
    changed, after = run(tmp_path / "changed", True)
    assert before[:4] == after[:4] and before[4]["stocks"] != after[4]["stocks"]
    assert before[4]["sha256"] != after[4]["sha256"]
    original_days = normalized_days(original, T)
    revised_days = normalized_days(changed, T)
    assert list(original_days) == list(revised_days) == DAYS[1:4]
    for day in original_days:
        assert revised_days[day] == original_days[day], day
