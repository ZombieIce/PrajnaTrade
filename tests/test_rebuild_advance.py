"""Public one-phase calls must replay the same account or reject stale input."""
import json
from contextlib import closing
from datetime import date

import pytest
from rebuild_fixture import prepare

from prajna import app


def test_clock_wait_and_invalid_requests_cannot_advance(tmp_path):
    days = prepare(tmp_path)
    with closing(app._open(tmp_path)) as db:
        grant = json.loads(db.execute("SELECT body FROM owner.grants").fetchone()[0])
    future = date(2098, 12, 30).isoformat()
    app.provision(tmp_path, "later", dict(grant, calendar=grant["calendar"][:-3]+[future], clock="wall"))
    report = app.execute(tmp_path, "later", mode="shadow", advance=(future, "open"))
    assert report["status"] == "waiting" and report["phases"] == 0 and report["rows"] == []
    with pytest.raises(ValueError, match="shares"):
        app.provision(tmp_path, "bad", dict(grant, account={"units": 0}))
    for request in ((), (days[0],), (days[0], "close"), (days[1], "open")):
        with pytest.raises(ValueError):
            app.execute(tmp_path, "demo", mode="shadow", advance=request)
    with pytest.raises(ValueError, match="prior head"):
        app.execute(tmp_path, "demo", mode="shadow", advance=(days[0], "open"), expected_head="stale")
    with closing(app._open(tmp_path)) as db:
        assert not db.execute("SELECT 1 FROM main.runs WHERE name IN ('bad','demo')").fetchone()


def test_duplicate_advance_during_real_read_returns_one_phase(tmp_path, monkeypatch):
    from prajna import data

    day = prepare(tmp_path)[0]
    request = dict(mode="shadow", advance=(day, "open"))
    actual = data.prices
    concurrent = []

    def interleave(*args):
        result = actual(*args)
        monkeypatch.setattr(data, "prices", actual)
        concurrent.append(app.execute(tmp_path, "demo", **request))
        return result

    monkeypatch.setattr(data, "prices", interleave)
    assert app.execute(tmp_path, "demo", **request) == concurrent[0]
    assert app.execute(tmp_path, "demo", mode="shadow", audit=True)["verified_phases"] == 1


def test_concurrent_close_rejects_different_candidate(tmp_path, monkeypatch):
    from prajna import worker

    day = prepare(tmp_path)[0]
    app.execute(tmp_path, "demo", mode="shadow", advance=(day, "open"))
    request = dict(mode="shadow", advance=(day, "close"))

    def interleave(values, *_):
        first, second = sorted(values)
        monkeypatch.setattr(worker, "decide", lambda *_: ({first: 1, second: 0}, first))
        winner = app.execute(tmp_path, "demo", **request)
        assert winner["rows"][0]["target"] == first
        return {first: 0, second: 1}, second

    monkeypatch.setattr(worker, "decide", interleave)
    with pytest.raises(ValueError, match="Conflicting phase result"):
        app.execute(tmp_path, "demo", **request)
    assert app.execute(tmp_path, "demo", mode="shadow", audit=True)["verified_phases"] == 2


def _race(root, day, barrier, results):
    from prajna import data

    prices = data.prices

    def synchronized(*args):
        result = prices(*args)
        barrier.wait(timeout=20)
        return result

    data.prices = synchronized
    report = app.execute(root, "demo", mode="shadow", advance=(day, "open"))
    results.put((report["head"], report["phases"]))


def test_processes_racing_same_phase_commit_once(tmp_path):
    from multiprocessing import get_context

    day = prepare(tmp_path)[0]
    ctx = get_context("spawn")
    args = tmp_path, day, ctx.Barrier(2), ctx.Queue()
    children = [ctx.Process(target=_race, args=args) for _ in range(2)]
    for child in children:
        child.start()
    for child in children:
        child.join(30)
        assert child.exitcode == 0
    first = args[-1].get(timeout=2)
    assert first == args[-1].get(timeout=2) and first[1] == 1
    assert app.execute(tmp_path, "demo", mode="shadow", audit=True)["verified_phases"] == 1
