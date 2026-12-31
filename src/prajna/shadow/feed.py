"""Observation-only gap repair. The lake owns the cursor and every retained revision."""

import fcntl
import os
from contextlib import contextmanager

from prajna.data.pool_minutes import poll
from prajna.data.tracked_minutes import cursor


@contextmanager
def _round(lake):
    # Admission obtains the lake root writer separately. Serialize only observers
    # across cursor, request and publication on the lake facts directory.
    lake.data.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(lake.data, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def resume(lake, provider):
    """Explicit operator release. A restart alone never clears a source pause."""
    with _round(lake), lake.writer(), lake.connect() as db:
        if ("tracked_pauses",) in db.execute("show tables").fetchall():
            db.execute("delete from tracked_pauses where provider=?", [provider])


def observe(lake, feed, days, as_of, *, pool, permit, request, paused, timeout, clock=None):
    """One bounded attempt at the earliest gap; an observation never advances an account."""
    with _round(lake):
        after = cursor(lake, feed, days, as_of, pool=pool, permit=permit)
        with lake.connect() as db:
            if (("tracked_pauses",) in db.execute("show tables").fetchall() and db.execute(
                    "select 1 from tracked_pauses where provider=?", [feed.provider]).fetchone()):
                paused.add(feed.provider)
        bars, attempt = poll(feed, days, as_of, after=after, pool=pool, permit=permit,
                             request=request, paused=paused, timeout=timeout, clock=clock, lake=lake)
        if attempt.get("reason") == "rate_limited":
            with lake.writer(), lake.connect() as db:
                db.execute("begin")
                db.execute("create table if not exists tracked_pauses (provider varchar)")
                db.execute("insert into tracked_pauses values (?)", [feed.provider])
                db.execute("commit")
        return dict(attempt, previous=after, added=len(bars))


def refresh(root, names, *, lake, feeds, days, as_of, permit, request, paused, timeout, paired=False, clock=None):
    """Operator-driven observation round. HTTP GET never enters the admission path."""
    from datetime import UTC, datetime

    from ..data.tracked_minutes import read
    from .dashboard import snapshot

    attempts = {}
    pool = set(feeds.values())

    def quote(symbol):
        feed = feeds[symbol]
        if feed.symbol != symbol:
            raise PermissionError("Wrong observation symbol")
        result = attempts[symbol] = observe(lake, feed, days, as_of, pool=pool, permit=permit,
                                             request=request, paused=paused, timeout=timeout, clock=clock)
        if result["status"] not in ("observed", "current"):
            raise ValueError("Pending observation")
        end = result.get("through", result["previous"])
        if not end or permit(feed, end.date()) is not True:
            raise PermissionError("Unavailable observation")
        mark = read(lake, feed, end, ("close_e4",), as_of=clock() if clock else datetime.now(UTC))
        return end, mark["close_e4"]

    return snapshot(root, names, paired=paired, quote=quote), attempts


def _minutes(workspace, name, etf, day=None):
    from datetime import date

    from ..app import _identity_code
    from ..data.pool_minutes import Feed
    from ..data.tracked_minutes import _source

    if etf:
        from ..etf_window import load_window
    else:
        from ..stock_window import load_window

    window = load_window(workspace, name, mode="shadow")
    study = window["study"]
    config = study.get("minute_feeds")
    if not isinstance(config, dict):
        raise PermissionError("No minute permission")
    feeds = {code: Feed(symbol=code, **options) for code, options in config.items()}
    if not feeds or not feeds.keys() <= {_identity_code(s) for s in window["symbols"]}:
        raise PermissionError("Missing or unapproved minute feeds")
    days = tuple(map(date.fromisoformat, study.get("shadow_calendar", window["development"])))
    if not days or days != tuple(sorted(set(days))) or str(days[0]) != window["development"][0]:
        raise ValueError("Invalid minute calendar")
    if day and day not in days:
        raise PermissionError("Outside the Shadow calendar")
    current = window
    if day and "shadow_calendar" in study and day != days[0]:
        current = load_window(workspace, name + "-" + day.strftime("%Y%m%d"), mode="shadow")
        if current["development"] != [str(day)] or current["study"] != study or current["symbols"] != window["symbols"]:
            raise PermissionError("Changed daily minute scope")
    sources = {code: _source(feed) for code, feed in feeds.items()}

    def scope(source, symbol, end, fields):
        return source == sources.get(symbol) and end.date() in days

    def permit(feed, day):
        if current is not window:
            current.check()
        window.check()
        return feeds.get(feed.symbol) == feed and day in days

    return current, feeds, days, scope, permit


def repair(workspace, name, *, etf=False, as_of, request, paused, timeout, clock=None):
    """An explicit operator request may repair one gap per authorized feed."""
    from ..data.daily_lake import DailyLake

    _, feeds, days, scope, permit = _minutes(workspace, name, etf)
    lake = DailyLake(workspace / "PrajnaData", scope)
    pool = set(feeds.values())
    return {code: observe(lake, feed, days, as_of, pool=pool, permit=permit, request=request,
                          paused=paused, timeout=timeout, clock=clock) for code, feed in feeds.items()}


def marks(workspace, name, etf, symbols, day, as_of, cache):
    """A board read can only consult the approved contiguous prefix for this opening."""
    from datetime import date

    from ..data.tracked_minutes import read
    from ..stock_window import _offline, _ReadOnlyLake, offline

    session = date.fromisoformat(day)
    window, feeds, _, scope, permit = _minutes(workspace, name, etf, session)
    lake = _ReadOnlyLake(workspace / "PrajnaData", scope)
    version = _offline(lake.catalog)
    keys = {code: (feeds[code], session, version) for code in symbols}
    pending = {}
    if any(k not in cache for k in keys.values()):
        with offline(lake, workspace, window):
            for key in keys.values():
                if key in cache:
                    continue
                feed = key[0]
                end = cursor(lake, feed, (session,), as_of, pool=set(feeds.values()), permit=permit)
                if not end:
                    raise ValueError("Missing minute prefix")
                mark = read(lake, feed, end, ("close_e4",), as_of=as_of)
                pending[key] = end, mark["close_e4"]
    if _offline(lake.catalog) != version or not all(permit(key[0], session) for key in keys.values()):
        raise PermissionError("Changed minute authority")
    cache.update(pending)
    return {code: cache[key] for code, key in keys.items()}


def repair_local(workspace, name, *, etf=False, as_of):
    """Use an already received, owner-provided packet. No provider fallback."""
    import json
    from datetime import date, datetime

    from ..data.pool_minutes import Packet
    from ..data.stock_terms import open_existing_directory, read_local_packet_at
    from ..stock_window import _direct

    def local(feed, day, timeout):
        directory = workspace / ".prajna" / "minutes" / name / feed.symbol
        try:
            fd = open_existing_directory(directory)
            try:
                if os.fstat(fd).st_mode & 0o077:
                    raise PermissionError("Expected private minute receipts")
                filename = day.isoformat() + ".json"
                if _direct(directory / filename).st_mode & 0o077:
                    raise PermissionError("Expected a private minute packet")
                item = json.loads(read_local_packet_at(fd, filename, "minute"))
            finally:
                os.close(fd)
        except (OSError, KeyError, TypeError) as exc:
            raise ValueError("Unavailable minute packet") from exc
        if not isinstance(item, dict) or set(item) != {"received", "sha256", "raw"} or not all(
                isinstance(value, str) for value in item.values()):
            raise ValueError("Invalid minute packet")
        return 200, Packet(item["raw"].encode(), item["sha256"], datetime.fromisoformat(item["received"]))

    attempts = repair(workspace, name, etf=etf, as_of=as_of, request=local, paused=set(), timeout=1)
    return {code: {k: v.isoformat() if isinstance(v, date) else v for k, v in result.items()}
            for code, result in attempts.items()}
