"""Point-in-time cutoffs shared by Development and the ETF data path."""

import re
from collections.abc import Mapping
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

_SHANGHAI = ZoneInfo("Asia/Shanghai")
OBSERVED_INITIAL_AVAILABILITY = "assumed_initial_settlement"


def observed_signal_clock(schedule: Mapping | None = None) -> dict[str, str]:
    """Normalize the observed strategy clock; neither date nor timezone may shift the session."""
    policy = schedule or {}
    cutoff = policy.get("signal_cutoff", "15:31")
    timezone = policy.get("signal_timezone", _SHANGHAI.key)
    if (timezone != _SHANGHAI.key or not isinstance(cutoff, str)
            or re.fullmatch(r"(?:1[5-9]|2[0-3]):[0-5][0-9]", cutoff) is None):
        raise ValueError("Observed signals require a Shanghai after-close cutoff (15:00–23:59 Asia/Shanghai)")
    return {"signal_cutoff": cutoff, "signal_timezone": timezone}


def observed_signal_cutoff(day: str, clock: Mapping) -> datetime:
    """The aware same-date instant from a checked, frozen observed signal clock."""
    return datetime.combine(date.fromisoformat(day), time.fromisoformat(clock["signal_cutoff"]), _SHANGHAI)


def session_cutoff(day: str, *, opening: bool = False) -> datetime:
    """Market open for an execution input; end of session for a research row."""
    return datetime.combine(date.fromisoformat(day), time(9, 30) if opening else time.max, _SHANGHAI)


def available_by(stamp: str | None, cutoff: datetime) -> bool:
    """A missing timestamp cannot prove timely availability."""
    if stamp is None:
        return False
    seen = datetime.fromisoformat(stamp)
    if seen.tzinfo is None:
        raise ValueError("row availability must include a timezone")
    return seen <= cutoff
