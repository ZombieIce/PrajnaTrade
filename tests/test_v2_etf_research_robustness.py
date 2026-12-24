"""Synthetic operator receipts only; never execute a strategy to compare it."""

import json

import pytest
from cli_helpers import data_report
from test_v2_etf_prepare import PRICES, granted
from test_v2_etf_research_bridge import operator, raw_operator  # noqa: F401

from prajna_core.data.etf_prepare import prepare_etf_discovery
from prajna_core.data.etf_research_cycles import native_etf_discovery
from prajna_core.data.etf_research_html import render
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


def test_installed_robustness_reads_existing_receipts_only(tmp_path, capsys, operator, raw_operator):  # noqa: F811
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
        assert meta["warmup"]
        income = _trial("income", frozen["development"], window=120)
        income["execution_policy"] = {"return_basis": "gross_cash_distribution_total_return"}
        # This sealed synthetic case has no distributions in the interval;
        # the two recorded numbers may agree while the policies differ.
        for account in ("candidate", "benchmark", "buy_hold"):
            metrics = income[account]["metrics"]
            metrics["total_return"] = metrics["raw_price_return"]
        for row, warmup in (
            (_trial("monthly", frozen["development"]), frozen["warmup"]),
            (_trial("failed", frozen["development"], window=60, status="failed"), frozen["warmup"]),
            (income, frozen["warmup"]),
            (_trial("wrong-calendar", [*frozen["development"][:-1], "2099-01-01"]), frozen["warmup"]),
            (_trial("warmup-promoted", days[len(meta["warmup"]) - 1:]), meta["warmup"][:-1]),
            (_trial("longer-one", days[len(frozen["warmup"]) + 1:]), days[:len(frozen["warmup"]) + 1]),
            (_trial("longer-two", days[len(frozen["warmup"]) + 1:]), days[:len(frozen["warmup"]) + 1]),
        ):
            row.update(cycle_id=cycle, version_id=meta["version_id"], frozen_id=meta["frozen_id"], warmup=warmup)
            save(trial_path(roots, cycle, row["run_name"]), row, binding, view.checkpoint)

    args = ("etf", "compare", "--name", name, "--cycle", cycle, "--research-grant", grant, "--run", "monthly", "failed")
    opts = {"program": "prajna-discovery", "allowed": set(), "code": 3}

    html_options = {"program": "prajna-discovery", "allowed": set()}
    html = raw_operator(*args, "--robustness", "--format", "html", **html_options)
    assert html.returncode == 3, html.stderr or html.stdout
    heading = "<h2>Recorded parameter robustness</h2>"
    assert heading in html.stdout
    panel = html.stdout.split(heading, 1)[1].split("</section>", 1)[0]
    for expected in ("Scored calendar", "Annual returns", "20/60/120-session rolling returns",
                     "Insufficient scored sessions", "Parameter coverage", "25.00%", "12.50%",
                     "decision_failed", "Not observed"):
        assert expected in panel
    for forbidden in ("OMIT-SOURCE", "OMIT-FILL", "OMIT-POINT", grant, "<script"):
        assert forbidden not in html.stdout

    mixed = raw_operator(*args[:-1], "income", "--robustness", "--format", "html", **html_options)
    assert mixed.returncode == 2 and "<!doctype" not in mixed.stdout
    assert "return basis" in json.loads(mixed.stdout)["error"]
    mixed_json = operator(*args[:-1], "income", "--robustness", **{**opts, "code": 2})
    assert mixed_json == json.loads(mixed.stdout)
    wrong_period = raw_operator(*args[:-1], "wrong-calendar", "--robustness", "--format", "html", **html_options)
    assert wrong_period.returncode == 2 and "<!doctype" not in wrong_period.stdout
    assert "active frozen Development scope" in json.loads(wrong_period.stdout)["error"]
    out_of_scope = raw_operator("etf", "resume", "--name", name, "--cycle", cycle, "--research-grant", grant,
                                "--run", "wrong-calendar", "--format", "html", **html_options)
    assert out_of_scope.returncode == 2 and "scoring scope" in json.loads(out_of_scope.stdout)["error"]
    assert "<!doctype" not in out_of_scope.stdout and "2099-01-01" not in out_of_scope.stdout
    basic = raw_operator(*args, "--format", "html", **html_options)
    assert basic.returncode == 3 and heading not in basic.stdout and "<!doctype" in basic.stdout

    plain = operator(*args, **opts)
    result = operator(*args, "--robustness", **opts)
    analysis = result.pop("parameter_robustness")
    assert result == plain
    assert analysis["return_basis"] == _BASIS and analysis["scope"] == "development"
    assert analysis["observed_trials"][0]["accounts"]["candidate"]["annual"][0]["return"] == .25
    assert analysis["observed_trials"][0]["accounts"]["benchmark"]["annual"][0]["return"] == .125
    assert analysis["observed_trials"][1]["reason"] == "decision_failed"
    assert all(mark not in str(analysis) for mark in ("OMIT-SOURCE", "OMIT-FILL", "OMIT-POINT", grant))
    bad_scope = operator(*args[:-1], "wrong-calendar", "--robustness", **{**opts, "code": 2})
    assert bad_scope["error"] == "ETF receipt does not match the active frozen Development scope"
    assert "2099-01-01" not in str(bad_scope)
    shortened = operator(*args[:-1], "warmup-promoted", "--robustness", **{**opts, "code": 2})
    assert shortened["error"] == bad_scope["error"]
    longer = operator(*args[:-2], "longer-one", "longer-two", "--robustness", **{**opts, "code": 0})
    assert longer["parameter_robustness"]["scoring"]["start"] == frozen["development"][1]
    assert longer["parameter_robustness"]["scoring"]["compute_only_warmup_sessions"] == len(frozen["warmup"]) + 1
    data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", grant)
    refused = operator(*args, "--robustness", **{**opts, "code": 2})
    assert "parameter_robustness" not in refused
    revoked_html = raw_operator(*args, "--robustness", "--format", "html", **html_options)
    assert revoked_html.returncode == 2 and "<!doctype" not in revoked_html.stdout


def test_period_returns_use_only_verified_scoring_marks():
    days = ["2023-12-28", "2023-12-29"]
    for month in range(1, 7):
        days += [f"2024-{month:02d}-{day:02d}" for day in range(1, 21)]
    days += ["2025-01-02"]
    values = [100, 100] + [125] * 20 + [150] * 100 + [200]
    runs = [_trial("one", days, nav=values), _trial("two", days, window=60)]
    runs[0]["candidate"]["metrics"]["raw_price_return"] = 1.0
    comparison = compare_trials(runs, robustness=True)
    result = comparison["parameter_robustness"]
    account = result["observed_trials"][0]["accounts"]["candidate"]
    edge, inner, last = account["annual"]
    assert (edge["coverage"], edge["return"]) == ("edge_year", 0)
    assert inner == {"year": "2024", "start": "2024-01-01", "through": "2024-06-20",
                     "coverage": "interior_span", "return": .5, "reason": None}
    assert last["coverage"] == "edge_year"
    assert last["return"] == pytest.approx(1 / 3)
    points = {row["through"]: row for row in account["rolling"][0]["observations"]}
    assert points["2024-01-20"]["return"] == .25
    assert points["2024-02-20"]["return"] == pytest.approx(.2)
    assert points["2024-03-20"]["return"] == 0
    assert points["2024-03-20"]["start"] == "2024-03-01"
    assert len(account["rolling"][2]["observations"]) == 2
    assert account["rolling"][2]["observations"][0]["return"] == .5
    html = render(comparison, comparison=True)
    assert '<th scope="row">Candidate</th><td>120</td><td>2024-01-01</td><td>2024-06-20</td><td>50.00%</td>' in html
    assert result["scoring"] == {"start": days[0], "through": days[-1], "sessions": 123,
                                 "compute_only_warmup_sessions": 1}


def test_native_incomplete_nav_cannot_show_even_bounded_candidate_returns():
    days = [f"2024-01-{day:02d}" for day in range(1, 24)]
    broken = _trial("gap", days, nav=[100, None] + [125] * 21)
    broken["status"] = "partial"
    candidate = broken["candidate"]
    candidate["settled"] = False
    candidate["metrics"].update(raw_price_return=None, max_drawdown=None)
    results = compare_trials([broken, _trial("valid", days, window=60)], robustness=True)
    comparison = results["parameter_robustness"]["observed_trials"][0]["accounts"]
    unavailable, = comparison["candidate"]["rolling"][0]["observations"]
    assert unavailable["return"] is None and unavailable["reason"] == "account_not_settled"
    assert comparison["candidate"]["annual"][0]["return"] is None
    assert comparison["benchmark"]["annual"][0]["return"] == .125
    assert results["status"] == "partial"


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
    assert shows[60, "quarterly"]["status"] == "not_observed"
    assert first["adjacent_parameter_effects"] == {
        "status": "unavailable", "reason": "strategy_worker_runtime_unverified",
    }
    assert changed_code["definition"]["dependencies_hash"] == "1" * 64
    assert [row["runs"] for row in changed_code["cells"] if row["runs"]] == [["q60"]]
    assert result["observed_trials"][1] == {"run_name": "failed", "status": "failed", "reason": "decision_failed",
                                              "installed_runtime": {"status": "not_recorded"}}


@pytest.mark.parametrize("other_stamp", [None, "1" * 64, "2" * 64])
def test_installed_runtime_stamps_never_claim_same_strategy_worker_runtime(other_stamp):
    days = ["2024-01-01", "2024-01-02"]
    first = {**_trial("first", days), "validation_runtime_sha256": "1" * 64}
    other = {**_trial("other", days, window=60, nav=[100, 150]), "validation_runtime_sha256": other_stamp}
    other["candidate"]["metrics"]["raw_price_return"] = .5
    data = compare_trials([first, other], robustness=True)["parameter_robustness"]
    shown = data["observed_trials"]
    assert shown[0]["installed_runtime"] == {"status": "recorded_installed_only", "sha256": "1" * 64}
    assert shown[1]["installed_runtime"] == (
        {"status": "recorded_installed_only", "sha256": other_stamp} if other_stamp else {"status": "not_recorded"}
    )
    assert [row["accounts"]["candidate"]["annual"][0]["return"] for row in shown] == [.25, .5]
    family, = data["families"]
    assert family["adjacent_parameter_effects"] == {
        "status": "unavailable", "reason": "strategy_worker_runtime_unverified",
    }
    assert family["cells"][0]["outcomes"]["return"] == .25
    assert family["cells"][2]["outcomes"]["return"] == .5
    assert "adjacent_pairs" not in family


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


def test_missing_initial_nav_blocks_all_years_and_valid_subwindow_uses_initial_cash():
    from prajna_core.data.etf_report_dashboard import project

    days = ["2024-12-31", "2025-01-02", "2025-01-03"]
    rows = [_trial(name, days, nav=[101, 102, 103]) for name in ("one", "two")]
    for row in rows:
        row["options"].pop("initial_cash")
    compared = compare_trials(rows, robustness=True)
    assert all(a["reason"] == "initial_nav_not_recorded"
               for t in compared["parameter_robustness"]["observed_trials"] for a in t["accounts"]["candidate"]["annual"])
    views = [project(row) for row in rows]
    assert all(year[-1] is None for v in views for year in v["roles"][0]["annual"])
    html = render(compared, comparison=True, display_views=views)
    assert "initial_nav_not_recorded" in html and "初始净值未记录" in html
    for row in rows:
        detail = html.split(f'<summary>{row["run_name"]} · 研究策略', 1)[1].split("</details>", 1)[0]
        assert detail.split("</table>", 1)[0].count("<td>未记录</td>") == 2
    subwindow = _trial("subwindow", days[1:], nav=[101, 103])
    subwindow["warmup"] = days[:1]
    view = project(subwindow)
    assert view["dates"] == tuple(days[1:])
    assert round(view["roles"][0]["annual"][0][-1], 6) == .03
    assert view["roles"][0]["nav"] == [101, 103]
