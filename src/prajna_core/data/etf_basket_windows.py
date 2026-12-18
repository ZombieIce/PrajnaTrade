"""Calendar compatibility for historical Discovery; never reads a price or computes a new cut."""

from prajna_core.data.daily_cycles import CycleProtectionError
from prajna_core.data.etf_research_cycle_plan import scoped_sessions


def inherited_sessions(original_calendar, current_calendar, opened, selection):
    """Both inputs are authenticated calendars. Compare exchange status even on closed days."""
    source = {r["date"]: r["open_exchanges"] for r in original_calendar}
    current = {r["date"]: r["open_exchanges"] for r in current_calendar}
    overlap = source.keys() & current.keys()
    if not overlap or any(source[d] != current[d] for d in overlap if selection["start"] <= d <= selection["end"]):
        raise CycleProtectionError("Conflicting ETF calendar in the overlapping interval")
    authorized = set(scoped_sessions(current_calendar, selection))
    return [d for d in opened if d in overlap and d in authorized]


def parent_candidates(records, owners, from_study):
    """Never choose between independent cuts; offer human study names for ambiguity."""
    owned = [r for r in records if r["authorization"]["workspace_ref"] in owners
             and r["authorization"]["purpose"] == "historical_discovery"]
    if from_study:
        return [r for r in owned if r["name"] == from_study]
    ancestors = {r["authorization"].get("inherit_cycle") for r in owned}
    return [r for r in owned if r["cycle_id"] not in ancestors]
