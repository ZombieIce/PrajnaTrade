"""Restricted historical execution marks and close-only decision inputs."""
from bisect import bisect_left
from datetime import date
from decimal import Decimal

from prajna.data.daily_lake import DailyLake, PriceLake

from ..clock import cutoff


def prices(root, grant, days, phase, visible):
    symbols = grant["symbols"]
    sessions = tuple(map(date.fromisoformat, days))
    etf = grant["source"] == "invented-etf"
    calendar = grant["calendar"]
    first = bisect_left(calendar, days[0])
    if days != calendar[first:first + len(days)]:
        raise ValueError("Expected a contiguous authorized window")
    field = "etf_" + phase if etf else phase + "_e4"
    fields = (field, "suspended") if etf else (field,)

    def allowed(source, symbol, day, requested):
        return (visible(symbol, day.isoformat()) and source == grant["source"] and symbol in symbols
                and day in sessions
                and requested == fields and set(fields) <= set(grant["fields"]))

    # Daily opens are historical fills only. No opening bar is sent to a decision.
    ceiling = cutoff(days[-1], phase)
    lake = (PriceLake if etf else DailyLake)(root / "lake", allowed)
    table = lake.read_pool(dict.fromkeys(symbols, sessions), fields, as_of=ceiling,
                           version=grant["version"], include_evidence=False,
                           stock_origins=dict.fromkeys(sessions, (grant["source"], grant["origin"])))
    out = {s: [] for s in symbols}
    for row in table.to_pylist():
        values = out[row["symbol"]]
        if row["origin"] != grant["origin"] or row["session"] != sessions[len(values)]:
            raise ValueError("Unexpected origin, day or price")
        if etf:
            if any(row[k+"_visible"] is None or row[k+"_visible"] > ceiling
                   or row[k+"_source"] != grant["source"] for k in fields):
                raise ValueError("Unavailable ETF field at cutoff")
            if row["suspended"] is True:
                if row[field] is not None or row[field+"_reason"] != "missing_row":
                    raise ValueError("Conflicting quote during suspension")
                values.append(None)
                continue
            if row["suspended"] is not False:
                raise ValueError("Missing trading status")
        if row[field] is None or row[field] <= 0:
            raise ValueError("Unexpected origin, day or price")
        values.append(row[field] if etf else Decimal(row[field]) / 10000)
    if any(len(values) != len(days) for values in out.values()):
        raise ValueError("Incomplete scope")
    return out
