"""Disposable synthetic grants, two clocks, and real App phase commits."""
import sqlite3
from contextlib import closing

import pytest
from rebuild_fixture import prepare

from prajna import app
from prajna.shadow.update import advance
from prajna.validation import summary


def paired(root):
    day, *_ = prepare(root)
    with closing(app._open(root)) as db:
        frozen = app._grant(db, "demo", "shadow")
    app.provision(root, "track", dict(frozen, clock="wall"))
    return day, frozen


@pytest.mark.isolation
def test_late_tracker_and_reference_resume_only_missing_book(tmp_path):
    day, _ = paired(tmp_path)
    names = ("track", "demo")
    with closing(app._open(tmp_path)) as db, db:
        db.execute("""CREATE TRIGGER stop_reference BEFORE INSERT ON phases WHEN NEW.name='demo'
                      BEGIN SELECT RAISE(ABORT, 'interrupt'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="interrupt"):
        advance(tmp_path, names, day, "open", paired=True)
    with closing(app._open(tmp_path)) as db, db:
        assert db.execute("SELECT name,seq FROM phases").fetchall() == [("track", 0)]
        db.execute("DROP TRIGGER stop_reference")
    # A premature next request must not strand the replay two phases behind.
    with pytest.raises(ValueError, match="incomplete pair"):
        advance(tmp_path, names, day, "close", paired=True)
    opened = advance(tmp_path, names, day, "open", paired=True)
    heads = {name: row["head"] for name, row in opened.items()}
    closed = advance(tmp_path, names, day, "close", expected_heads=heads, paired=True)
    assert advance(tmp_path, names, day, "close", expected_heads=heads, paired=True) == closed
    assert closed["track"]["rows"][0]["state"]["no_decision"]
    assert closed["demo"]["rows"][0]["target"] == "000002.XSHE"
    for name in names:
        assert app.execute(tmp_path, name, mode="shadow", audit=True)["verified_phases"] == 2


def test_mismatched_pair_refused_before_usage(tmp_path):
    day, grant = paired(tmp_path)
    app.provision(tmp_path, "reverse", dict(grant, strategy="reversal"))
    with pytest.raises(ValueError, match="matching"):
        advance(tmp_path, ["track", "reverse"], day, "open", paired=True)
    with closing(app._open(tmp_path)) as db:
        assert not db.execute("SELECT 1 FROM owner.usage").fetchone()


@pytest.mark.isolation
def test_validation_reuses_exposure_and_rechecks_grant(tmp_path):
    day = prepare(tmp_path)[0]
    app.execute(tmp_path, "demo", stop_after_open=day)
    result = app.execute(tmp_path, "demo", mode="validation")
    assert result == dict(name="demo", mode="validation", kind="revalidation",
                          complete=True, final_nav="10047.01", data_kind="synthetic")
    assert app.execute(tmp_path, "demo", mode="validation", show=True) == result
    app.revoke(tmp_path, "demo")
    with pytest.raises(PermissionError):
        app.execute(tmp_path, "demo", mode="validation", show=True)


@pytest.mark.isolation
def test_board_uses_only_shared_settlements_and_live_rights(tmp_path):
    from prajna.shadow.dashboard import render, snapshot

    day, grant = paired(tmp_path)
    names = ["track", "demo"]
    advance(tmp_path, names, day, "open", paired=True)
    advance(tmp_path, ["track"], day, "close")
    row, = snapshot(tmp_path, names, paired=True)["rows"]
    assert row["waiting"] and not row["curve"]
    advance(tmp_path, names, day, "close", paired=True)
    model = snapshot(tmp_path, names, paired=True)
    row, = model["rows"]
    assert not row["waiting"] and len(row["curve"]) == 1
    point, = row["curve"]
    assert point["tracking"] == point["backtest"] == 10000 and point["missed"]
    model["comparison"] = "</script><img src=x>"
    html = render(model)
    assert "PrajnaTrade" in html and "__MODEL__" not in html and "</script><img" not in html
    assert "fetch(" not in html and grant["origin"] not in html
    app.revoke(tmp_path, "demo")
    with pytest.raises(PermissionError, match="revoked"):
        snapshot(tmp_path, names, paired=True)


def test_validation_freeze_precedes_exposure_and_survives_a_changed_grant(tmp_path):
    day, grant = paired(tmp_path)
    for override in (dict(strategy="reversal"), dict(period=1), dict(symbols=grant["symbols"][:1])):
        with pytest.raises(PermissionError):
            app.execute(tmp_path, "demo", mode="validation", **override)
    with closing(app._open(tmp_path)) as db:
        assert not db.execute("SELECT 1 FROM owner.usage").fetchone()
    receipt = app.execute(tmp_path, "demo", mode="validation", stop_after_open=day)
    assert receipt == summary("demo", "unverified", "synthetic", False, None)
    for change in (dict(version=grant["version"] + 1), dict(account={"fee_rate": "0.01"}), dict(strategy="reversal")):
        with pytest.raises(PermissionError, match="Changed"):
            app.provision(tmp_path, "demo", dict(grant, **change))
    assert app.execute(tmp_path, "demo", mode="validation", show=True) == receipt
    with closing(app._open(tmp_path)) as db:
        assert db.execute("SELECT count(*) FROM owner.usage").fetchone() == (46,)
        assert db.execute("SELECT count(*) FROM main.phases").fetchone() == (1,)


def test_summary_cannot_spill_a_partial_value_or_promote_blind_status():
    private = {"day": "2099-01-01", "positions": {"secret": 987654}}
    assert summary("demo", "unverified", "synthetic", False, private)["final_nav"] is None
    for value in (private, "NaN", "987654 secret"):
        with pytest.raises(ValueError, match="^Invalid final NAV$"):
            summary("demo", "unverified", "synthetic", True, value)
    with pytest.raises(ValueError, match="Unsupported"):
        summary("demo", "blind", "synthetic", True, "10000")


def test_observed_axis_cannot_reserve_validation_or_read_prices(tmp_path):
    _, grant = paired(tmp_path)
    (tmp_path / "lake").rename(tmp_path / "offline")
    for option in (dict(date_axis="observed_union"), dict(observations_only=True)):
        name = next(iter(option))
        app.provision(tmp_path, name, dict(grant, **option))
        with pytest.raises(PermissionError, match="scope"):
            app.execute(tmp_path, name, mode="validation")
    with closing(app._open(tmp_path)) as db:
        assert not db.execute("SELECT 1 FROM owner.usage").fetchone()
        assert not db.execute("SELECT 1 FROM main.runs").fetchone()


@pytest.mark.isolation
def test_installed_board_refresh_checks_current_rights(tmp_path):
    import os
    import subprocess
    from http.client import HTTPConnection
    from urllib.parse import urlsplit

    if not (command := os.environ.get("PRAJNA_BIN")):
        pytest.skip("Requires the separate wheel installation")
    day, _ = paired(tmp_path)
    names = ["track", "demo"]
    advance(tmp_path, names, day, "open", paired=True)
    with subprocess.Popen(
        [command, "--root", tmp_path, "board", "track", "--mode", "shadow", "--paired-with", "demo"],
        cwd=tmp_path, stdout=subprocess.PIPE, text=True,
    ) as proc:
        try:
            url = urlsplit(proc.stdout.readline().split()[1])
            assert url.hostname == "127.0.0.1"

            def refresh(status):
                with closing(HTTPConnection(url.hostname, url.port, timeout=5)) as client:
                    client.request("GET", "/")
                    response = client.getresponse()
                    assert response.status == status
                    if status == 200:
                        assert response.getheader("Cache-Control") == "no-store"
                    return response.read()

            before = refresh(200)
            advance(tmp_path, names, day, "close", paired=True)
            assert before != refresh(200)
            app.revoke(tmp_path, "demo")
            refresh(403)
        finally:
            proc.terminate()


def test_independent_bad_name_does_not_stop_other_accounts(tmp_path):
    from prajna.shadow.dashboard import snapshot

    day, _ = paired(tmp_path)
    group = ["missing", "track", "demo"]
    first = advance(tmp_path, group, day, "open")
    assert first["missing"] == {"status": "unavailable"}
    assert first["track"]["phases"] == first["demo"]["phases"] == 1
    assert advance(tmp_path, group, day, "open") == first
    board = snapshot(tmp_path, group)
    assert board["unavailable"] == ["missing"]
    assert [r["name"] for r in board["rows"]] == group[1:]
    with pytest.raises(PermissionError):
        snapshot(tmp_path, ["missing"])


@pytest.mark.isolation
def test_frozen_tracking_waits_for_its_own_reviewed_validation(tmp_path):
    day, frozen = paired(tmp_path)
    app.provision(tmp_path, "watched", dict(frozen, validation_name="demo"))
    with pytest.raises(PermissionError, match="reviewed"):
        advance(tmp_path, ["watched"], day, "open")
    app.execute(tmp_path, "demo", mode="validation")
    with pytest.raises(PermissionError, match="reviewed"):
        advance(tmp_path, ["watched"], day, "open")
    app.execute(tmp_path, "demo", mode="validation", show=True)
    assert advance(tmp_path, ["watched"], day, "open")["watched"]["phases"] == 1
    app.provision(tmp_path, "changed", dict(frozen, validation_name="demo", strategy="reversal"))
    with pytest.raises(PermissionError, match="reviewed"):
        advance(tmp_path, ["changed"], day, "open")
    app.revoke(tmp_path, "demo")
    with pytest.raises(PermissionError):
        app.execute(tmp_path, "watched", mode="shadow", show=True)


@pytest.mark.isolation
def test_valuation_round_shares_each_held_quote_without_daily_commits(tmp_path):
    from datetime import datetime

    from prajna.shadow.dashboard import snapshot

    days = prepare(tmp_path)
    with closing(app._open(tmp_path)) as db:
        grant = app._grant(db, "demo", "shadow")
    app.provision(tmp_path, "second", grant)
    names = ["demo", "second"]
    for name in names:
        app.execute(tmp_path, name, mode="shadow", stop_after_open=days[1])
    before = [app.execute(tmp_path, name, mode="shadow", show=True) for name in names]
    seen = []
    def quote(symbol):
        seen.append(symbol)
        return datetime.fromisoformat(days[1]+"T10:01:00+08:00"), 110000

    board = snapshot(tmp_path, names, quote=quote)
    assert seen == ["000002.XSHE"]
    assert [r["estimate"] for r in board["rows"]] == ["10099.00"] * 2
    assert all(len(r["curve"]) == 1 for r in board["rows"])
    assert before == [app.execute(tmp_path, name, mode="shadow", show=True) for name in names]

    import hashlib
    import json
    from datetime import date

    from prajna.data.daily_lake import DailyLake
    from prajna.data.pool_minutes import Feed, Packet, closes
    from prajna.shadow.feed import refresh

    session = date.fromisoformat(days[1])
    end = closes(session, 1)[0]
    feed = Feed("qq", "000002.XSHE", 1, "20", 100)
    lake = DailyLake.create(tmp_path / "minutes", lambda *_: True)
    calls = []

    def request(source, day, timeout):
        calls.append(day)
        row = [end.strftime("%Y%m%d%H%M"), "11", "11", "11", "11", "1"]
        raw = json.dumps({"code": 0, "data": {"sz000002": {"m1": [row]}}}).encode()
        return 200, Packet(raw, hashlib.sha256(raw).hexdigest(), end)

    for status in ("observed", "current"):
        view, progress = refresh(tmp_path, names, lake=lake, feeds={feed.symbol: feed},
                                 days=(session,), as_of=end, permit=lambda *_: True, request=request,
                                 paused=set(), timeout=2)
        assert progress[feed.symbol]["status"] == status
        assert [r["estimate"] for r in view["rows"]] == ["10099.00"] * 2
        assert calls == [session]
    assert before == [app.execute(tmp_path, name, mode="shadow", show=True) for name in names]


def _delayed_pair(root, day, channel, during_read):
    from prajna import data

    execute, prices = app.execute, data.prices

    def pause():
        channel.send("opening")
        if not channel.poll(30):
            raise TimeoutError("overlapping close did not finish")
        channel.recv()

    def paused_prices(*args):
        result = prices(*args)
        data.prices = prices
        pause()
        return result

    def wait_before_open(root, name, **kwargs):
        if name == "track" and kwargs.get("advance") == (day, "open"):
            pause()
        return execute(root, name, **kwargs)

    if during_read:
        data.prices = paused_prices
    else:
        app.execute = wait_before_open
    try:
        result = app.after_close(root, ("track", "demo"), day, paired=True)
        channel.send([result[n]["head"] for n in ("track", "demo")])
    finally:
        channel.close()


@pytest.mark.isolation
@pytest.mark.parametrize("during_read", [False, True], ids=["before-open", "in-open"])
def test_overlapping_after_close_returns_committed_pair(tmp_path, during_read):
    from multiprocessing import get_context

    day = paired(tmp_path)[0]
    ctx = get_context("spawn")
    parent, child = ctx.Pipe()
    slow = ctx.Process(target=_delayed_pair, args=(tmp_path, day, child, during_read))
    slow.start()
    child.close()
    try:
        assert parent.poll(30) and parent.recv() == "opening"
        result = app.after_close(tmp_path, ("track", "demo"), day, paired=True)
        parent.send("continue")
        assert parent.poll(30) and parent.recv() == [result[n]["head"] for n in ("track", "demo")]
    finally:
        parent.close()
        slow.join(30)
    assert slow.exitcode == 0
    for name in ("track", "demo"):
        assert app.execute(tmp_path, name, mode="shadow", audit=True)["verified_phases"] == 2
