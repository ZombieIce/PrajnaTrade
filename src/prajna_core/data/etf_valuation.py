"""ETF valuation is not a market quote. Keep the native execution panel intact."""

from dataclasses import dataclass

from prajna_core.data.etf_events import session_issue
from prajna_core.data.etf_threshold import FixedPanel, daily_panel
from prajna_core.data.etf_threshold_model import assumed_daily_cell
from prajna_core.market.pit import available_by, observed_signal_cutoff, session_cutoff


@dataclass(frozen=True, kw_only=True)
class PortfolioPanel(FixedPanel):
    marks: dict
    flags: dict

    def mark(self, symbol, index, cutoff):
        opening = cutoff == session_cutoff(self.dates[index], opening=True)
        if opening and not index:
            return super().mark(symbol, index, cutoff)
        return self.marks[self.dates[index - int(opening)], symbol]


def _status(row, cutoff, modeled):
    if row is None or row.get("unit", "flag") != "flag" or not available_by(row["effective_at"], cutoff):
        return None
    if ((modeled and assumed_daily_cell(row))
            or (row["grade"] in ("L1", "L2") and available_by(row["release"]["upper"], cutoff))):
        return row["value"]
    return None


def portfolio_panel(projection, *, symbols, prehistory):
    raw = daily_panel(projection, symbols=symbols, prehistory=prehistory, modeled=projection["data_kind"] == "real")
    status = {(r["session"], r["symbol"]): r for r in projection["observations"] if r["field"] == "suspended"}
    marks, flags = {}, {}
    for symbol in symbols:
        previous = source = age = None
        for day in (*raw.prehistory, *raw.dates):
            key = day, symbol
            bar = raw.bars[key]
            cutoff = observed_signal_cutoff(day, projection["clock"])
            issue = session_issue(
                has_open=raw.evidence[key]["open"] is not None, has_close=bar["close"] is not None,
                suspended=_status(status.get(key), cutoff, raw.modeled), has_previous=previous is not None,
                event=None,
            )
            if issue:
                flags.setdefault(day, {})[symbol] = issue
            if issue == "confirmed_halt":
                age += 1
            else:
                previous = bar["close"]
                source, age = (day, 0) if previous else (None, None)
            marks[key] = {"source_date": source, "age_observed_days": age, "price": previous, "adjusted_close": None}
    return PortfolioPanel(**vars(raw), marks=marks, flags=flags)
