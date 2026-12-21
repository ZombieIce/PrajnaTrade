"""Synthetic named Discovery: one pinned income version and three independent ledgers."""
import base64
import json
from decimal import Decimal
from hashlib import sha256

import pytest
from acceptance_personal_thirteen_installed import freeze_named_fixture, named_fixture_workspace  # noqa: F401
from test_v2_etf_sina_income import factors, page, specimen
from test_v2_observed_discovery import MACOS
from test_workspace_setup import platform as platform

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def _encode(raw):
    return base64.b64encode(raw).decode()


def prepare_income(console, path, symbols, days, amount, *, missing=None, published=None, pay="2024-03-04"):
    first, last = days[0], days[-1]
    record, ex = "2024-02-29", "2024-03-01"
    assert {record, ex}.issubset(days) and ex < pay
    documents = {sha256(data).hexdigest(): _encode(data) for data in (b"synthetic report", b"synthetic notice", b"synthetic listing")}
    assets = {}
    for symbol in symbols:
        fund = specimen(symbol)
        fund["listed_on"] = first
        fund["exchange"] = "SZSE" if symbol.startswith("1") else "SSE"
        value = amount if symbol == "511260" else "0"
        fund["reports"][0].update(start=first, end=last, published_on=last, amount_per_unit=value)
        if symbol == "511260":
            fund["announcements"][0].update(record_date=record, ex_date=ex, pay_date=pay, published_on=published or days[0],
                                             amount_per_unit=value)
        else:
            fund["announcements"] = []
        rows = ((record, pay, value),) if symbol == "511260" else ()
        changes = ((first, "1", "0"), (ex, "1", value)) if rows else ((first, "1", "0"),)
        hfq = factors(symbol, changes)
        if fund["exchange"] == "SZSE":
            hfq = hfq.replace(b"var sh", b"var sz", 1)
        history = page(symbol, rows, value)
        if symbol == symbols[0]:
            # No vendor event table. Pin an independently identified listing and explicit issuer statement.
            history = f"<title>样本ETF({symbol})_基金行情_新浪财经_新浪网</title><div>无相关数据</div>".encode()
            fund["report_zero_identity"] = {"symbol": symbol, "share_class": "listed_etf", "listed_on": first,
                                            "exchange": fund["exchange"], "published_on": first,
                                            "source": "https://www.sse.com.cn/synthetic/listing.pdf",
                                            "document_sha256": sha256(b"synthetic listing").hexdigest()}
            fund["reports"][0].update(statement="no_cash_distribution", report_kind="interim", share_class="listed_etf")
        fund["capture"] = {"history": _encode(history), "hfq": _encode(hfq)}
        if symbol == missing:
            fund["reports"] = []
        assets[symbol] = fund
    contents = json.dumps({"schema": "personal-etf-income-v1", "data_kind": "synthetic", "from": first,
                           "through": last, "collected_on": last, "documents": documents, "assets": assets}).encode()
    path.write_bytes(contents)
    return console("prajna-data", "etf-income", "--packet", str(path), "--sha256", sha256(contents).hexdigest(),
                   allowed=set())["income_version"]



@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_named_preview_pins_income_and_incomplete_basket_stays_price_only(tmp_path, named_fixture_workspace):  # noqa: F811
    workspace, console = named_fixture_workspace
    auth, _, warmup, scoring, _, allowed = freeze_named_fixture(workspace, console)
    flags = ("--strategy", "income_example", "--template", "permanent")

    def preview(*extra):
        return console("prajna-discovery", "etf", "preview", *auth, *flags, *extra, allowed=set())

    def execute(name, plan, *extra, expect=0):
        return console("prajna-discovery", "etf", "run", *auth, *flags, *extra, "--preview-id", plan["preview_id"],
                       "--run", name, expect=expect, allowed=allowed if not expect else set())

    default = preview()
    assert "dividend_evidence" not in default
    symbols = default["symbols"]

    def income(amount, missing=None):
        key = prepare_income(console, tmp_path / "income.json", symbols, [*warmup, *scoring], amount, missing=missing)
        return ("--dividends", "research", "--income-version", key)

    full = income("0.20")
    ready = preview(*full)
    assert ready["dividend_evidence"]["complete"]
    assert ready["dividend_evidence"]["coverage"][symbols[0]]["zero_basis"] == "issuer_reports_with_factor_check"
    receipt = execute("original", ready, *full)
    assert receipt["status"] == "completed"
    assert receipt["execution_policy"]["dividend_evidence_id"] == ready["dividend_evidence"]["evidence_id"]
    flags = ("--strategy", "income_example")
    revised = income("0.30")
    assert preview(*full)["preview_id"] != preview(*revised)["preview_id"]
    assert execute("changed", preview(*full), *revised, expect=2)["status"] == "blocked"
    original = console("prajna-discovery", "etf", "resume", *auth, "--run", "original", allowed=set())
    assert original == receipt

    partial = income("0.20", missing=symbols[0])
    downgraded = preview(*partial)
    assert downgraded["dividend_evidence"]["uncovered_symbols"] == [symbols[0]]
    assert "price_return_only" in downgraded["limitations"]
    excluded = execute("partial", downgraded, *partial)
    price = execute("pure-price", preview())
    assert excluded["execution_policy"]["cash_dividends"] == "excluded"

    for label in ("candidate", "benchmark", "buy_hold"):
        ledger = receipt[label]
        points = {row["date"]: row for row in ledger["equity_curve"]}
        earned = Decimal(points["2024-02-29"]["shares"]["511260"]) * Decimal("0.20")
        assert earned > 0
        assert points["2024-03-01"]["dividends"]["receivable"] == pytest.approx(float(earned))
        assert points["2024-03-04"]["dividends"]["receivable"] == 0
        assert points["2024-03-04"]["dividends"]["paid"] == pytest.approx(float(earned))
        assert points["2024-03-04"]["dividends"]["accounting"] == "included_in_equity"
        account, control = excluded[label], price[label]
        assert account["metrics"]["total_return"] is None
        assert account["metrics"]["raw_price_return"] == control["metrics"]["raw_price_return"]
        assert account["fills"] == control["fills"] and account["order_attempts"] == control["order_attempts"]
        points = {row["date"]: row for row in account["equity_curve"]}
        earned = Decimal(points["2024-02-29"]["shares"]["511260"]) * Decimal("0.20")
        assert earned > 0
        assert points["2024-03-01"]["dividends"]["receivable"] == pytest.approx(float(earned))
        assert points["2024-03-04"]["dividends"]["paid"] == pytest.approx(float(earned))
        assert points["2024-03-04"]["dividends"]["receivable"] == 0
        for tracked, raw in zip(account["equity_curve"], control["equity_curve"], strict=True):
            assert tracked["dividends"]["accounting"] == "known_events_only_not_in_equity"
            assert all(tracked[key] == raw[key] for key in ("date", "cash", "shares", "nav"))


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_scoped_income_does_not_inherit_entitlements_or_future_notices(tmp_path, named_fixture_workspace):  # noqa: F811
    """Same market and payment. Only the book that actually owned units at registration gets cash."""
    from acceptance_personal_thirteen_installed import opening_allowlist

    from prajna_core.data.etf_income import reviewed_income

    workspace, console = named_fixture_workspace
    auth, frozen, warmup, scoring, reserved, _ = freeze_named_fixture(workspace, console)
    history = list(warmup + scoring)

    def invoke(action, *args, **kw):
        return console("prajna-discovery", "etf", action, *auth, *args, **kw)

    flags = ("--strategy", "window_income", "--template", "permanent")
    endpoint = "2024-03-06"
    reports = []
    for name, start in (("owns_units", "2024-02-23"), ("no_inherited_claim", "2024-03-04")):
        window = (*flags, "--score-start", start, "--score-end", endpoint)
        base = invoke("preview", *window, allowed=set())
        scope = base["warmup"] + base["development"]
        assert scope == history[history.index(start) - len(warmup):history.index(endpoint) + 1]
        symbols = base["symbols"]
        allowed = opening_allowlist(workspace / "PrajnaData", frozen["source_version_id"], visible=scope,
                                    reserved=tuple(d for d in history if d not in scope) + reserved)

        def evidence(**changes):
            key = prepare_income(console, tmp_path / "input.json", symbols, scope, "0.20", **changes)
            return ("--dividends", "research", "--income-version", key)

        ready = evidence()
        plan = invoke("preview", *window, *ready, allowed=set())
        proof = plan["dividend_evidence"]
        assert proof["complete"] and proof["tier"] == "personal_research_only"
        assert {(v["from"], v["through"]) for v in proof["coverage"].values()} == {(scope[0], endpoint)}
        assert all(n["available_at"] < n["record_date"] for n in proof["notices"])
        strict = invoke("preview", *window, "--dividends", "reviewed", allowed=set())["dividend_evidence"]
        assert strict == reviewed_income(symbols, scope) and not strict["complete"]
        assert invoke("preview", *window, *evidence(missing="511260"), allowed=set())[
            "dividend_evidence"]["uncovered_symbols"] == ["511260"]
        future = invoke("preview", *window, *evidence(published=endpoint), allowed=set())
        assert future["dividend_evidence"]["uncovered_symbols"] == ["511260"]
        assert not future["dividend_evidence"]["notices"] and "price_return_only" in future["limitations"]
        if reports:
            wrong = invoke("preview", *window, *previous, expect=2, allowed=set())
            assert "warmup" in wrong["error"] and "scoring" in wrong["error"]
            invoke("run", *window, *ready, "--run", name, "--preview-id", reports[0]["preview_id"], expect=2, allowed=set())
        report = invoke("run", *window, *ready, "--run", name, "--preview-id", plan["preview_id"], allowed=allowed)
        assert report["status"] == "completed" and report["execution_policy"]["dividend_evidence_id"] == proof["evidence_id"]
        assert invoke("resume", "--run", name, allowed=set()) == report
        reports.append(report)
        flags, previous = ("--strategy", "window_income"), ready
    first, second = reports
    assert first["research_identity"] != second["research_identity"]
    invoke("compare", "--run", "owns_units", "no_inherited_claim", allowed=set(), expect=2)
    for label in ("candidate", "benchmark", "buy_hold"):
        old = {r["date"]: r for r in first[label]["equity_curve"]}
        entitlement = old["2024-02-29"]["shares"]["511260"] * 0.2
        assert entitlement > 0 and old["2024-03-01"]["dividends"]["receivable"] == pytest.approx(entitlement)
        assert old["2024-03-04"]["dividends"]["paid"] == pytest.approx(entitlement)
        new = second[label]["equity_curve"]
        assert new[0]["date"] == "2024-03-04" and new[0]["cash"] == new[0]["nav"] == second["options"]["initial_cash"]
        assert not any(new[0]["shares"].values()) and all(r["dividends"]["receivable"] == r["dividends"]["paid"] == 0 for r in new)
        assert second[label]["fills"] and second[label]["fills"][0]["date"] == "2024-03-05"

    # Same registration and ex-date as the first run, but the issuer schedules
    # payment after this scoring window. No March 8 quote/settlement is opened.
    last = "2024-03-05"
    window = (*flags, "--score-start", "2024-02-23", "--score-end", last)
    base = invoke("preview", *window, allowed=set())
    scope = base["warmup"] + base["development"]
    permitted = opening_allowlist(workspace / "PrajnaData", frozen["source_version_id"], visible=scope,
                                  reserved=tuple(d for d in history if d not in scope) + reserved)
    key = prepare_income(console, tmp_path / "unpaid.json", symbols, scope, "0.20", pay="2024-03-08")
    selected = (*window, "--dividends", "research", "--income-version", key)
    plan = invoke("preview", *selected, allowed=set())
    assert plan["dividend_evidence"]["complete"] and {n["pay_date"] for n in plan["dividend_evidence"]["notices"]} == {"2024-03-08"}
    unpaid = invoke("run", *selected, "--run", "unpaid_at_end", "--preview-id", plan["preview_id"], allowed=permitted)
    assert unpaid["status"] == "completed" and unpaid["development"][-1] == last
    assert unpaid["research_identity"] not in {first["research_identity"], second["research_identity"]}
    assert_unpaid_end_balance(unpaid)
    assert invoke("resume", "--run", "unpaid_at_end", allowed=set()) == unpaid
    assert invoke("resume", "--run", "owns_units", allowed=set()) == first


def assert_unpaid_end_balance(report):
    from prajna_core.data.etf_personal_fixture import fixture_capture

    # Independently reconcile the three native accounts against the invented
    # unadjusted input closes and fills (not a second invocation of the model).
    last = report["development"][-1]
    marks = {}
    for symbol, table in json.loads(fixture_capture())["bars"].items():
        (quote,) = (row[table["fields"].index("close")] for row in table["rows"] if row[0] == last)
        marks[symbol.split(".")[1]] = Decimal(quote)
    for role in ("candidate", "benchmark", "buy_hold"):
        book = report[role]
        points = {p["date"]: p for p in book["equity_curve"]}
        due = Decimal(str(points["2024-02-29"]["shares"]["511260"])) * Decimal("0.20")
        assert due > 0
        cash = Decimal(str(report["options"]["initial_cash"]))
        for day, point in points.items():
            for f in (f for f in book["fills"] if f["date"] == day):
                amount = Decimal(str(f["quantity"])) * Decimal(str(f["price"]))
                cash += (amount if f["side"] == "sell" else -amount) - Decimal(str(f["fee"]))
            assert cash >= 0 and point["cash"] == pytest.approx(float(cash), abs=1e-7)
            for attempt in (a for a in book["order_attempts"] if a["date"] == day):
                assert attempt["cash"] == pytest.approx(float(cash), abs=1e-7)
            assert point["dividends"]["paid"] == 0
            assert point["dividends"]["receivable"] == (float(due) if day >= "2024-03-01" else 0)
        end = points[last]
        shares_value = sum(Decimal(str(q)) * marks[s] for s, q in end["shares"].items())
        assert end["dividends"]["accounting"] == "included_in_equity"
        assert end["nav"] == pytest.approx(float(cash + shares_value + due), abs=1e-7)
    assert any("2024-03-01" < a["date"] <= last and a["fills"] for a in report["benchmark"]["order_attempts"])
