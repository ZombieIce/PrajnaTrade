"""Observation only. No execution, decision, account, polling or network defaults."""

import hashlib
import json
import re
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from decimal import Decimal
from http.client import HTTPException, RemoteDisconnected
from time import monotonic, sleep
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class Feed:
    provider: str
    symbol: str
    minutes: int
    market: str
    volume_unit: int


@dataclass(frozen=True)
class Packet:
    raw: bytes
    sha256: str
    received: datetime


@dataclass(frozen=True)
class Bar:
    feed: Feed
    end: datetime
    received: datetime
    origin: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    amount: Decimal | None

    def timely(self, tolerance):
        return timedelta(0) <= self.received - self.end <= tolerance


def closes(day, minutes):
    """The caller supplies an exchange-verified full trading day."""
    if minutes not in (1, 5):
        raise ValueError("Unsupported period")
    start = datetime.combine(day, time(9, 30), SH)
    offsets = (
        *range(0 if minutes == 1 else minutes, 121, minutes),
        *range(210 + minutes, 331, minutes),
    )
    return tuple(start + timedelta(minutes=m) for m in offsets)


def _rows(feed, raw):
    data = json.loads(raw, parse_float=Decimal)
    code, exchange = feed.symbol.split(".")
    if feed.provider == "qq" and data.get("code") == 0:
        token = {"XSHG": "sh", "XSHE": "sz"}[exchange] + code
        section = data["data"][token]
        key = "m" + str(feed.minutes)
        if key not in section:
            raise ValueError("Wrong quote period")
        for row in section[key]:
            stamp = datetime.strptime(row[0], "%Y%m%d%H%M").replace(tzinfo=SH)
            yield stamp, (row[1], row[3], row[4], row[2], row[5], None)
    elif feed.provider == "ths" and data.get("status_code") == 0:
        (quote,) = data["data"]["quote_data"]
        if (
            quote["code"] != code
            or str(quote["market"]) != feed.market
            or quote.get("delay") is not False
            or quote["data_fields"] != ["1", "7", "8", "9", "11", "13", "19"]
        ):
            raise ValueError("Unverified quote fields or delay")
        for ms, *values in quote["value"]:
            if type(ms) is not int or ms % 60000:
                raise ValueError("Invalid bar time")
            yield datetime.fromtimestamp(ms // 1000, SH), values
    else:
        raise ValueError("Unavailable or unsupported feed")


def checked_bar(feed, end, received, origin, values):
    op, hi, lo, cl, vol, amount = (Decimal(v) if v is not None else None for v in values)
    vol *= feed.volume_unit
    if (
        not all(v.is_finite() for v in (op, hi, lo, cl, vol))
        or not 0 < lo <= min(op, cl) <= max(op, cl) <= hi
        or vol < 0
        or vol != vol.to_integral_value()
        or (amount is not None and (not amount.is_finite() or amount < 0))
    ):
        raise ValueError("Invalid bar")
    return Bar(feed, end, received, origin, op, hi, lo, cl, vol, amount)


def authorize(feed, day, pool, permit):
    """Read one explicitly attested response. Never roll back to an earlier closed bar."""
    if (
        feed not in pool
        or feed.provider not in {"qq", "ths"}
        or not re.fullmatch(r"[0-9]{6}\.(XSHG|XSHE)", feed.symbol)
        or feed.volume_unit not in (1, 100)
        or (feed.provider == "ths" and feed.volume_unit != 1)
        or permit(feed, day) is not True
    ):
        raise PermissionError("Unapproved tracking feed")


def observe(feed, day, as_of, *, pool, load, permit):
    authorize(feed, day, pool, permit)
    if as_of.utcoffset() is None:
        raise ValueError("Expected timezone")
    expected = tuple(t for t in closes(day, feed.minutes) if t <= as_of)
    if not expected:
        raise ValueError("No completed bars")
    packet = load(feed)
    return decode(feed, day, as_of, packet, permit, expected, as_of)


def decode(feed, day, as_of, packet, permit, expected, received_by):
    if packet.received.utcoffset() is None or not expected[-1] <= packet.received <= received_by:
        raise ValueError("Wrong observation time")
    if hashlib.sha256(packet.raw).hexdigest() != packet.sha256:
        raise ValueError("Response digest mismatch")
    bars = tuple(
        checked_bar(feed, t, packet.received, packet.sha256, values)
        for t, values in _rows(feed, packet.raw)
        if t.date() == day and t <= as_of
    )
    if tuple(b.end for b in bars) != expected:
        raise ValueError("Incomplete or duplicate minute coverage")
    if permit(feed, day) is not True:
        raise PermissionError("Tracking permission expired")
    return bars


def five_minute(bars):
    """Aggregate complete one-minute sessions, keeping the 09:30 auction separate."""
    first = bars[0]
    day = first.end.astimezone(SH).date()
    if (
        first.feed.minutes != 1
        or any(b.feed != first.feed or b.origin != first.origin for b in bars)
        or tuple(b.end for b in bars) != closes(day, 1)[: len(bars)]
    ):
        raise ValueError("Expected one consistent minute series")
    feed = replace(first.feed, provider=first.feed.provider + ":1to5", minutes=5, volume_unit=1)
    result = []
    for i, end in enumerate(closes(day, 5)):
        if end > bars[-1].end:
            break
        block = bars[i * 5 + 1 : i * 5 + 6]
        active = [b for b in block if b.volume > 0]
        if not active:
            raise ValueError("No observed trade in interval")
        amount = None if any(b.amount is None for b in block) else sum(b.amount for b in block)
        result.append(
            Bar(
                feed,
                end,
                max(b.received for b in block),
                first.origin,
                active[0].open,
                max(b.high for b in active),
                min(b.low for b in active),
                active[-1].close,
                sum(b.volume for b in block),
                amount,
            )
        )
    return tuple(result)


def differences(left, right):
    if (
        not left
        or len(left) != len(right)
        or any(
            (x.feed.symbol, x.feed.minutes, x.end) != (y.feed.symbol, y.feed.minutes, y.end)
            for x, y in zip(left, right, strict=True)
        )
    ):
        raise ValueError("Unaligned series")
    result = {}
    for name in ("open", "high", "low", "close", "volume", "amount"):
        pairs = [(getattr(a, name), getattr(b, name)) for a, b in zip(left, right, strict=True)]
        result[name] = (
            None if any(None in pair for pair in pairs) else sum(a != b for a, b in pairs)
        )
    return result


def bounded_request(request, source, timeout, paused, attempt):
    """One source per attempt. Explicitly resume after rate limiting."""
    if source in paused:
        attempt.update(status="paused", reason="source_paused")
        return None
    delays = []
    attempt["backoff_seconds"] = delays
    for delay in (0.1, 0.2, None):
        started = monotonic()
        try:
            status, raw = request()
            if status == 200:
                return raw
            if status == 429:
                paused.add(source)
                attempt.update(status="paused", reason="rate_limited")
                return None
            if status not in (408, 500, 502, 503, 504):
                raise ValueError(f"Unexpected collector status {status}")
            failure = f"http_{status}"
        except PermissionError:
            raise
        except (OSError, RemoteDisconnected) as exc:
            elapsed = monotonic() - started
            failure = (
                "timeout" if isinstance(exc, TimeoutError) or elapsed >= timeout else "disconnected"
            )
        except HTTPException as error:
            raise ValueError("Malformed collector response") from error
        if delay is None:
            attempt.update(status="unavailable", reason=failure)
            return None
        delays.append(delay)
        sleep(delay)


def poll(
    feed, days, as_of, *, after, pool, permit, request, paused, timeout, clock=None, lake=None
):
    """One synchronous observation. After is the consumer's contiguous committed prefix."""
    if feed not in pool:
        raise PermissionError("Unapproved tracking feed")
    if (
        not days
        or tuple(sorted(set(days))) != days
        or as_of.utcoffset() is None
        or timeout <= 0
        or (
            after is not None
            and (
                after.utcoffset() is None
                or after > as_of
                or after.astimezone(SH).date() not in days
                or after not in closes(after.astimezone(SH).date(), feed.minutes)
            )
        )
    ):
        raise ValueError("Invalid calendar or observation cursor")
    for day in days:
        if after is not None and day < after.astimezone(SH).date():
            continue
        due = [t for t in closes(day, feed.minutes) if t <= as_of and (after is None or after < t)]
        if not due:
            continue
        break
    else:
        return (), {"status": "current"}
    authorize(feed, day, pool, permit)
    attempt = {"day": day, "through": due[-1]}

    def fetch():
        if permit(feed, day) is not True:
            raise PermissionError("Tracking permission expired")
        return request(feed, day, timeout)

    packet = bounded_request(fetch, feed.provider, timeout, paused, attempt)
    if packet is None:
        if "status" not in attempt:
            raise ValueError("Missing successful response")
        return (), attempt
    received_by = clock() if clock else datetime.now(SH)
    if lake is None:
        expected = tuple(t for t in closes(day, feed.minutes) if t <= as_of)
        bars = decode(feed, day, as_of, packet, permit, expected, received_by)
    else:
        from prajna.data.tracked_minutes import admit_prefix

        _, bars = admit_prefix(lake, feed, day, as_of, packet, pool=pool, permit=permit,
                               received_by=received_by)
        authorize(feed, day, pool, permit)
    attempt.update(status="observed", received=bars[-1].received, origin=bars[-1].origin)
    return bars[-len(due) :], attempt
