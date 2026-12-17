"""Opt-in synthetic 5-ETF research acceptance, distinct from the native 3-ETF CLI test.

Run: python -m pytest -q -m isolation tests/acceptance_external_etf_matrix.py
No fetches, private data, research grants, Validation, or ranking by invented returns.
"""

import json
import runpy
from math import fsum

import pytest
from test_v2_etf_external_strategy import (
    EXAMPLE,
    FIVE,
    assert_mix,
    external,
    sessions,
    synthetic_prices,
)
from test_v2_etf_portfolio import projection
from test_v2_observed_discovery import MACOS

from prajna_core.data.etf_portfolio import run_portfolio
from prajna_core.registry.compute import prepare_environment
from prajna_core.registry.portfolio import preview_portfolio_package

pytestmark = [pytest.mark.isolation, MACOS]


def test_frozen_risk_allocation_matrix(tmp_path):
    days = sessions(148)
    split = 120
    scoring = days[split:]
    data = projection(FIVE, days=days, warmup=split)
    prices = synthetic_prices(FIVE, days)
    for row in data["observations"]:
        if row["field"] != "suspended":
            row["value"] = prices[row["symbol"], row["session"]]
    packages = {name: preview_portfolio_package(name, FIVE, template=name) for name in ("inverse_volatility", "erc")}
    packages["external_mix"] = external(tmp_path / "strategies", FIVE, split)
    # Primary comparison is a separately identified, five-ETF band strategy.
    # A matching 20% initial allocation does not make a monthly control the
    # same strategy. Ten percentage points here is this synthetic fixture.
    permanent = preview_portfolio_package("permanent_five", FIVE, template="permanent", parameters={
        "frequency": "band", "band": .1, "weights": dict.fromkeys(FIVE, .2),
    })
    baseline = run_portfolio(data, permanent, score_start=scoring[0], checkpoint=lambda: None)
    assert baseline["status"] == "completed"
    assert baseline["candidate"]["signals"][0]["weights"] == dict.fromkeys(FIVE, .2)
    primary = baseline["candidate"]
    assert [signal["date"] for signal in primary["signals"]] == [scoring[0]]
    assert len(baseline["benchmark"]["signals"]) > 1
    sharpe = runpy.run_path(str(EXAMPLE.with_name("scoring.py")))["derived_sharpe"]
    comparisons = []
    ids, reference = {baseline["research_identity"]}, (
        baseline["benchmark"], baseline["options"], baseline["execution_policy"], baseline["score_start"],
    )
    for name, package in packages.items():
        pkg, _ = prepare_environment(tmp_path, package)
        for window in (20, 60, 120):
            for frequency in ("monthly", "quarterly"):
                args = dict(parameters={"window": window, "frequency": frequency},
                            score_start=scoring[0], checkpoint=lambda: None)
                report = run_portfolio(data, pkg, **args)
                assert report["status"] == "completed", (name, window, frequency, report["candidate"].get("reason"))
                assert report["data_kind"] == "synthetic" and not report["formal_validation_eligible"]
                assert report["research_identity"] not in ids
                ids.add(report["research_identity"])
                assert not report["benchmark_includes_cash"] and report["benchmark_members"] == list(FIVE)
                controls = report["benchmark"]["signals"][0]["weights"]
                assert {s: controls[s] for s in FIVE} == dict.fromkeys(FIVE, .2)
                account = report["candidate"]
                assert [p["date"] for p in account["equity_curve"]] == scoring
                assert fsum(x["fee"] for x in account["fills"]) == pytest.approx(account["metrics"]["fees"])
                assert all(f["quantity"] % 100 == 0 for f in account["fills"])
                assert account["fills"][0]["date"] == scoring[1]
                assert [r["date"] for r in account["signals"]] == (
                    [scoring[0], "2024-07-01", "2024-08-01"] if frequency == "monthly" else [scoring[0], "2024-07-01"]
                )
                comparison = (report["benchmark"], report["options"], report["execution_policy"], report["score_start"])
                assert comparison == reference
                comparisons.append({"strategy": name, "frequency": frequency, "window": window,
                                    "status": report["status"], "derived_sharpe_rf0": sharpe(account),
                                    "excess_vs_permanent": (account["metrics"]["raw_price_return"]
                                                            - primary["metrics"]["raw_price_return"]),
                                    **account["metrics"]})
                if name == "external_mix":
                    assert_mix(report, window)
                if (name, window, frequency) == ("external_mix", 60, "quarterly"):
                    assert run_portfolio(data, pkg, **args) == report
    assert len(ids) == 19
    print(json.dumps({"evidence": "synthetic_only", "warmup": split, "scored": len(scoring),
                      "primary": {"method": "permanent_five_band", "derived_sharpe_rf0": sharpe(primary),
                                  **primary["metrics"]}, "comparisons": comparisons}, sort_keys=True))
