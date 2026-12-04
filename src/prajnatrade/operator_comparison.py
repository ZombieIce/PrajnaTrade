"""Benchmark metrics on an already selected common committed interval."""


def _drawdown(wealth: list[float]) -> tuple[float, int]:
    peak = wealth[0]
    worst = 0.0
    longest = underwater = 0
    for value in wealth:
        if value >= peak:
            peak, underwater = value, 0
        else:
            underwater += 1
            longest = max(longest, underwater)
            worst = min(worst, value / peak - 1)
    return worst, longest


def add_benchmark_metrics(comparison: dict, histories: dict, benchmark: str) -> None:
    """Enrich, never reselect or expand, compare_histories' chosen sample."""
    interval = comparison["common_interval"]
    curves = {}
    for rid, entry in comparison["per_version"].items():
        entry.update(
            max_underwater_sessions=None, excess_return_pp=None,
            relative_max_drawdown=None, wealth_curve=[],
        )
        if not entry.get("included") or entry.get("cumulative_return") is None:
            continue
        days = [
            day for day in histories[rid].days
            if interval["start"] <= day["date"] <= interval["end"]
        ]
        wealth = [1.0]
        for day in days[1:]:
            result = day["result"]
            if "investment" in result:
                wealth.append(wealth[-1] * (1 + result["investment"]["daily_return"]))
            else:
                wealth.append(result["nav"] / days[0]["result"]["nav"])
        entry["wealth_curve"] = [
            {"date": day["date"], "wealth_index": value}
            for day, value in zip(days, wealth, strict=True)
        ]
        entry["max_underwater_sessions"] = _drawdown(wealth)[1]
        curves[rid] = wealth
    if benchmark not in curves:
        return
    base = curves[benchmark]
    for rid, wealth in curves.items():
        entry = comparison["per_version"][rid]
        entry["excess_return_pp"] = (wealth[-1] - base[-1]) * 100
        if all(value > 0 for value in base):
            ratio = [value / reference for value, reference in zip(wealth, base, strict=True)]
            entry["relative_max_drawdown"] = _drawdown(ratio)[0]


def release_metrics(entry: dict) -> dict:
    """The dashboard-facing metric names, distinct from full-history coverage."""
    return {
        "total_return": entry.get("cumulative_return"),
        **{
            key: entry.get(key) for key in (
                "max_drawdown", "max_underwater_sessions", "excess_return_pp",
                "relative_max_drawdown",
            )
        },
        "wealth_curve": entry.get("wealth_curve", []),
    }
