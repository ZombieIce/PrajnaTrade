"""Synthetic operator receipts only; never execute a strategy to compare it."""

import pytest
from cli_helpers import data_report
from test_v2_etf_prepare import PRICES, granted
from test_v2_etf_research_bridge import operator  # noqa: F401

from prajna_core.data.etf_prepare import prepare_etf_discovery
from prajna_core.data.etf_research_cycles import native_etf_discovery
from prajna_core.data.etf_research_reports import compare_trials, save, trial_path

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
_BASIS = "unadjusted_price_only"


def _trial(name, days, *, window=20, frequency="monthly", status="completed", nav=None, code="d"):
    report = {
        "scope": "development", "data_kind": "synthetic", "version_id": "a" * 64, "cycle_id": "b" * 64,
        "frozen_id": "c" * 64, "benchmark_includes_cash": False, "warmup": ["2023-12-15"],
        "dev_calendar": days, "options": {"initial_cash": 100, "transaction_cost_bps": 1, "slippage_bps": 2},
        "score_start": days[0], "execution": "next_unadjusted_open_proxy",
        "execution_policy": {"return_basis": _BASIS}, "execution_basis": "observed_open_proxy",
        "benchmark_members": ["511260", "513300", "518880"],
        "run_name": name, "label": name, "strategy_id": "inverse", "benchmark_name": "monthly_equal_weight",
        "package": {"plugin_id": "strategy:decide", "dependencies_hash": code * 64, "parameter_digest": "e" * 64},
        "parameters": {"template": "inverse_volatility", "window": window, "frequency": frequency},
        "limitations": ["no_dividends"], "symbols": ["511260", "513300", "518880"],
        "status": status, "research_identity": "f" * 64, "private_raw": "OMIT-SOURCE",
    }
    if status == "failed":
        return {**report, "reason": "decision_failed"}
    for key, gain in (("candidate", .25), ("benchmark", .125), ("buy_hold", 0)):
        values = (nav if nav is not None else [100] * (len(days) - 1) + [100 * (1 + gain)]) if key == "candidate" else [
            100
        ] * (len(days) - 1) + [100 * (1 + gain)]
        report[key] = {
            "variant": key,
            "metrics": {"raw_price_return": gain, "max_drawdown": -.04, "turnover": 1.125,
                        "fees": 1.5, "slippage": 2.75},
            "settled": status == "completed", "fills": [{"private_raw_fill": "OMIT-FILL"}], "order_attempts": [],
            "equity_curve": [{"date": date, "nav": value, "private_raw": "OMIT-POINT"}
                             for date, value in zip(days, values, strict=True)],
        }
    return report


def test_installed_robustness_reads_existing_receipts_only(tmp_path, capsys, operator):  # noqa: F811
    roots, request = granted(tmp_path, capsys)
    frozen = prepare_etf_discovery(roots, **request)
    name, grant, cycle = request["name"], request["research_grant"], frozen["cycle_id"]
    with native_etf_discovery(roots, name, cycle, grant, allow_real_prices=True) as view:
        meta = view.metadata
        days = meta["warmup"] + meta["dev_calendar"]
        evidence = view.evidence(symbols=sorted(meta["selection"]["symbols"]), fields=list(PRICES),
                                 start=days[0], end=days[-1])
        binding = {"cycle_id": cycle, "grant_id": grant, "evidence_id": evidence["evidence_id"],
                   "version_id": meta["version_id"], "snapshot": meta["dev_snapshot_id"]}
        for row in (_trial("monthly", frozen["development"]),
                    _trial("failed", frozen["development"], window=60, status="failed")):
            row.update(cycle_id=cycle, version_id=meta["version_id"], frozen_id=meta["frozen_id"],
                       score_start=frozen["score_start"], warmup=frozen["warmup"])
            save(trial_path(roots, cycle, row["run_name"]), row, binding, view.checkpoint)

    args = ("etf", "compare", "--name", name, "--cycle", cycle, "--research-grant", grant, "--run", "monthly", "failed")
    opts = {"program": "prajna-discovery", "allowed": set(), "code": 3}
    plain = operator(*args, **opts)
    result = operator(*args, "--robustness", **opts)
    analysis = result.pop("parameter_robustness")
    assert result == plain
    assert analysis["return_basis"] == _BASIS and analysis["scope"] == "development"
    assert analysis["observed_trials"][0]["accounts"]["candidate"]["annual"][0]["return"] == .25
    assert analysis["observed_trials"][0]["accounts"]["benchmark"]["annual"][0]["return"] == .125
    assert analysis["observed_trials"][1]["reason"] == "decision_failed"
    assert all(mark not in str(analysis) for mark in ("OMIT-SOURCE", "OMIT-FILL", "OMIT-POINT", grant))
    data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", grant)
    refused = operator(*args, "--robustness", **{**opts, "code": 2})
    assert "parameter_robustness" not in refused


def test_period_returns_use_only_verified_scoring_marks_and_never_bridge_gaps():
    # Four edge dates around 2024 and enough invented dates for a 20-session
    # point at the end of April and 60-session point at the end of June.
    days = ["2023-12-28", "2023-12-29"]
    for month in range(1, 7):
        days += [f"2024-{month:02d}-{day:02d}" for day in range(1, 21)]
    days += ["2025-01-02"]
    values = [100, 100] + [125] * 20 + [None] + [150] * 99 + [200]
    # January (money raised from 100 to 125) is valid. The isolated gap
    # in February invalidates 2024 and rolling windows crossing that date.
    runs = [_trial("one", days, nav=values), _trial("two", days, window=60)]
    result = compare_trials(runs, robustness=True)["parameter_robustness"]
    account = result["observed_trials"][0]["accounts"]["candidate"]
    edge, complete_span, last = account["annual"]
    assert (edge["coverage"], edge["return"]) == ("edge_year", 0)
    assert complete_span == {"year": "2024", "start": "2024-01-01", "through": "2024-06-20",
                             "coverage": "interior_span", "return": None, "reason": "missing_nav_in_period"}
    assert last["coverage"] == "edge_year"
    assert last["return"] == pytest.approx(1 / 3)
    points = {row["through"]: row for row in account["rolling"][0]["observations"]}
    assert points["2024-01-20"]["return"] == .25
    assert points["2024-02-20"]["return"] is None
    assert points["2024-03-20"]["return"] == 0
    assert points["2024-03-20"]["start"] == "2024-03-01"
    assert len(account["rolling"][2]["observations"]) == 2
    assert all(row["return"] is None for row in account["rolling"][2]["observations"])
    assert result["scoring"] == {"start": days[0], "through": days[-1], "sessions": 123,
                                 "compute_only_warmup_sessions": 1}


def test_grid_keeps_failed_duplicate_and_absent_cells_and_never_crosses_code_versions():
    days = ["2024-01-01", "2024-01-02"]
    trials = [
        _trial("fast", days),
        _trial("failed", days, window=60, status="failed"),
        _trial("slow", days, window=120),
        _trial("q20", days, frequency="quarterly"),
        _trial("q20-duplicate", days, frequency="quarterly"),
        _trial("q60", days, window=60, frequency="quarterly", code="1"),
    ]
    result = compare_trials(trials, robustness=True)["parameter_robustness"]
    first, changed_code = result["families"]
    shows = {(row["window"], row["frequency"]): row for row in first["cells"]}
    assert shows[20, "monthly"]["status"] == "completed"
    assert shows[20, "monthly"]["outcomes"] == {
        "return": .25, "max_drawdown": -.04, "turnover": 1.125, "fees": 1.5, "slippage": 2.75,
    }
    assert shows[20, "quarterly"]["status"] == "multiple"
    assert shows[60, "monthly"]["status"] == "failed"
    assert shows[60, "quarterly"]["status"] == "not_recorded"
    assert len(first["adjacent_pairs"]) == 7
    assert all(edge["to_minus_from"]["return"] is None for edge in first["adjacent_pairs"])
    assert changed_code["definition"]["dependencies_hash"] == "1" * 64
    assert [row["runs"] for row in changed_code["cells"] if row["runs"]] == [["q60"]]
    assert result["observed_trials"][1] == {"run_name": "failed", "status": "failed", "reason": "decision_failed"}

    defined = _trial("defined", days, window=60, nav=[100, 150])
    defined["candidate"]["metrics"].update(raw_price_return=.5, max_drawdown=-.1, turnover=1.875, fees=2.5)
    family, = compare_trials([trials[0], defined], robustness=True)["parameter_robustness"]["families"]
    edge = family["adjacent_pairs"][0]
    assert edge["from"] == {"window": 20, "frequency": "monthly", "status": "completed"}
    assert edge["to"] == {"window": 60, "frequency": "monthly", "status": "completed"}
    assert edge["to_minus_from"] == pytest.approx(
        {"return": .25, "max_drawdown": -.06, "turnover": .75, "fees": 1, "slippage": 0},
    )


@pytest.mark.parametrize(("change", "expected"), [
    ({"version_id": "9" * 64}, "data version"),
    ({"score_start": "2024-01-02"}, "scoring start"),
    ({"execution_policy": {"return_basis": "gross_cash_distribution_total_return"}}, "return basis"),
    ({"options": {"transaction_cost_bps": 3}}, "costs"),
    ({"benchmark_members": ["511260"]}, "control membership"),
])
def test_incomparable_receipts_are_refused_before_robustness(change, expected):
    days = ["2024-01-01", "2024-01-02"]
    high = {**_trial("higher", days, window=60), **change}
    with pytest.raises(ValueError, match=expected):
        compare_trials([_trial("lower", days), high], robustness=True)
