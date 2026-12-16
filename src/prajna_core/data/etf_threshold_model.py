"""L3 daily prices are assumptions about a model, not original release or fill evidence."""

from datetime import datetime

from prajna_core.market.pit import available_by, session_cutoff

L3_OPEN = "l3_reported_daily_open_proxy"


def assumed_daily_cell(row):
    """Admit only the provider's checked price-exploration assumption, never generic L3."""
    return (row is not None and row["grade"] == "L3" and row["reason"] == "daily_price_exploration_assumption"
            and row["state"] == "observed" and row["revision"] is None and row["replaces"] is None
            and row["source"] == "baostock-public-daily"
            and row["release"] == {
                "kind": "exploratory_assumption", "lower": None, "upper": None,
                "precision": "unknown", "basis": "daily_bar_after_close_for_exploration",
            })


def modeled_open(opening, status, day):
    """Use a checked reported opening quote; do not infer opening eligibility from EOD."""
    cutoff = session_cutoff(day, opening=True)
    # Only a contemporaneously known halt, or contradictory whole-session
    # source data, can veto this proxy; neither makes EOD a 09:30 observation.
    if (status is not None and status["field"] == "suspended" and status["unit"] == "flag" and status["value"] is True
            and ((status["grade"] in ("L1", "L2") and available_by(status["effective_at"], cutoff)
                  and available_by(status["release"]["upper"], cutoff)) or assumed_daily_cell(status))):
        return "known_suspended_or_conflicting_daily_quote"
    if (not assumed_daily_cell(opening) or opening["field"] != "etf_open" or opening["unit"] != "CNY/unit"
            or datetime.fromisoformat(opening["effective_at"]) != cutoff):
        return "reported_open_missing_or_not_admitted"
    return None
