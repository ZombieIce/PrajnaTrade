"""Restrict an App-approved Discovery grant without changing the source snapshot."""

from copy import deepcopy


def narrow(grant, *, start=None, end=None, symbols=None, period=None) -> dict:
    if "discovery" not in grant["modes"]:
        raise PermissionError("Development access required")
    approved = grant["period"]
    if period is None:
        period = approved
    if type(period) is not int or not 1 <= period <= approved:
        raise ValueError("Expected a positive period within the approved warmup")

    days = grant["calendar"]
    first = approved if start is None else days.index(start, approved)
    last = len(days) - 1 if end is None else days.index(end, approved)
    if first > last:
        raise ValueError("Empty development window")

    pool = grant["symbols"] if symbols is None else symbols
    if (not isinstance(pool, (list, tuple)) or not pool or not all(isinstance(s, str) for s in pool)
            or len(set(pool)) != len(pool) or not set(pool) <= set(grant["symbols"])):
        raise ValueError("Expected distinct approved symbols")
    return deepcopy({**grant, "calendar": days[first - period:last + 1],
                     "period": period, "symbols": sorted(pool)})
