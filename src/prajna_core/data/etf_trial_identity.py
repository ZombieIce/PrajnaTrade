"""Compact identity of a reopened private portfolio trial, not a new strategy calculation."""


def recorded_identity(report):
    fields = ("run_name", "label", "strategy_id", "status", "scope", "data_kind", "research_identity",
              "package", "symbols", "parameters", "version_id", "cycle_id", "frozen_id", "benchmark_name",
              "benchmark_includes_cash", "options", "execution", "limitations")
    row = {key: report[key] for key in fields}
    row.update({k: report[k] for k in ("in_sample", "execution_policy", "execution_basis", "benchmark_members",
                                      "cash_interest", "minimum_commission", "stamp_duty", "lot_size") if k in report})
    dates = report["development"]
    if not dates or dates[0] != report["score_start"]:
        raise ValueError("Missing or inconsistent scored interval in the original ETF receipt")
    warmup = report["warmup"]
    return {**row, "scored": [dates[0], dates[-1]], "scored_sessions": len(dates),
            "warmup": [warmup[0], warmup[-1]] if warmup else [], "warmup_sessions": len(warmup)}
