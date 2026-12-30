"""One isolated price-only sample, no official account, historical orders or network."""
from copy import deepcopy

import pytest

from prajna_core.shadow.dashboard_replay import observation_allocations


class Data:
    def __init__(self):
        self.frames = []
        self.code = "511010"
        self.tick = 10
        self.today = "2026-12-24"
        self.members = observation_allocations()[0]["symbols"]
        self.clocks = []
        self.revoked = False
        self.add_day(self.today, 10)

    def add_day(self, day, price):
        prices = dict.fromkeys(self.members, 10)
        prices[self.code] = price
        self.frames.append({"day": day, "closes": prices, "prior": self.frames[-1]["day"] if self.frames else None,
                            "version": "a"*64, "receipt": "b"*64, "physical_digest": "c"*64,
                            "available_at": "2026-12-29T09:00:00+08:00"})

    def check(self):
        if self.revoked:
            raise ValueError("withdrawn")

    def closed_days(self, since=None, *, pins=None):
        self.check()
        self.clocks.append(since)
        for f in self.frames:
            if pins and f["day"] in pins and pins[f["day"]] != f["physical_digest"]:
                raise ValueError("changed")
        return deepcopy([f for f in self.frames if not since or f["day"] >= since])

    def quote_snapshot(self, symbols):
        self.check()
        return {"cached": [], "quotes": {
            s: {"price": self.tick if s == self.code else 10, "status": "ok",
                "at": self.today+"T14:30:00+08:00"} for s in symbols}}


def make(tmp_path, data):
    from prajna_core.shadow.dashboard_paired import PairedAccount

    return PairedAccount(tmp_path, data, version="a"*64, receipt="b"*64, kind="synthetic")


def test_quote_does_not_settle_until_published_then_recovers_same_lots(tmp_path, monkeypatch):
    from prajna_core.adapters.observed_replay import ObservedReplay

    calls = []
    step = ObservedReplay.step

    def track(self):
        calls.append(self.panel.dates[self.index])
        return step(self)

    monkeypatch.setattr(ObservedReplay, "step", track)
    data = Data()
    account = make(tmp_path, data)
    first = account.refresh(data.members)
    assert len(first["pair"]["curve"]) == 1
    data.today, data.tick = "2026-12-25", 10.1
    morning = account.refresh(data.members)
    data.tick = 10.2
    noon = account.refresh(data.members)
    assert morning["pair"]["curve"] == noon["pair"]["curve"] == first["pair"]["curve"]
    assert noon["pair"]["positions"]["511010"] == 30_000
    assert morning["quotes"] != noon["quotes"] and noon["pair"]["waiting"]
    assert calls == ["2026-12-24"]*2
    data.add_day("2026-12-25", 10.2)
    final = account.refresh(data.members)
    assert not final["pair"]["waiting"]
    assert calls == ["2026-12-24"]*2 + [data.today]*2
    curve = final["pair"]["curve"]
    assert curve[-1]["tracking"] == pytest.approx(1_006_000)
    assert curve[-1]["backtest"] == curve[-1]["tracking"]
    assert final["pair"]["positions"] == noon["pair"]["positions"]
    assert final["pair"]["cash"] == noon["pair"]["cash"]
    assert not final["pair"]["trades"] and not final["pair"]["signals"]
    assert make(tmp_path, data).refresh(data.members)["pair"] == final["pair"]
    assert data.clocks[-1] == data.today and len(calls) == 4
    data.today, data.tick = "2026-12-28", 10.3
    data.add_day(data.today, data.tick)
    after = make(tmp_path, data).refresh(data.members)
    assert after["pair"]["curve"][:2] == curve and len(calls) == 6
    data.frames[0]["physical_digest"] = "d"*64
    with pytest.raises(ValueError):
        make(tmp_path, data).refresh(data.members)


def test_prior_changed_or_rights_withdrawn_blocks_both(tmp_path):
    data = Data()
    ledger = make(tmp_path, data)
    ledger.refresh(data.members)
    data.frames[-1]["closes"][data.code] = 11
    with pytest.raises(ValueError):
        ledger.refresh(data.members)
    data.revoked = True
    with pytest.raises(ValueError):
        make(tmp_path, data).refresh(data.members)


def test_no_future_order_or_partial_pair_for_missing_day_or_new_month(tmp_path):
    data = Data()
    ledger = make(tmp_path, data)
    original = ledger.refresh(data.members)["pair"]["curve"]
    data.today = "2026-12-25"
    data.add_day(data.today, 10.1)
    data.frames[-1]["prior"] = None
    assert ledger.refresh(data.members)["pair"]["curve"] == original
    data.frames.pop()
    data.today = "2027-01-04"
    data.add_day(data.today, 10.1)
    result = ledger.refresh(data.members)["pair"]
    assert result["blocked"] and result["curve"] == original and not result["signals"]


def test_original_board_launches_one_automatic_row_only(tmp_path, monkeypatch):
    from prajna_core.shadow import cli, dashboard

    stored = tmp_path / "samples"
    stored.mkdir(mode=0o700)
    args = ["dashboard", "--tracking", "--serve", "--workspace", str(tmp_path/"archive"),
            "--version", "a"*64, "--receipt", "b"*64, "--archive-reference", "example",
            "--follow-published", "--price-sample", str(stored)]
    opened = []
    monkeypatch.setattr(dashboard, "_tracking", lambda args: opened.append(args) or ([], object()))
    monkeypatch.setattr(dashboard, "_serve", lambda *a, **opts: opened.append(opts))
    assert cli.main(args) == 0
    assert len(opened) == 2 and opened[0].price_sample == str(stored)
    assert not opened[1].get("session")
    assert cli.main([*args, "--exercise", str(stored)]) == 2
    assert cli.main([*args[:-1], str(tmp_path)]) == 2


def test_second_book_fails_without_partial_advance(tmp_path, monkeypatch):
    from prajna_core.shadow import dashboard_paired

    data = Data()
    account = make(tmp_path, data)
    prior = account.refresh(data.members)["pair"]
    data.today = "2026-12-25"
    data.add_day(data.today, 10.1)
    run = dashboard_paired._book

    def fail(frame, previous, role):
        if role == "backtest":
            raise ValueError("broken comparison")
        return run(frame, previous, role)

    with monkeypatch.context() as p:
        p.setattr(dashboard_paired, "_book", fail)
        with pytest.raises(ValueError, match="broken comparison"):
            account.refresh(data.members)
        assert len(account.ledger.days()[0]) == len(prior["curve"])
    assert len(make(tmp_path, data).refresh(data.members)["pair"]["curve"]) == 2


def test_paired_sample_crosses_month_on_actual_rule_and_restarts_at_open(tmp_path, monkeypatch):
    from prajna_core.adapters.observed_replay import ObservedReplay
    from prajna_core.data import dashboard_replay_quotes as source
    from prajna_core.shadow import cli, dashboard

    state = tmp_path / "isolated"
    state.mkdir(mode=0o700)
    args = ["dashboard", "--demo", "--price-sample", str(state)]
    opened = []
    monkeypatch.setattr(dashboard, "_serve", lambda *a, **kw: opened.append(a))
    stamp = "2026-11-30T15:00"
    monkeypatch.setattr(source, "published_sample_through", lambda: stamp)
    openings = []
    original = ObservedReplay.opening_snapshot

    def checked(engine):
        day = engine.panel.dates[-1]
        assert all(engine.panel.bars[day, s].get("close") is None for s in engine.panel.symbols)
        openings.append(day)
        return original(engine)

    monkeypatch.setattr(ObservedReplay, "opening_snapshot", checked)

    def restart():
        assert cli.main([*args, "--serve"]) == 0
        rows, book = opened[-1]
        assert len(rows) == 1 and rows[0]["paired"]
        return book

    members = observation_allocations()[0]["symbols"]
    book = restart()
    first = book.refresh(members)["pair"]
    assert first["curve"][-1]["date"] == "2026-11-30"
    assert first["signals"] == [{"date": "2026-11-23", "text": "首次建仓"}]
    assert not first["pending"] and len(first["trades"]) == 5
    assert all(t["date"] == "2026-11-24" and t["side"] == "买入" for t in first["trades"])
    stamp = "2026-12-01T09:30"
    midday = book.refresh(members)["pair"]
    assert midday["signals"] == first["signals"] and midday["curve"] == first["curve"]
    stamp = "2026-12-01T15:00"
    intent = book.refresh(members)["pair"]
    assert intent["signals"] == first["signals"] + [{"date": "2026-12-01", "text": "月度调仓"}]
    assert intent["pending"] and intent["trades"] == first["trades"]
    stamp = "2026-12-02T09:30"
    executed = restart().refresh(members)["pair"]
    assert not executed["pending"] and executed["opening"]["trades"]
    assert executed["curve"] == intent["curve"] and executed["backtest_trades"] == first["trades"]
    count = len(openings)
    assert restart().refresh(members)["pair"] == executed and len(openings) == count
    stamp = "2026-12-02T15:00"
    book = restart()
    settled = book.refresh(members)["pair"]
    assert "opening" not in settled and len(openings) == count
    assert settled["trades"] == settled["backtest_trades"] == first["trades"] + executed["opening"]["trades"]
    legs = executed["opening"]["trades"]
    assert all(t["date"] == "2026-12-02" and t["fee"] > 0 for t in legs)
    assert {t["side"] for t in legs} == {"买入", "卖出"}
    assert settled["positions"] == executed["opening"]["positions"]
    assert settled["cash"] == executed["opening"]["cash"]
    assert settled["curve"][-1]["date"] == "2026-12-02"
    assert settled["curve"][-1]["tracking"] == settled["curve"][-1]["backtest"]
    assert restart().refresh(members)["pair"] == settled
    stamp = "2026-12-01T15:00"
    with pytest.raises(ValueError):
        book.refresh(members)
    assert cli.main([*args, "--serve", "--workspace", str(tmp_path)]) == 2


def test_dated_export_matches_independent_full_run_and_never_requests_ordinary_data(tmp_path, monkeypatch):
    import json

    from prajna_core.adapters.observed_replay import ObservedReplay
    from prajna_core.data.dashboard_replay_quotes import MONTH_ANCHOR, SAMPLE_DAYS, sample_panel
    from prajna_core.shadow import cli, dashboard, dashboard_replay
    from prajna_core.shadow.dashboard_paired import PairedAccount

    folder = tmp_path / "price"
    folder.mkdir(mode=0o700)
    output = tmp_path / "result.html"
    args = ["dashboard", "--demo", "--price-sample", str(folder), "--export", str(output)]
    monkeypatch.setattr(dashboard, "_tracking", lambda _: pytest.fail("No ordinary binding"))
    assert cli.main([*args, "--workspace", str(tmp_path)]) == 2
    assert cli.main([*args, "--open-browser"]) == 2
    assert not output.exists()
    assert cli.main(args) == 0
    text = output.read_text()
    model = json.loads(text.split('id="records"', 1)[1].split(">", 1)[1].split("</script>", 1)[0])
    snapshot = model["recorded"]
    assert not model["token"] and snapshot["pair"]["data_kind"] == "synthetic"
    rule = observation_allocations()[0]
    account = PairedAccount.dated_example(folder)
    assert account.refresh(rule["symbols"]) == snapshot
    view = snapshot["pair"]
    dates = tuple(d for d in SAMPLE_DAYS if MONTH_ANCHOR <= d <= "2026-12-02")
    full = sample_panel(("2026-11-23", *dates))
    replay = ObservedReplay(full.for_ledger(), score_start=MONTH_ANCHOR, open_ended=True,
                            **dashboard_replay.replay_options(0))
    for row in view["curve"]:
        actual = replay.step()
        equity = actual["equity"]
        assert row["date"] == actual["date"]
        assert row["tracking"] == row["backtest"] == equity["nav"]
        assert row["positions"] == equity["shares"] and row["cash"] == equity["cash"]
    assert view["trades"] == view["backtest_trades"] == dashboard_replay.trades(replay.fills)
    assert len(view["curve"]) == len(dates)
    assert cli.main(args) == 2 and output.read_text() == text


def test_cross_month_comparison_interruption_keeps_opening_and_does_not_rematch(tmp_path, monkeypatch):
    from prajna_core.adapters.observed_replay import ObservedReplay
    from prajna_core.data import dashboard_replay_quotes as source
    from prajna_core.shadow.dashboard_paired import PairedAccount

    members = observation_allocations()[0]["symbols"]
    opening = "2026-12-02T09:30"
    account = PairedAccount.dated_example(tmp_path)
    with monkeypatch.context() as m:
        m.setattr(source, "published_sample_through", lambda: opening)
        before = account.refresh(members)["pair"]
    entered = account.ledger.days()

    def interrupt(_):
        raise RuntimeError("interrupted comparison")

    monkeypatch.setattr(ObservedReplay, "opening_snapshot", lambda _: pytest.fail("Opening repeated"))
    with monkeypatch.context() as m:
        m.setattr(ObservedReplay, "step", interrupt)
        with pytest.raises(RuntimeError, match="interrupted comparison"):
            account.refresh(members)
    assert account.ledger.days() == entered
    recovered = PairedAccount.dated_example(tmp_path).refresh(members)["pair"]
    assert recovered["trades"] == before["trades"] + before["opening"]["trades"]
    assert recovered["curve"][:-1] == before["curve"]
    assert recovered["cash"] == before["opening"]["cash"]
