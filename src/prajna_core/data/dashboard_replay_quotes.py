"""Dated artificial quotes for the local drill only. No socket, clock or writes."""
from datetime import date, timedelta
from functools import lru_cache
from math import sin

from prajna_core.data.etf_valuation import portfolio_panel
from prajna_core.market.pit import observed_signal_clock

SAMPLE_DAYS = tuple((date(2026, 11, 2) + timedelta(days=i)).isoformat() for i in range(54) if i % 7 < 5)
SAMPLE_SYMBOLS = (
    "159980", "159981", "159985", "510360", "510880", "511010",
    "511260", "512100", "513300", "513500", "513520", "518880",
)


def _price(j, symbol, i):
    bases = (2.5, 1.2, 1.6, 3.7, 3.1, 125, 135, 5.8, 2.4, 2.1, 1.1, 7.5)
    if i < 0:
        return bases[j]
    trend = (.0004 + (j % 4 - 1) * .0003) * i
    close = round(bases[j] * (1 + trend + .009 * sin(i / 3 + j) + .005 * sin(i * 1.7)), 3)
    if i == len(SAMPLE_DAYS) - 1:
        close = round(close * {"518880": 1.06, "511010": .97}.get(symbol, 1), 3)
    return close


@lru_cache(maxsize=4)
def sample_panel(days, *, opening=False):
    """Expose only the requested sample dates and the published fields."""
    rows = []
    for j, symbol in enumerate(SAMPLE_SYMBOLS):
        for day in days:
            i = SAMPLE_DAYS.index(day)
            fields = [("etf_open", str(_price(j, symbol, i-1))), ("suspended", False)]
            if not opening or day != days[-1]:
                fields.append(("etf_close", str(_price(j, symbol, i))))
            for field, value in fields:
                hour = "15:00" if field == "etf_close" else "09:30"
                stamp = f"{day}T{hour}:00+08:00"
                rows.append({
                    "session": day, "symbol": symbol, "field": field, "grade": "L1",
                    "record_id": f"sample:{day}:{symbol}:{field}", "effective_at": stamp,
                    "release": {"upper": stamp}, "value": value,
                })
    return portfolio_panel(
        {"data_kind": "synthetic", "dev_calendar": list(days), "observations": rows, "clock": observed_signal_clock()},
        symbols=SAMPLE_SYMBOLS, prehistory=(),
    )


def sample_quotes(day):
    i = SAMPLE_DAYS.index(day)
    return {s: _tick(s, _price(j, s, i-1), day) for j, s in enumerate(SAMPLE_SYMBOLS)}


def _tick(symbol, close, day):
    price = round(float(close) * (1 + ((int(symbol) * 19 % 31) - 12) / 1000), 3)
    stamp = day+"T14:30:00+08:00"
    return {"price": price, "at": stamp, "received_at": stamp, "status": "ok"}


def dated_quotes(rows):
    quotes = {}
    for row in rows:
        if row.get("data_kind") != "synthetic" or len(row.get("curve", [])) < 2:
            continue
        prior, last = row["curve"][-2:]
        for symbol, close in prior.get("closes", {}).items():
            if symbol in quotes or not close:
                continue
            # A separate deterministic intraday tick, independent of the later close.
            quotes[symbol] = _tick(symbol, close, last["date"])
    return quotes


# The ordinary daily archive has no certified opening. This separate fixed
# publication sequence belongs exclusively to the dated offline demonstration.
MONTH_ANCHOR = "2026-11-24"
MONTH_REFERENCE = SAMPLE_DAYS[SAMPLE_DAYS.index(MONTH_ANCHOR) - 1]
MONTH_PHASES = (MONTH_REFERENCE + "T15:00",) + tuple(
    day + suffix for day in SAMPLE_DAYS if MONTH_ANCHOR <= day <= "2026-12-02"
    for suffix in ("T09:30", "T15:00")
)


def published_sample_through():
    """Last published phase in the fixed sample. Refreshes never advance time."""
    return MONTH_PHASES[-1]
