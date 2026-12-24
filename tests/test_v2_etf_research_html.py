"""Rendered, authorized Discovery receipts. All source and portfolios are synthetic."""

import json
from datetime import UTC, datetime

import pytest
from cli_helpers import data_report
from test_v2_etf_prepare import PRICES, granted
from test_v2_etf_research_bridge import raw_operator  # noqa: F401

from prajna_core.data.etf_prepare import prepare_etf_discovery
from prajna_core.data.etf_research_cycles import native_etf_discovery
from prajna_core.data.etf_research_reports import save, trial_path

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
LABEL = '<img src="https://example.invalid/evil" onerror="alert(1)"> & 收益'


@pytest.fixture
def authorized_trial(tmp_path, capsys):
    roots, request = granted(tmp_path, capsys)
    frozen = prepare_etf_discovery(roots, **request)
    cycle = frozen["cycle_id"]
    grant = request["research_grant"]
    with native_etf_discovery(roots, request["name"], cycle, grant, allow_real_prices=True) as view:
        meta = view.metadata
        symbols = sorted(meta["selection"]["symbols"])
        days = meta["warmup"] + meta["dev_calendar"]
        evidence = view.evidence(symbols=symbols, fields=list(PRICES), start=days[0], end=days[-1])
        binding = {"cycle_id": cycle, "grant_id": grant, "evidence_id": evidence["evidence_id"],
                   "version_id": meta["version_id"], "snapshot": meta["dev_snapshot_id"]}
        development = frozen["development"]
        values = [100, 101, None, 102, 103, 102, 112.5]
        assert len(development) == len(values)
        ledger = {
            "metrics": {"raw_price_return": .125, "max_drawdown": -.03125,
                        "annualized_volatility": .1625, "turnover": 1.125,
                        "fees": 1.38, "slippage": 2.76},
            "settled": True,
            "equity_curve": [{"date": date, "nav": nav} for date, nav in zip(development, (100, 101, 101.5, 102, 103, 102, 112.5), strict=True)],
            "fills": [{"private_unused": "OMIT-FILL-ROW", "date": development[1], "symbol": "511260",
                       "side": "buy", "quantity": 2, "raw_open": 101.17, "price": 101.18,
                       "notional": 202.34, "fee": 1.38, "slippage": 2.76}], "order_attempts": [],
        }
        report = {
            "scope": "development", "data_kind": "synthetic",
            "version_id": meta["version_id"], "cycle_id": cycle, "frozen_id": meta["frozen_id"],
            "symbols": symbols, "warmup": frozen["warmup"], "dev_calendar": development,
            "score_start": frozen["score_start"], "options": {"initial_cash": 100,
                                                            "transaction_cost_bps": 1, "slippage_bps": 2},
            "benchmark_includes_cash": False, "execution": "next_unadjusted_open_proxy",
            "limitations": ["price_return_only", "not_confirmed_fills"],
            "execution_basis": "observed_open_proxy", "execution_policy": {},
            "benchmark_members": symbols, "strategy_id": "test_portfolio", "label": LABEL,
            "parameters": {"weights": {"511260": 1}}, "status": "partial",
            "candidate": ledger,
            "benchmark": {
                **ledger, "settled": False, "metrics": {"raw_price_return": None},
                "equity_curve": [{"date": date, "nav": nav}
                                 for date, nav in zip(development, values, strict=True)],
            },
            "buy_hold": ledger, "raw_sealed_private_content": "OMIT-UNRELATED-PAYLOAD",
        }
        for name, overrides in (
            ("first", {}), ("second", {"label": "合成对照"}),
            ("different-cost", {"options": {**report["options"], "transaction_cost_bps": 3}}),
            ("failed", {"status": "failed", "reason": "decision_failed"}),
        ):
            row = {**report, **overrides, "run_name": name, "research_identity": "a" * 64}
            if row["status"] == "failed":
                for key in ("candidate", "benchmark", "buy_hold"):
                    row.pop(key)
            save(trial_path(roots, cycle, name), row, binding, view.checkpoint)
        price = {**report, "execution_policy": {"return_basis": "unadjusted_price_only"}}
        for name, evaluation in (
            ("intact", ledger["equity_curve"]),
            ("outside", [*ledger["equity_curve"], {"date": frozen["warmup"][0], "nav": 987654321}]),
            ("duplicate", [*ledger["equity_curve"], {"date": development[-1], "nav": 987654321}]),
        ):
            row = {**price, "run_name": name, "research_identity": "a" * 64,
                   "candidate": {**ledger, "equity_curve": evaluation}}
            save(trial_path(roots, cycle, name), row, binding, view.checkpoint)
    return (request["name"], cycle, grant), report


def _arguments(study, verb, *options):
    name, cycle, grant = study
    return (verb, "--name", name, "--cycle", cycle, "--research-grant", grant, *options)


def _installed(invoke, *args):
    return invoke("etf", *args, program="prajna-discovery", allowed=set())


def test_installed_html_is_a_local_view_of_exact_resume_receipt(tmp_path, authorized_trial, raw_operator):  # noqa: F811
    study, fixture = authorized_trial
    args = _arguments(study, "resume", "--run", "first")
    raw = _installed(raw_operator, *args)
    assert raw.returncode == 3, raw.stderr
    report = json.loads(raw.stdout)
    assert report["candidate"] == fixture["candidate"]
    assert report["score_start"] == fixture["score_start"]
    result = _installed(raw_operator, *args, "--format", "html")
    assert result.returncode == 3, result.stderr or result.stdout
    html = result.stdout
    for expected in ("<!doctype html>", "synthetic", "development", "Price return only", "12.50%", "-3.12%",
                     "1.38", "2.76", "1 bps", "2 bps", fixture["score_start"], "<svg",
                     "&lt;img", "Not recorded", "Sharpe"):
        assert expected in html
    for forbidden in ("<img", "<script", "OMIT-FILL-ROW", "OMIT-UNRELATED-PAYLOAD", study[2], str(tmp_path)):
        assert forbidden not in html
    # Output is a deterministic view, not a changed receipt or a new export file.
    assert _installed(raw_operator, *args, "--format", "html").stdout == html
    assert _installed(raw_operator, *args).stdout == raw.stdout
    assert not list(tmp_path.rglob("*.html"))


def test_comparison_reports_failure_and_refuses_incompatible_costs(authorized_trial, raw_operator):  # noqa: F811
    study, _ = authorized_trial
    args = _arguments(study, "compare", "--run", "first", "failed")
    result = _installed(raw_operator, *args, "--format", "html")
    assert result.returncode == 3, result.stderr or result.stdout
    assert "decision_failed" in result.stdout and "No account results recorded" in result.stdout
    assert "共同计分区间" in result.stdout
    assert "<svg" in result.stdout
    mixed = _arguments(study, "compare", "--run", "first", "different-cost")
    result = _installed(raw_operator, *mixed, "--format", "html")
    assert result.returncode == 2 and json.loads(result.stdout)["status"] == "blocked"
    assert "<!doctype" not in result.stdout


def test_revoked_trial_cannot_render_or_fall_back_to_another_receipt(tmp_path, capsys, authorized_trial, raw_operator):  # noqa: F811
    study, _ = authorized_trial
    data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", study[2])
    args = _arguments(study, "resume", "--run", "first", "--format", "html")
    result = _installed(raw_operator, *args)
    assert result.returncode == 2 and json.loads(result.stdout)["status"] == "blocked"
    assert "<!doctype" not in result.stdout and LABEL not in result.stdout


def test_expiry_during_render_is_checked_before_html_delivery(tmp_path, capsys, authorized_trial, monkeypatch):
    from prajna_core.data import etf_research_grants, etf_research_html
    from prajna_core.discovery import main

    study, _ = authorized_trial
    real_render = etf_research_html.render
    calls = []

    class AfterExpiry:
        @staticmethod
        def now(zone):
            return datetime(2100, 1, 1, tzinfo=UTC).astimezone(zone)

    def render_then_expire(*args, **options):
        html = real_render(*args, **options)
        calls.append(html.startswith("<!doctype html>"))
        monkeypatch.setattr(etf_research_grants, "datetime", AfterExpiry)
        return html

    monkeypatch.setattr(etf_research_html, "render", render_then_expire)
    args = _arguments(study, "resume", "--run", "first", "--format", "html")
    assert main(["etf", "--workspace", str(tmp_path), *args]) == 2
    delivered = capsys.readouterr().out
    assert calls == [True] and json.loads(delivered)["status"] == "blocked"
    assert "<!doctype" not in delivered and LABEL not in delivered


def test_explicit_total_return_remains_distinct_from_same_fills_price_contribution(authorized_trial):
    from prajna_core.data.etf_research_html import render

    _, fixture = authorized_trial
    original = {
        **fixture, "run_name": "synthetic_income", "reason": None,
        "execution_policy": {"return_basis": "gross_cash_distribution_total_return"},
    }
    metrics = {**fixture["candidate"]["metrics"], "total_return": .15}
    with_income = {**original, "candidate": {**fixture["candidate"], "metrics": metrics}}
    result = render(with_income, comparison=False)
    assert "Gross total return (recorded cash distributions)" in result
    assert "Price contribution on same fills" in result
    assert "15.00%" in result and "12.50%" in result
    assert "not a separate backtest" in result
    without_income = {**with_income, "execution_policy": {"return_basis": "unadjusted_price_only"},
                      "dividend_evidence": {"complete": False}}
    result = render(without_income, comparison=False)
    assert "Price return only" in result and "Dividend evidence is incomplete" in result
    assert "12.50%" in result and "15.00%" not in result


def test_unnamed_html_resume_rejects_before_study_recovery(raw_operator):  # noqa: F811
    result = _installed(raw_operator, "resume", "--format", "html")
    assert result.returncode == 2
    assert json.loads(result.stdout) == {
        "status": "blocked", "stage": "resume", "error": "Name one saved run to generate an HTML report",
    }
