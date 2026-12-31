"""Phase gates for daily evidence under an App-verified Shadow grant."""

from bisect import bisect_left
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

_SHANGHAI = ZoneInfo("Asia/Shanghai")
# The daily packet first proves the historical opening fill after market close.
_CUTOFF = {"open": time(15, 1), "close": time(15, 31)}


def cutoff(day: str, phase: str) -> datetime:
    session = date.fromisoformat(day)
    if session.isoformat() != day or phase not in _CUTOFF:
        raise ValueError("Expected an ISO session and an open or close phase")
    return datetime.combine(session, _CUTOFF[phase], _SHANGHAI)


def due(grant: dict, now: datetime, day: str, phase: str) -> str:
    """Only a visible close on the same Shanghai day can request a decision."""
    if now.utcoffset() is None:
        raise ValueError("Expected an aware Shadow clock")
    visible = cutoff(day, phase)
    days = grant["calendar"]
    index = bisect_left(days, day, lo=grant["period"])
    if ((grant["kind"] != "synthetic" and grant.get("time_basis") != "point_in_time") or "shadow" not in grant["modes"]
            or index >= len(days) or days[index] != day):
        raise PermissionError("Outside Shadow scope")
    local = now.astimezone(_SHANGHAI)
    if local < visible:
        return "wait"
    if phase == "open" or local.date() > visible.date():
        return "settle"
    return "ready"
