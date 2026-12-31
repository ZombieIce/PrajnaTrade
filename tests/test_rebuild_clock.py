from datetime import datetime

import pytest

from prajna.clock import cutoff, due

DAY = "2025-03-31"
GRANT = dict(kind="synthetic", modes=["shadow"], period=1, calendar=["2025-03-28", DAY])


@pytest.mark.parametrize(("stamp", "opening", "closing"), [
    ("2025-03-28T16:00:00+08:00", "wait", "wait"),
    ("2025-03-31T09:30:00+08:00", "wait", "wait"),
    ("2025-03-31T15:00:59+08:00", "wait", "wait"),
    ("2025-03-31T07:01:00Z", "settle", "wait"),
    ("2025-03-31T15:30:59+08:00", "settle", "wait"),
    ("2025-03-31T15:31:00+08:00", "settle", "ready"),
    ("2025-03-31T15:59:59Z", "settle", "ready"),
    ("2025-03-31T16:00:00Z", "settle", "settle"),
])
def test_synthetic_daily_bar_and_shanghai_rollover(stamp, opening, closing):
    now = datetime.fromisoformat(stamp)
    assert due(GRANT, now, DAY, "open") == opening
    assert due(GRANT, now, DAY, "close") == closing


def test_fixed_visibility_and_invalid_requests():
    assert cutoff(DAY, "open").isoformat() == DAY + "T15:01:00+08:00"
    assert cutoff(DAY, "close").isoformat() == DAY + "T15:31:00+08:00"
    now = cutoff(DAY, "close")
    with pytest.raises(ValueError):
        due(GRANT, now.replace(tzinfo=None), DAY, "close")
    with pytest.raises(ValueError):
        due(GRANT, now, DAY, "other")
    for day in ("2025-03-28", "2025-03-30", "2025-04-01"):
        with pytest.raises(PermissionError):
            due(GRANT, now, day, "close")
    for change in (dict(kind="real"), dict(modes=["discovery"])):
        with pytest.raises(PermissionError):
            due(GRANT | change, now, DAY, "close")
