"""Historical synthetic packets, no transport and no execution account."""
import hashlib
import json
from datetime import date, timedelta

import pytest

from prajna.data.daily_lake import DailyLake
from prajna.data.pool_minutes import Feed, Packet, closes
from prajna.data.tracked_minutes import read
from prajna.shadow.feed import observe


def test_cold_gap_repair_backs_off_and_does_not_backdate(tmp_path):
    source = Feed("qq", "510300.XSHG", 1, "20", 100)
    days = (date(2025, 1, 6), date(2025, 1, 7))
    opening, next_bar = closes(days[0], 1)[:2]
    tomorrow = closes(days[1], 1)[0]
    received = tomorrow + timedelta(minutes=5)
    calls = []
    statuses = iter((503, 200, 429, 200, 200, 200))
    paused = set()
    allowed = True

    def permit(*_):
        return allowed

    def request(feed, day, timeout):
        assert (feed, timeout) == (source, 2)
        calls.append(day)
        status = next(statuses)
        if status != 200:
            return status, None
        ends = [t for t in closes(day, 1) if t <= through]
        rows = [[t.strftime("%Y%m%d%H%M"), "3", "3", "3", "3", "1"] for t in ends]
        raw = json.dumps({"code": 0, "data": {"sh510300": {"m1": rows}}}).encode()
        return status, Packet(raw, hashlib.sha256(raw).hexdigest(), received + timedelta(seconds=len(calls)))

    lake = DailyLake.create(tmp_path / "lake", permit)

    through = opening

    def sync(cutoff):
        nonlocal through
        through = cutoff
        return observe(lake, source, days, cutoff, pool={source}, permit=permit, request=request,
                       paused=paused, timeout=2, clock=lambda: received + timedelta(minutes=1))

    result = sync(opening)
    assert result["backoff_seconds"] == [0.1] and result["added"] == 1
    lake = DailyLake(lake.root, permit)
    assert sync(opening)["status"] == "current" and len(calls) == 2
    assert sync(next_bar)["reason"] == "rate_limited"
    assert sync(next_bar)["reason"] == "source_paused" and len(calls) == 3
    paused.clear()
    lake = DailyLake(lake.root, permit)
    assert sync(next_bar)["reason"] == "source_paused" and len(calls) == 3
    from prajna.shadow.feed import resume

    resume(lake, source.provider)
    paused.clear()
    resumed = sync(next_bar)
    assert resumed["previous"] == opening and resumed["added"] == 1
    assert sync(next_bar)["status"] == "current" and len(calls) == 4
    with pytest.raises(ValueError):
        read(lake, source, next_bar, ("close_e4",), as_of=next_bar)
    assert sync(tomorrow)["added"] == 239
    assert calls[-1] == days[0]
    lake.backup(tmp_path / "backup")
    lake = DailyLake.restore(tmp_path / "backup", tmp_path / "restored", permit)
    assert sync(tomorrow)["added"] == 1
    assert calls[-1] == days[1]
    assert sync(tomorrow)["status"] == "current" and len(calls) == 6
    allowed = False
    with pytest.raises(PermissionError):
        sync(tomorrow)
    assert len(calls) == 6


def test_named_board_uses_only_admitted_minutes(tmp_path, monkeypatch):
    from prajna import stock_window
    from prajna.shadow import dashboard, feed

    code = "000002.XSHE"
    day = date(2025, 1, 6)
    opening = closes(day, 1)[0]
    lake = DailyLake.create(tmp_path / "PrajnaData", lambda *_: True)
    active = {"one", "two"}

    class Window(dict):
        def check(self):
            if self["name"] not in active:
                raise PermissionError("Revoked")

    def load(root, name, *, mode):
        assert root == tmp_path and mode == "shadow"
        conf = dict(provider="qq", minutes=1, market="20", volume_unit=100)
        w = Window(symbols=[code], development=[str(day)], name=name, study=dict(minute_feeds={code: conf}))
        w.check()
        return w

    monkeypatch.setattr(stock_window, "load_window", load)
    calls = []

    def request(source, requested, timeout):
        calls.append(requested)
        row = [opening.strftime("%Y%m%d%H%M"), "11", "11", "11", "11", "1"]
        raw = json.dumps({"code": 0, "data": {"sz000002": {"m1": [row]}}}).encode()
        return 200, Packet(raw, hashlib.sha256(raw).hexdigest(), opening)

    for expected in ("observed", "current"):
        result = feed.repair(tmp_path, "one", as_of=opening, request=request, paused=set(), timeout=2)
        assert result[code]["status"] == expected
    assert calls == [day]

    def execute(root, name, *, mode, show, workspace, etf_workspace, pair):
        assert mode == "shadow" and show and workspace == tmp_path and etf_workspace is None and pair is None
        load(workspace, name, mode=mode)
        state = dict(cash="100", positions={code: 100}, fills=[], receivables=[])
        return dict(name=name, rows=[dict(phase="open", day=str(day), state=state)],
                    strategy="demo", phases=1, account={"cash": "1200"}, status="committed")

    folder = tmp_path / ".prajna/minutes/one" / code
    folder.mkdir(mode=0o700, parents=True)
    path = folder / f"{day}.json"
    ends = closes(day, 1)[:2]
    rows = [[end.strftime("%Y%m%d%H%M"), "11", "11", "11", "11", "1"] for end in ends]
    raw = json.dumps({"code": 0, "data": {"sz000002": {"m1": rows}}})
    item = dict(received=ends[1].isoformat(), raw=raw, sha256="0"*64)
    path.write_text(json.dumps(item))
    path.chmod(0o600)
    with pytest.raises(ValueError, match="digest"):
        feed.repair_local(tmp_path, "one", as_of=ends[1])
    path.write_text(json.dumps(dict(item, sha256=hashlib.sha256(raw.encode()).hexdigest())))
    result = feed.repair_local(tmp_path, "one", as_of=ends[1])
    assert json.loads(json.dumps(result))[code]["added"] == 1
    path.unlink()
    assert feed.repair_local(tmp_path, "one", as_of=ends[1])[code]["status"] == "current"

    monkeypatch.setattr(dashboard, "execute", execute)
    monkeypatch.setattr(feed, "poll", lambda *_a, **_kw: pytest.fail("Unexpected fetch"))
    names = ["one", "two"]
    before = lake.catalog.stat().st_mtime_ns
    view = dashboard.snapshot(tmp_path.parent, names, workspace=tmp_path)
    assert [row["estimate"] for row in view["rows"]] == ["1200", "1200"]
    active.remove("one")
    view = dashboard.snapshot(tmp_path.parent, names, workspace=tmp_path)
    assert view["unavailable"] == ["one"] and view["rows"][0]["name"] == "two"
    assert lake.catalog.stat().st_mtime_ns == before
    with pytest.raises(PermissionError):
        feed.repair(tmp_path, "one", as_of=opening, request=request, paused=set(), timeout=2)


def _attempt(root):
    source = Feed("qq", "510300.XSHG", 1, "20", 100)
    day = date(2025, 1, 6)
    end = closes(day, 1)[0]

    def request(*args):
        # A second simultaneous request is observable even if admission deduplicates it.
        with (root.parent / "requests").open("a") as log:
            print("request", file=log)
        row = [end.strftime("%Y%m%d%H%M"), "11", "11", "11", "11", "1"]
        raw = json.dumps({"code": 0, "data": {"sh510300": {"m1": [row]}}}).encode()
        return 200, Packet(raw, hashlib.sha256(raw).hexdigest(), end)

    def permit(*args):
        return True

    return observe(DailyLake(root, permit), source, (day,), end, pool={source}, permit=permit,
                   request=request, paused=set(), timeout=2)["status"]


def test_two_processes_request_the_same_gap_once(tmp_path):
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    with ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn")) as workers:
        results = list(workers.map(_attempt, (lake.root, lake.root)))
    assert sorted(results) == ["current", "observed"]
    assert (tmp_path / "requests").read_text().splitlines() == ["request"]
