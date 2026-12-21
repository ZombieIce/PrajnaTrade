"""An unavailable vendor table is not zero; a pinned issuer statement can independently establish it."""
from hashlib import sha256

import pytest
from test_v2_etf_sina_income import DAYS, SYMBOL, factors, page, specimen

from prajna_core.data.etf_income import reviewed_income
from prajna_core.data.etf_income_research import compile_asset, select_basket

NO_TABLE = f"<title>样本ETF({SYMBOL})_基金行情_新浪财经_新浪网</title><div>无相关数据</div>".encode()
IDENTITY = sha256(b"synthetic listing identity").hexdigest()
REPORT = sha256(b"synthetic report").hexdigest()


def parts():
    info = specimen()
    info["announcements"] = []
    info["reports"][0].update(amount_per_unit="0", statement="no_cash_distribution", report_kind="annual",
                              share_class="listed_etf")
    info["report_zero_identity"] = {"symbol": SYMBOL, "exchange": "SSE", "share_class": "listed_etf",
                                    "listed_on": info["listed_on"], "source": "https://www.sse.com.cn/example/listing.pdf",
                                    "published_on": info["listed_on"], "document_sha256": IDENTITY}
    capture = {"history": NO_TABLE, "hfq": factors(values=(("2024-01-01", "1", "0"),))}
    return info, capture


def run(info, capture):
    def verified(key):
        if key not in (IDENTITY, REPORT):
            raise ValueError("issuer_document_bytes_not_verified")
    return compile_asset(SYMBOL, DAYS[0], DAYS[-1], "2025-04-02", info, capture, verify_document=verified)


def test_bound_official_zero_is_research_not_reviewed():
    info, capture = parts()
    result = run(info, capture)
    assert result["status"] == "verified_zero" and not result["notices"]
    assert result["zero_basis"] == "issuer_reports_with_factor_check"
    assert result["listed_identity"]["document_sha256"] == IDENTITY
    assert result["period_checks"][0]["document_sha256"] == REPORT
    evidence = select_basket({SYMBOL: result}, [SYMBOL], DAYS, "synthetic", "v1")
    assert evidence["tier"] == "personal_research_only" and evidence["complete"]
    # Strict census is unaffected and does not inherit the operator's zero.
    assert not reviewed_income([SYMBOL], ["2020-11-05", DAYS[-1]])["complete"]


@pytest.mark.parametrize("scenario", [
    "no_identity", "wrong_listing", "wrong_history", "wrong_factor", "positive_factor",
    "positive_history", "hidden_terms", "report_gap", "report_amount", "unverified_statement", "not_annual",
    "feeder_report", "late_conflict", "ordinary_error", "missing_page", "unpinned_report",
])
def test_zero_report_route_cannot_ignore_gaps_or_conflicts(scenario):
    info, capture = parts()
    report = info["reports"][0]
    if scenario == "no_identity":
        del info["report_zero_identity"]
    if scenario == "wrong_listing":
        info["report_zero_identity"]["listed_on"] = "2023-01-01"
    if scenario == "wrong_history":
        capture["history"] = NO_TABLE.replace(SYMBOL.encode(), b"511010")
    if scenario == "wrong_factor":
        capture["hfq"] = factors("511010")
    if scenario == "positive_factor":
        capture["hfq"] = factors()
    if scenario == "positive_history":
        capture["history"] = page()
    if scenario == "hidden_terms":
        capture["history"] = NO_TABLE + page("511010", rows=(), total="0")
    if scenario == "report_gap":
        report["start"] = DAYS[1]
    if scenario == "report_amount":
        report["amount_per_unit"] = "0.20"
    if scenario == "unverified_statement":
        report.pop("statement")
    if scenario == "not_annual":
        report["report_kind"] = "quarterly"
    if scenario == "feeder_report":
        report["share_class"] = "feeder"
    if scenario == "late_conflict":
        info["announcements"] = specimen()["announcements"]
        info["announcements"][0]["published_on"] = "2025-04-01"
    if scenario == "ordinary_error":
        capture["history"] = b"503 unavailable"
    if scenario == "missing_page":
        capture.pop("history")
    if scenario == "unpinned_report":
        report["document_sha256"] = "0"*64
    assert run(info, capture)["status"] == "incomplete"


def test_overlapping_reports_cover_each_day_without_counting_twice():
    info, capture = parts()
    row = info["reports"][0]
    first = {**row, "end": DAYS[2]}
    second = {**row, "start": DAYS[2]}
    info["reports"] = [second, first]
    result = run(info, capture)
    assert result["status"] == "verified_zero" and len(result["period_checks"]) == 2
    assert result["notices"] == []
    first["end"], second["start"] = DAYS[0], DAYS[2]
    assert run(info, capture)["status"] == "incomplete"


def test_early_ex_date_paid_in_interval_is_not_suppressed_by_late_publication():
    info, capture = parts()
    row = info["reports"][0]
    row["start"] = DAYS[0]
    report_action = dict(specimen()["announcements"][0], ex_date="2025-02-20",
                         record_date="2025-02-19", pay_date=DAYS[1], published_on="2025-04-01")
    info["announcements"] = [report_action]
    assert run(info, capture)["status"] == "incomplete"


@pytest.mark.parametrize(("reported_class", "expected"), [
    ("feeder", "incomplete"), ("listed_etf", "verified_zero"), (None, "verified_zero"),
])
def test_structured_zero_checks_explicit_report_share_class(reported_class, expected):
    info, capture = parts()
    info.pop("report_zero_identity")
    report = info["reports"][0]
    if reported_class is None:
        report.pop("share_class")  # legacy structured packet: unspecified is not a contradiction
    else:
        report["share_class"] = reported_class
    capture["history"] = page(rows=(), total="0")
    result = run(info, capture)
    assert result["status"] == expected
    assert result["reasons"] == (["report_share_class_mismatch"] if expected == "incomplete" else [])


@pytest.mark.parametrize("use_report_identity", [False, True])
def test_zero_disclosure_conflict_applies_to_both_research_paths(use_report_identity):
    info, capture = parts()
    if not use_report_identity:
        info.pop("report_zero_identity")
        capture["history"] = page(rows=(), total="0")
    info["announcements"] = [dict(specimen()["announcements"][0], record_date="2025-03-13",
                                  ex_date="2025-03-14", pay_date=DAYS[1], published_on="2025-04-01")]
    result = run(info, capture)
    assert result["status"] == "incomplete" and result["reasons"] == ["report_zero_issuer_conflict"]
