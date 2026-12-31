"""Isolated observation tests. No live quote calls or settlement."""

import hashlib
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from prajna.data.pool_minutes import Feed, Packet, closes, differences, five_minute, observe

SH = ZoneInfo("Asia/Shanghai")
OPEN = datetime(2025, 1, 6, 9, 30, tzinfo=SH)
DAY = OPEN.date()
CODE = "510300.XSHG"
QQ = Feed("qq", CODE, 1, "20", 100)
POOL = frozenset([QQ])
FIVE = timedelta(minutes=5)


def packet(ends, *, received=OPEN + FIVE, volume="1", price="3.8"):
    bars = [[t.strftime("%Y%m%d%H%M"), price, price, price, price, volume] for t in ends]
    raw = json.dumps({"code": 0, "data": {"sh510300": {"m1": bars}}}).encode()
    return Packet(raw, hashlib.sha256(raw).hexdigest(), received)


def get(p, *, now=OPEN + FIVE, feed=QQ, pool=POOL, permit=lambda *_: True):
    return observe(feed, DAY, now, pool=pool, load=lambda _: p, permit=permit)


def test_sessions_and_auction():
    ends = closes(DAY, 1)
    assert (
        len(ends) == 241
        and ends[120].strftime("%H%M") == "1130"
        and ends[121].strftime("%H%M") == "1301"
    )
    assert len(closes(DAY, 5)) == 48
    with pytest.raises(ValueError):
        closes(DAY, 15)
    bars = get(packet(ends[:7]))
    assert len(bars) == 6
    assert bars[-1].end == OPEN + FIVE and bars[-1].volume == 100
    grouped = five_minute(bars)
    assert len(grouped) == 1 and grouped[0].volume == 500 and grouped[0].amount is None
    assert grouped[0].feed.provider == "qq:1to5"
    with pytest.raises(ValueError):
        five_minute(grouped)
    with pytest.raises(ValueError):
        five_minute(bars[1:])


def test_late_duplicate_missing_wrong_period_and_empty():
    expected = closes(DAY, 1)[:6]
    with pytest.raises(ValueError, match="coverage"):
        get(packet(expected[1:]))
    with pytest.raises(ValueError):
        get(packet(expected + expected[-1:]))
    with pytest.raises(ValueError):
        get(packet(expected, volume="-1"))
    with pytest.raises(ValueError):
        get(packet(expected, received=OPEN + 2 * FIVE))
    with pytest.raises(ValueError):
        get(packet(expected, received=OPEN + FIVE - timedelta(seconds=1)))
    with pytest.raises(ValueError):
        get(packet(expected, price="NaN"))
    late = get(
        packet(expected, received=OPEN + FIVE + timedelta(seconds=22)),
        now=OPEN + FIVE + timedelta(seconds=30),
    )
    assert not late[-1].timely(timedelta(seconds=20))
    assert late[-1].timely(timedelta(seconds=22))
    assert differences(late, late)["close"] == 0
    assert differences(late, late)["amount"] is None


def test_no_load_outside_pool_or_closed_session():
    def forbidden(*args):
        pytest.fail("out-of-scope load")

    for now, pool in [(OPEN, ()), (OPEN - FIVE, POOL)]:
        with pytest.raises((ValueError, PermissionError)):
            observe(QQ, DAY, now, pool=pool, load=forbidden, permit=lambda *_: True)
    with pytest.raises(PermissionError):
        observe(QQ, DAY, OPEN, pool=POOL, load=forbidden, permit=lambda *_: False)
    permits = iter([True, False])
    with pytest.raises(PermissionError):
        get(packet(closes(DAY, 1)[:6]), permit=lambda *_: next(permits))
    with pytest.raises(ValueError, match="digest"):
        get(Packet(b"{}", "0" * 64, OPEN + FIVE))


def test_poll_only_due_earliest_and_no_late_backfill(monkeypatch):
    from prajna.data import pool_minutes
    from prajna.data.pool_minutes import poll

    calls = []
    waits = []
    monkeypatch.setattr(pool_minutes, "sleep", waits.append)
    paused = set()

    def issue(feed, day, timeout):
        calls.append((feed, day))
        if len(calls) == 1:
            raise TimeoutError()
        return 200, packet(closes(day, 1)[:6])

    def tick(last, request=issue, now=OPEN + FIVE, days=(DAY,)):
        return poll(
            QQ,
            days,
            now,
            after=last,
            pool=POOL,
            permit=lambda *_: True,
            request=request,
            paused=paused,
            timeout=1,
        )

    result, attempt = tick(None)
    assert len(result) == 6 and waits == [0.1] and attempt["status"] == "observed"
    assert tick(result[-1].end)[0] == () and len(calls) == 2
    assert tick(OPEN, lambda *_: (429, None))[1]["reason"] == "rate_limited"
    assert tick(OPEN)[1]["reason"] == "source_paused" and len(calls) == 2
    paused.clear()
    first = datetime(2025, 1, 31, 15, tzinfo=SH)
    second = datetime(2025, 2, 3, 15, tzinfo=SH)
    third = datetime(2025, 2, 4, 15, tzinfo=SH)
    days = (first.date(), second.date(), third.date())

    def backfill(feed, day, timeout):
        return 200, packet(closes(day, 1), received=third)

    bars, _ = tick(first, backfill, third, days)
    assert bars[-1].end == second and not bars[-1].timely(FIVE)
    bars, _ = tick(second, backfill, third, days)
    assert len(bars) == 241 and bars[-1].end == third
    assert tick(third, backfill, third, days)[0] == ()
    with pytest.raises(ValueError):
        tick(first + FIVE, backfill, third, days)

    def down(*_):
        raise TimeoutError()

    assert tick(OPEN, down)[1]["reason"] == "timeout" and waits == [0.1, 0.1, 0.2]


@pytest.mark.parametrize("explicit", [True, False])
def test_poll_crossing_next_minute_does_not_advance_clock(explicit):
    from prajna.data.pool_minutes import poll

    receipt = OPEN + FIVE + timedelta(seconds=65)
    response = packet(closes(DAY, 1)[:7], received=receipt)
    bars, _ = poll(
        QQ,
        (DAY,),
        OPEN + FIVE,
        after=OPEN,
        pool=POOL,
        permit=lambda *_: True,
        request=lambda *_: (200, response),
        paused=set(),
        timeout=75,
        clock=(lambda: receipt) if explicit else None,
    )
    assert len(bars) == 5 and bars[-1].end == OPEN + FIVE
    assert bars[-1].received == receipt and not bars[-1].timely(timedelta(seconds=60))


def test_poll_stop_immediately_if_revoked_before_transport():
    from prajna.data.pool_minutes import poll

    checks = iter([True, False])
    with pytest.raises(PermissionError):
        poll(
            QQ,
            (DAY,),
            OPEN + FIVE,
            after=OPEN,
            pool=POOL,
            permit=lambda *_: next(checks),
            request=lambda *_: pytest.fail("transport after revocation"),
            paused=set(),
            timeout=1,
        )


@pytest.fixture
def lake_type():
    from prajna.data.daily_lake import DailyLake

    return DailyLake


def test_tracked_receipt_time_and_replay(tmp_path, lake_type):
    from prajna.data.tracked_minutes import admit, read

    live = True

    def scope(*_):
        return live

    lake = lake_type.create(tmp_path / "lake", scope)

    def store(p):
        return admit(lake, QQ, DAY, OPEN, p, pool=POOL, permit=scope)

    def value(t):
        return read(lake, QQ, OPEN, ("close_e4",), as_of=t)["close_e4"]

    a = packet([OPEN])
    v = store(a)
    first = datetime.now(SH)
    assert value(first) == 38000
    b = packet([OPEN], received=datetime.now(SH), price="3.81")
    assert store(b) == v + 1
    assert store(b) == store(a) == v + 1
    assert value(first) == 38000
    with pytest.raises(ValueError):
        value(b.received)
    assert value(datetime.now(SH)) == 38100
    with pytest.raises(ValueError):
        store(packet([OPEN], received=b.received, price="3.82"))
    with pytest.raises(ValueError):
        read(lake, QQ, OPEN, ("amount_e4",), as_of=datetime.now(SH))
    live = False
    with pytest.raises(PermissionError):
        value(datetime.now(SH))
    with pytest.raises(PermissionError):
        lake.backup(tmp_path / "denied")
    live = True
    lake = lake_type.restore(lake.root, tmp_path / "copy", scope)
    assert value(first) == 38000 and value(datetime.now(SH)) == 38100


def test_poll_retains_prefix_changes_without_reissuing_decisions(tmp_path, lake_type, monkeypatch):
    from prajna.data import pool_minutes
    from prajna.data.pool_minutes import poll
    from prajna.data.tracked_minutes import admit, read

    allowed = True

    def permit(*_):
        return allowed

    lake = lake_type.create(tmp_path / "lake", permit)
    parsed = []
    decode = pool_minutes._rows

    def count(feed, raw):
        parsed.append(raw)
        return decode(feed, raw)

    monkeypatch.setattr(pool_minutes, "_rows", count)

    def version():
        with lake.connect() as c:
            return lake.latest_snapshot(c)

    def collect(p, t, cursor):
        return poll(
            QQ,
            (DAY,),
            t,
            after=cursor,
            pool=POOL,
            permit=permit,
            paused=set(),
            timeout=1,
            request=lambda *_: (200, p),
            clock=lambda: p.received,
            lake=lake,
        )[0]

    one = packet([OPEN], received=OPEN)
    assert len(collect(one, OPEN, None)) == 1
    first = version()
    next_end = OPEN + timedelta(minutes=1)
    two = packet([OPEN, next_end], received=next_end, price="3.81")
    later = collect(two, next_end, OPEN)
    assert [b.end for b in later] == [next_end]
    assert version() == first + 1
    with pytest.raises(ValueError):
        read(lake, QQ, OPEN, ("close_e4",), as_of=next_end)
    assert read(lake, QQ, OPEN, ("close_e4",), as_of=datetime.now(SH))["close_e4"] == 38100
    assert collect(two, next_end, next_end) == ()
    assert parsed == [one.raw, two.raw] and version() == first + 1
    with pytest.raises(ValueError):
        admit(lake, QQ, DAY, OPEN, packet([OPEN], received=OPEN + timedelta(seconds=30), price="3.82"),
              pool=POOL, permit=permit)
    allowed = False
    with pytest.raises(PermissionError):
        admit(lake, QQ, DAY, OPEN, one, pool=POOL, permit=permit)


def test_day_receipt_boundary_and_revoked_group(tmp_path, monkeypatch, lake_type):
    from pathlib import Path

    from prajna.data.tracked_minutes import admit

    blocked = None
    lake = lake_type.create(tmp_path / "lake", lambda src, s, t, f: t != blocked)
    ends = closes(DAY, 1)[:3]

    def save(n, seconds, price="3.8"):
        p = packet(ends[:n], received=OPEN + timedelta(seconds=seconds), price=price)
        return admit(lake, QQ, DAY, ends[n - 1], p, pool=POOL, permit=lambda *_: True)

    save(1, 0)
    v = save(3, 120)
    assert save(1, 0) == v
    with pytest.raises(ValueError, match="out-of-order"):
        save(1, 30, "3.82")
    w = save(3, 140)
    assert save(3, 140) == w
    with pytest.raises(ValueError, match="out-of-order"):
        save(3, 130, "3.82")
    blocked = ends[-1]
    original = Path.read_bytes

    def guard(p):
        if p.parent.name == "tracked":
            pytest.fail("Read before checking the full group")
        return original(p)

    monkeypatch.setattr(Path, "read_bytes", guard)
    with pytest.raises(PermissionError):
        lake.backup(tmp_path / "denied")


def test_tracked_restart_after_interrupted_commit(tmp_path, lake_type):
    from prajna.data.tracked_minutes import admit, read

    def allowed(*_):
        return True

    lake = lake_type.create(tmp_path / "lake", allowed)
    v = admit(lake, QQ, DAY, OPEN, packet([OPEN]), pool=POOL, permit=allowed)
    later = packet([OPEN], received=OPEN + 2 * FIVE, price="3.81")
    count = 0

    def interrupted(*_):
        nonlocal count
        count += 1
        if count == 3:
            raise InterruptedError
        return True

    with pytest.raises(InterruptedError):
        admit(lake, QQ, DAY, OPEN, later, pool=POOL, permit=interrupted)
    lake = lake_type(lake.root, allowed)
    assert read(lake, QQ, OPEN, ("close_e4",), as_of=datetime.now(SH))["close_e4"] == 38000
    for _ in range(2):
        assert admit(lake, QQ, DAY, OPEN, later, pool=POOL, permit=allowed) == v + 1
    assert read(lake, QQ, OPEN, ("close_e4",), as_of=datetime.now(SH))["close_e4"] == 38100

@pytest.mark.parametrize("volume", [0, 100])
def test_auction_excluded_and_lunch_separate(volume):
    from dataclasses import replace

    ends = closes(DAY, 1)
    bars = list(get(packet(ends, received=ends[-1]), now=ends[-1]))
    bars[0] = replace(bars[0], open=7, high=7, low=7, close=7, volume=volume, amount=700)
    bars[1:6] = [replace(b, amount=380) for b in bars[1:6]]
    bars[120] = replace(bars[120], volume=200)
    bars[121] = replace(bars[121], volume=300)
    grouped = five_minute(bars)
    assert tuple(b.end for b in grouped) == closes(DAY, 5)
    assert grouped[0].open == grouped[0].high == bars[1].open
    assert (grouped[0].volume, grouped[0].amount) == (500, 1900)
    assert (grouped[23].volume, grouped[24].volume) == (600, 700)
    assert grouped[0].feed != replace(QQ, minutes=5)


def test_archived_prefix_cursor_is_not_a_decision_view(tmp_path, lake_type, monkeypatch):
    from prajna.data import tracked_minutes as tracked

    allowed = True

    def permit(*_):
        return allowed

    root = tmp_path / "lake"
    lake = lake_type.create(root, permit)
    sessions = closes(DAY, 1)[:6]

    def cursor(days=(DAY,), as_of=OPEN + FIVE):
        return tracked.cursor(lake_type(root, permit), QQ, days, as_of, pool=POOL, permit=permit)

    assert cursor() is None
    tracked.admit(lake, QQ, DAY, OPEN + FIVE, packet(sessions), pool=POOL, permit=permit)
    with pytest.raises(ValueError, match="No approved"):
        tracked.read(lake, QQ, OPEN, ("close_e4",), as_of=OPEN)
    monkeypatch.setattr(tracked, "read_groups", lambda *_: pytest.fail("cursor read a price"))
    assert cursor(as_of=OPEN) == OPEN
    assert cursor() == sessions[-1]
    assert cursor((DAY - timedelta(days=3), DAY)) is None
    allowed = False
    with pytest.raises(PermissionError):
        cursor()
