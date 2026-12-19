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

from prajna_core.adapters.observed_replay import run_observed
from prajna_core.contracts import MonthlyEqualWeightBenchmark, TargetAllocationIntent
from prajna_core.contracts.schema import digest
from prajna_core.data.etf_events import share_events
from prajna_core.data.etf_valuation import portfolio_panel
from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt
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


@pytest.fixture
def installed_split_market(tmp_path, capsys, transfers, operator):  # noqa: F811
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

    return release, grant, transfers, operator


@pytest.mark.usefixtures("isolated_market_roots")
def test_installed_preview_uses_the_original_split_notice_for_strategy_and_control(installed_split_market):
    _, grant, transfers, operator = installed_split_market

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

    # The original b1630c7 envelope used the same canonical ID inputs but
    # had no 513500 event. Construct that old request without an old install.
    old_plan = {k: v for k, v in plans[0].items() if k != "preview_id"}
    old_plan["share_events"] = []
    stale_id = digest({"plan": old_plan, "grant": grant, "template": "permanent", "requested_warmup": 0})
    assert stale_id != plans[0]["preview_id"]
    rejected = operator(
        "etf", "run", "--name", "split_check", "--research-grant", grant, "--strategy", "strategy",
        "--template", "permanent", "--warmup", "0", "--preview-id", stale_id, "--run", "stale",
        program="prajna-discovery", allowed=set(), code=2,
    )
    assert rejected["error"] == "Plan, package or assumptions changed. Preview the current request again."
    assert len(transfers) == 1  # Invented SDK capture once; no market payload opened.


def _invented_projection(symbols=(SYMBOL,), days=DAYS, *, resumed="5.5"):
    data = projection(symbols, days)
    # Reloading duplicated terms must emit one conversion, not duplicate trades.
    event, = share_events([SYMBOL], days, data_kind="real")
    data["share_events"] = [event, event.copy()]
    halt(data, SYMBOL, SPLIT)
    for day in days[days.index(RESUME):]:
        for field in ("etf_open", "etf_close"):
            cell(data, SYMBOL, day, field)["value"] = resumed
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
        zero = panel.for_ledger()
        assert zero.before_open(2, {SYMBOL: 0}) == {} and zero.changes == []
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



def _native_account(data, initial_cash, *, decision=None, benchmark=None, cost=0, **options):
    # The shared public observed replay accepts a trusted fixture callback or
    # its own built-in benchmark. No strategy worker is involved here.
    panel = portfolio_panel(data, symbols=data["selection"]["symbols"], prehistory=[]).for_ledger()
    result = run_observed(panel, decision=decision, benchmark=benchmark, history_counts={}, schedule={},
                          initial_cash=initial_cash, transaction_cost_bps=cost, slippage_bps=0,
                          trading_cost_policy=None, **options)
    return result, panel.changes


def test_monthly_equity_control_and_buy_hold_diverge_only_after_the_monthly_signal():
    other = "513300"
    symbols = (other, SYMBOL)
    days = [*DAYS, "2022-04-01", "2022-04-06"]
    data = _invented_projection(symbols, days, resumed="5.3")
    for day in days[-2:]:
        for field in ("etf_open", "etf_close"):
            cell(data, other, day, field)["value"] = "9.4"

    def hold_equal(context, invested, *, history):
        return TargetAllocationIntent(weights=None if invested else dict.fromkeys(symbols, 0.5)), True

    monthly, monthly_changes = _native_account(data, 100_000, benchmark=MonthlyEqualWeightBenchmark(constituents=symbols))
    hold, hold_changes = _native_account(data, 100_000, decision=hold_equal)
    assert monthly["metrics"]["raw_price_return"] is not None and hold["metrics"]["raw_price_return"] is not None
    for row_a, row_b in zip(monthly["equity_curve"][:-1], hold["equity_curve"][:-1], strict=True):
        assert (row_a["nav"], row_a["shares"]) == (row_b["nav"], row_b["shares"])
    assert monthly_changes == hold_changes == [{
        "session": SPLIT, "symbol": SYMBOL, "old_shares": 5000,
        "new_shares": 10000, "ratio": "2", "rounding": "floor",
    }]
    assert monthly["equity_curve"][2]["nav"] == monthly["equity_curve"][1]["nav"] == 100_000
    assert monthly["equity_curve"][3]["nav"] == 103_000
    assert {fill["date"] for fill in monthly["fills"]} == {RECORD, days[-1]}
    assert {fill["date"] for fill in hold["fills"]} == {RECORD}
    assert monthly["equity_curve"][-1]["shares"] != hold["equity_curve"][-1]["shares"]


def test_sale_completed_on_record_date_leaves_no_units_to_convert():
    days = ["2022-03-24", *DAYS]

    def intents(context, state, *, history):
        weights = {days[0]: {SYMBOL: 1}, DAYS[0]: {SYMBOL: 0, "CASH": 1}}.get(context.signal_date)
        return TargetAllocationIntent(weights=weights), state

    ledger, changes = _native_account(_invented_projection(days=days), 1100, decision=intents, cost=10)
    assert [(f["date"], f["side"], f["quantity"]) for f in ledger["fills"]] == [
        (DAYS[0], "buy", 100), (RECORD, "sell", 100),
    ]
    assert changes == []
    assert ledger["equity_curve"][2]["shares"][SYMBOL] == ledger["equity_curve"][3]["shares"][SYMBOL] == 0
    assert ledger["equity_curve"][2]["nav"] == ledger["equity_curve"][-1]["nav"] == 1098
    assert sum(f["fee"] for f in ledger["fills"]) == 2


def test_record_close_buy_stays_pending_on_halt_and_sizes_at_actual_resume_open():
    other = "513300"
    symbols = (other, SYMBOL)
    ledger, changes = _native_account(
        _invented_projection(symbols), 2420, benchmark=MonthlyEqualWeightBenchmark(constituents=symbols),
        cost=10, score_start=SPLIT, monthly_max_retries=3,
    )
    halted, resumed = ledger["order_attempts"]
    assert not halted["batch_complete"] and halted["date"] == SPLIT
    assert [fill["symbol"] for fill in halted["fills"]] == [other] and SYMBOL not in halted["opening_prices"]
    assert halted["cash"] == 1419 and changes == []
    assert resumed["batch_complete"] and resumed["date"] == RESUME
    fill, = [f for f in ledger["fills"] if f["symbol"] == SYMBOL]
    assert fill["date"] == RESUME and fill["quantity"] == 200 and float(fill["raw_open"]) == 5.5
    assert fill["fee"] == pytest.approx(1.1)


@pytest.mark.isolation
@MACOS
@pytest.mark.usefixtures("isolated_market_roots")
def test_installed_split_run_reopens_the_exact_sealed_receipt(tmp_path, installed_split_market):
    release, grant, transfers, operator = installed_split_market
    scope = ("--name", "split_check", "--research-grant", grant)
    strategy = ("--strategy", "strategy", "--template", "permanent", "--warmup", "0")
    plan = operator("etf", "preview", *scope, *strategy, program="prajna-discovery", allowed=set())
    data_root = tmp_path / "PrajnaData"
    stored = read_pack_receipt(data_root, release["etf_handoff_version"])
    opened = set(plan["warmup"] + plan["development"])
    allowed = {part["sha256"] for version in stored["plan"]["versions"] for part in
               read_daily_version_header(data_root, version)["partitions"]
               if part["date"] in opened and part["table"] in {"daily", "status"}}
    report = operator("etf", "run", *scope, *strategy, "--preview-id", plan["preview_id"], "--run", "corrected",
                      program="prajna-discovery", allowed=allowed, metadata_writes=("daily_builds", "daily_cycles"))
    assert report["status"] == "completed" and report["share_events"] == [TERMS]
    for name in ("candidate", "benchmark", "buy_hold"):
        ledger = report[name]
        rows = {row["date"]: row for row in ledger["equity_curve"]}
        old = rows[RECORD]["shares"][SYMBOL]
        assert old > 0 and rows[SPLIT]["shares"][SYMBOL] == 2 * old
        assert rows[SPLIT]["nav"] == rows[RECORD]["nav"]
        assert rows[RESUME]["nav"] - rows[SPLIT]["nav"] == pytest.approx(old)
        assert not [fill for fill in ledger["fills"] if fill["date"] == SPLIT]
        assert len(ledger["share_changes"]) == 1
    recorded = operator("etf", "resume", *scope, "--cycle", report["cycle_id"], "--run", "corrected",
                        program="prajna-discovery", allowed=set())
    assert recorded == report and len(transfers) == 1
