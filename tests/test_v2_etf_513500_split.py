"""513500 advance notice; every SDK row, investment and quote in this suite is invented."""

import json
from datetime import date, timedelta
from fractions import Fraction

import pytest
from cli_helpers import repo_root
from test_v2_etf_history import history, transfers  # noqa: F401
from test_v2_etf_portfolio import cell, execute, halt, projection
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_factor_fixed import record_workspace
from test_v2_observed_discovery import MACOS

from prajna_core.data.etf_events import share_events
from prajna_core.data.etf_valuation import portfolio_panel
from prajna_core.registry.portfolio import preview_portfolio_package

SYMBOL, RECORD, SPLIT, RESUME = "513500", "2022-03-28", "2022-03-29", "2022-03-30"
DAYS = ["2022-03-25", RECORD, SPLIT, RESUME, "2022-03-31"]
START, END = "2022-03-21", "2022-04-08"
ADVANCE = ("https://www.sse.com.cn/disclosure/fund/announcement/c/new/"
           "2022-03-18/513500_20220318_1_ZwC16pmA.pdf")
TERMS = {"symbol": SYMBOL, "record_date": RECORD, "effective_date": SPLIT, "known_on": "2022-03-18",
         "ratio": "2", "rounding": "floor", "full_day_halt": True, "source": ADVANCE}


def _invent_sdk(calls):
    sample = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())

    def emit(packet):
        start, end, (code,) = calls[-1]
        days = [date.fromisoformat(start) + timedelta(days=i)
                for i in range((date.fromisoformat(end) - date.fromisoformat(start)).days + 1)]
        observed = [(str(day), day.weekday() < 5 and str(day) not in {"2022-04-04", "2022-04-05"}) for day in days]
        packet["calendar"]["rows"] = [[day, str(int(opened))] for day, opened in observed]
        packet["directory"] = {code: {**sample["directory"]["sh.511260"],
                                      "rows": [[code, "invented", START, "", "5", "1"]]}}
        rows = []
        for day, opened in observed:
            if not opened:
                continue
            if day == SPLIT:
                rows.append([day, code, "", "", "", "", "10", "0", "0", "3", "0"])
            else:
                value, amount = ("10", "1000") if day < SPLIT else ("5.5", "550")
                rows.append([day, code, *([value] * 5), "100", amount, "3", "1"])
        packet["bars"] = {code: {**sample["bars"]["sh.511260"], "rows": rows}}

    calls.amend = emit


@pytest.mark.usefixtures("isolated_market_roots")
def test_installed_preview_uses_the_original_split_notice_for_strategy_and_control(
    tmp_path, capsys, transfers, operator,
):  # noqa: F811
    record_workspace(tmp_path)
    (tmp_path / "PrajnaStrategies").mkdir()
    _invent_sdk(transfers)
    release = history(tmp_path, capsys, "--execute", "--personal-research",
                      "--symbols", SYMBOL, start=START, end=END)
    assert release["securities"][SYMBOL]["suspended_dates"] == [SPLIT]
    grant = operator(
        "authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
        "--research-purpose", "historical_discovery", "--allow-l3", "--symbols", SYMBOL,
        "--fields", "etf_close", "etf_open", "suspended", "--start", START, "--end", END,
        "--as-of", END + "T15:31:00+08:00", "--expires-at", "2099-01-01T00:00:00+08:00", allowed=set(),
    )["grant_id"]

    def preview(strategy, template):
        return operator("etf", "preview", "--name", "split_check", "--research-grant", grant,
                        "--strategy", strategy, "--template", template, "--warmup", "0",
                        program="prajna-discovery", allowed=set())

    plans = (preview("strategy", "permanent"), preview("control", "fixed"))
    for plan in plans:
        assert plan["status"] == "planned" and SPLIT in plan["development"]
        assert plan["coverage"][SYMBOL]["session_issues"] == [{"session": SPLIT, "reason": "confirmed_halt"}]
        assert plan["share_events"] == [TERMS], plan["preview_id"]
        assert plan["benchmark_name"] == "buy_and_hold"
    assert preview("strategy", "permanent") == plans[0]
    assert len(transfers) == 1  # Invented SDK capture once; previews open no market payload.


def _invented_projection():
    data = projection((SYMBOL,), DAYS)
    # Reloading duplicated terms must emit one conversion, not duplicate trades.
    event, = share_events([SYMBOL], DAYS, data_kind="real")
    data["share_events"] = [event, event.copy()]
    halt(data, SYMBOL, SPLIT)
    for day in (RESUME, DAYS[-1]):
        for field in ("etf_open", "etf_close"):
            cell(data, SYMBOL, day, field)["value"] = "5.5"
    return data


def test_split_valuation_is_continuous_without_creating_prices_or_future_marks():
    data = _invented_projection()
    assert share_events([SYMBOL], DAYS[:2], data_kind="real") == []
    assert share_events([SYMBOL], DAYS, data_kind="synthetic") == []
    assert share_events([SYMBOL], DAYS[2:], data_kind="real") == [
        {"symbol": SYMBOL, "effective_date": SPLIT, "reason": "missing_event_evidence"},
    ]
    for projection_data in (data, json.loads(json.dumps(data))):
        panel = portfolio_panel(projection_data, symbols=(SYMBOL,), prehistory=[])
        assert panel.for_ledger().before_open(2, {SYMBOL: 0}) == {}
        account = panel.for_ledger()
        assert account.before_open(2, {SYMBOL: 100}) == {SYMBOL: 200}
        assert len(account.changes) == 1
        assert account.unit_value(SPLIT, SYMBOL, 0) == Fraction(5)
        assert account.bars[SPLIT, SYMBOL] == {"open": None, "close": None, "signal_eligible": False}
        assert SYMBOL not in account.openings(SPLIT)[0]
        assert account.valuation_price(RECORD, SYMBOL, RECORD) == 10
        assert account.valuation_price(RECORD, SYMBOL, SPLIT) == account.valuation_price(SPLIT, SYMBOL, SPLIT) == 5
        assert account.valuation_price(RESUME, SYMBOL, RESUME) / account.valuation_price(
            SPLIT, SYMBOL, RESUME) - 1 == pytest.approx(0.10)
        window = account.risk_window({"bars": [{"session": day} for day in DAYS[:3]]}, RESUME)
        assert window["window"] == 3 and window["by_symbol"][SYMBOL] == {
            "observed_quotes": 3, "halt_days": 1, "longest_halt": 1, "usable": True,
        }


@pytest.mark.isolation
@MACOS
def test_split_candidate_and_both_controls_keep_registered_economic_exposure():
    data = _invented_projection()
    package = preview_portfolio_package("split", (SYMBOL,), parameters={"weights": {SYMBOL: 1, "CASH": 0}})
    options = {"initial_cash": 1100, "transaction_cost_bps": 10, "slippage_bps": 0}
    report = execute(data, package, options=options)
    assert report == execute(json.loads(json.dumps(data)), package, options=options)
    assert report["status"] == "completed"
    for name in ("candidate", "benchmark", "buy_hold"):
        ledger = report[name]
        _, registered, converted, resumed, _ = ledger["equity_curve"]
        assert registered["shares"][SYMBOL] == 100 and converted["shares"][SYMBOL] == 200
        assert registered["nav"] == converted["nav"] == 1099
        assert resumed["nav"] == 1199
        assert converted["valuation_flags"] == {SYMBOL: "confirmed_halt"}
        assert [fill["date"] for fill in ledger["fills"]] == [RECORD]
        assert ledger["metrics"]["fees"] == 1 and len(ledger["share_changes"]) == 1
