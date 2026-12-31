"""L3 daily prices are assumptions about a model, not original release or fill evidence."""


def assumed_daily_cell(row):
    """Admit only the provider's checked price-exploration assumption, never generic L3."""
    return (row is not None and row["grade"] == "L3" and row["reason"] == "daily_price_exploration_assumption"
            and row["state"] == "observed" and row["revision"] is None and row["replaces"] is None
            and row["source"] == "baostock-public-daily"
            and row["release"] == {
                "kind": "exploratory_assumption", "lower": None, "upper": None,
                "precision": "unknown", "basis": "daily_bar_after_close_for_exploration",
            })
