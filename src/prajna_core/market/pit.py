"""Point-in-time cutoffs shared by Development and the ETF data path."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

_SHANGHAI = ZoneInfo("Asia/Shanghai")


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
