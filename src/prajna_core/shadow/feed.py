"""Join a verified warmup prefix to committed observations and a new, bounded feed."""

from datetime import UTC, datetime

from prajna_core.adapters.observed_replay import ObservedPanel
from prajna_core.contracts.schema import session
from prajna_core.data.development import OBSERVED_AXIS, visible_rows
from prajna_core.data.history_build import read_history_build
from prajna_core.market.pit import (
    OBSERVED_INITIAL_AVAILABILITY,
    observed_signal_cutoff,
    session_cutoff,
)


def observations(lake, build_id, release, bundle, mode, through):
    """A feed must span the gap, not just provide the requested execution day."""
    candidate = bundle["candidate"]
    bound = candidate["data_snapshot"]["trading_calendar"][-1]
    schedule = candidate["execution_rules"]["schedule"]
    symbols = candidate["execution_rules"]["symbol_order"]
    approved = datetime.fromisoformat(release.admission_record["approved_at"])
    if mode == "replay":
        approved = observed_signal_cutoff(bound, schedule)
    else:
        if mode != "forward" or release.data_kind != "real" or through is not None:
            raise ValueError("Forward tracking requires real data and the trusted clock")
    if through is not None:
        session(through, "through")
    build, source = read_history_build(lake, build_id, observed=True)
    tables = build["rows"]
    if (
        not (release.data_kind == source["data_kind"] == build["data_kind"])
        or source["date_axis"] != OBSERVED_AXIS or source["universe"] != symbols
        or source["formal_validation_eligible"] is not False
        or tables["dividend_facts"] or tables["corporate_actions"]
        or source["calendar"][0] > bound or build["query_interval"]["start"] > bound
    ):
        raise ValueError("Supply a matching observed Build covering the frozen final session through the update")
    now = datetime.now(UTC)
    calendar = [day for day in source["calendar"] if day > bound and (through is None or day <= through)
                and (mode == "replay" or observed_signal_cutoff(day, schedule) <= now)]
    initial = [row for row in tables["raw_bars"] if row["availability_basis"] == OBSERVED_INITIAL_AVAILABILITY]
    timely = visible_rows(initial, calendar, daily=True, include_status=False, observed_clock=schedule)
    days = {row["date"]: {"date": row["date"], "bars": {}, "levels": {}} for row in timely}
    for row in visible_rows(tables["raw_bars"], calendar, daily=True, include_status=False):
        if row["date"] in days:
            days[row["date"]]["bars"][row["symbol"]] = row
    for row in tables["derived"]:
        if row["date"] in days and row["role"] == "retrospective_valuation_only":
            days[row["date"]]["levels"][row["symbol"]] = {
                "close": row["adjusted_close"], "open": row.get("adjusted_open"),
            }
    warmup, tradable = [], []
    for day in sorted(days):
        (tradable if session_cutoff(day, opening=True) > approved else warmup).append(days[day])
    return approved, warmup, tradable


def extend_panel(prefix, records):
    bars, adjustments, opens = dict(prefix.bars), dict(prefix.adjustments), dict(prefix.adjusted_opens)
    dates = list(prefix.dates)
    for observation in records:
        day = observation["date"]
        dates.append(day)
        for symbol, row in observation["bars"].items():
            bars[day, symbol] = row
            level = observation["levels"].get(symbol)
            if level:
                adjustments[day, symbol] = level["close"]
                if level["open"] is not None:
                    opens[day, symbol] = level["open"]
    return ObservedPanel(tuple(dates), prefix.symbols, bars, adjustments, opens)
