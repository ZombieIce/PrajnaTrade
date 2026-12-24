"""Synthetic issuer notices: listed holder dates are distinct from money movement."""

import pytest

from prajna_core.adapters.legacy_v1 import parse_etf_dividend_pdf


def notice(symbol, fields):
    return parse_etf_dividend_pdf(
        f"合成示例 基金代码 {symbol}\n本次分红方案（单位：元/10份）0.5\n{fields}",
        symbol, "invented-notice", available_at="2024-06-01T16:00:00+08:00",
    )


@pytest.mark.parametrize("symbol", ["515080", "561580"])
def test_dates_remain_bound_to_their_own_issuer_field(symbol):
    row = notice(symbol, (
        "权益登记日：2024年6月3日\n除息日：2024年6月4日\n"
        "红利发放日：2024年6月5日（场外）、2024年6月7日（场内）\n"
        "资金划拨日期：2024年6月4日 登记机构清算日期：2024年6月5日 券商结算日期：2024年6月6日"
    ))
    assert row
    assert [row[key] for key in ("record_date", "ex_date", "pay_date")] == [
        "2024-06-03", "2024-06-04", "2024-06-07",
    ]
    assert row["available_at"] == "2024-06-01T16:00:00+08:00"
    assert (row["amount"], row["amount_unit"]) == (0.5, "per_10_shares")


@pytest.mark.parametrize("pay_field", [
    "红利发放日：尚未明确。清算日期：2024年6月5日 券商结算日期：2024年6月6日",
    "现金红利发放日：2024年6月5日（场外）",
    "红利发放日：2024年6月5日（登记机构清算日）",
    "场外红利发放日：2024年6月5日",
    "场外：红利发放日：2024年6月5日",
    "（场外）红利发放日：2024年6月5日",
    "（场外）红利发放日：2024年6月5日。场内红利发放日：待定",
    "(场外): 红利发放日：2024年6月5日",
    "【场外】红利发放日：2024年6月5日",
    "场外其他类别 红利发放日：2024年6月5日",
    "预计红利发放日：2024年6月5日",
    "预计\n红利发放日：2024年6月5日",
    "资金划拨日期：2024年6月4日 【场外】红利发放日：2024年6月5日",
    "场外 红利发放日：2024年6月5日。场内 红利发放日：待定",
    "场外\n红利发放日：2024年6月5日。场内\n红利发放日：待定",
    "场外份额红利发放日：2024年6月5日。场内份额红利发放日：待定",
    "场外 份额 红利发放日：2024年6月5日。场内 份额 红利发放日：待定",
    "场外基金份额现金红利发放日：2024年6月5日。场内基金份额现金红利发放日：待定",
    "场 外 现金 红利发放日：2024年6月5日。场 内 现金 红利发放日：待定",
    "红利发放日：2024年6月5日（场外基金份额）",
    "红利发放日（场外份额）：2024年6月5日",
    "红利发放日：2024年6月5日（场内）或2024年6月7日（场内）",
    "红利发放日：2024年6月5日（场内）至2024年6月7日（场内）",
    "红利发放日：2024-06-05—2024-06-07",
    "红利发放日：2024年6月5日（场内）、或2024年6月7日（场内）",
    "红利发放日：2024年6月5日（场内）另定于2024年6月7日（场内）",
    "红利发放日：2024年6月5日（场内）另定于\n2024年6月7日（场内）",
    "红利发放日：2024年6月5日（场内）\n待确认",
    "红利发放日：2024年6月5日（场内）\n另列：2024年6月7日（场内）",
    "红利发放日：2024年6月5日（场内）。\n2024年6月7日（场内）",
    "红利发放日：2024年6月5日 场外",
    "红利发放日（场外）：2024年6月5日",
    "红利发放日：2024-06-05（场外",
    "红利发放日：2024年6月5日（场内）、2024年6月7日（场内）",
])
def test_missing_or_conflicting_holder_payment_is_not_an_event(pay_field):
    date_fields = "权益登记日：2024年6月3日 除息日：2024年6月4日"
    assert notice("515080", date_fields + " " + pay_field) is None
    assert notice("515080", pay_field + "\n" + date_fields) is None


def test_unqualified_single_dates_and_listed_iso_dates_remain_supported():
    row = notice("561580", "权益登记日：2024-06-03 除息日：2024年6月4日 现金红利发放日（场内）：2024-06-07")
    assert row
    assert (row["record_date"], row["ex_date"], row["pay_date"]) == ("2024-06-03", "2024-06-04", "2024-06-07")


@pytest.mark.parametrize("pay_field", [
    "场外 红利发放日：2024年6月5日。场内 红利发放日：2024年6月7日",
    "场外：红利发放日：2024年6月5日。\n场内：红利发放日：2024年6月7日",
    "场外份额红利发放日：2024年6月5日 场内份额红利发放日：2024年6月7日",
    "场外\n红利发放日：2024年6月5日 场内\n红利发放日：2024年6月7日",
    "场外 份额 红利发放日：2024年6月5日 场内 份额 红利发放日：2024年6月7日",
    "红利发放日（场外份额）：2024年6月5日 红利发放日（场内份额）：2024年6月7日",
    "场外基金份额现金红利发放日：2024年6月5日 场内基金份额现金红利发放日：2024年6月7日",
    "场 外 现金 红利发放日：2024年6月5日 场 内 现金 红利发放日：2024年6月7日",
    "红利发放日：2024年6月5日（场外基金份额）、2024年6月7日（场内基金份额）",
])
def test_separately_labelled_venues_select_the_holder_payment(pay_field):
    date_fields = "权益登记日：2024年6月3日 除息日：2024年6月4日"
    for fields in (date_fields + " " + pay_field, pay_field + "\n" + date_fields):
        row = notice("561580", fields)
        assert row
        assert row["pay_date"] == "2024-06-07"


def test_unsupported_lof_code_cannot_become_etf_cash_dividend():
    assert notice("161505", "权益登记日：2024年6月3日 除息日：2024年6月4日 红利发放日：2024年6月7日") is None


def test_ambiguous_outside_venue_between_two_fields_is_not_admitted():
    assert notice("515080", (
        "权益登记日：2024年6月3日（场外）除息日：2024年6月4日 "
        "除息日（场内）：2024年6月4日 红利发放日：2024年6月7日"
    )) is None


def test_clear_parenthesized_headings_select_holder_venue():
    dates = "权益登记日：2024年6月3日 除息日：2024年6月4日"
    pay = "（场外）红利发放日：2024年6月5日。\n（场内）红利发放日：2024年6月7日"
    # A sentence boundary disambiguates a standalone parenthesized heading
    # from a qualifier attached to the preceding date.
    for fields in (dates + "。\n" + pay, pay + "。\n" + dates):
        row = notice("561580", fields)
        assert row
        assert row["pay_date"] == "2024-06-07"


def test_duplicate_holder_field_cannot_shadow_another_date():
    assert notice("515080", (
        "红利发放日：2024年6月5日（场内） 权益登记日：2024年6月3日 "
        "除息日：2024年6月4日 红利发放日：2024年6月7日（场内）"
    )) is None


def test_repeat_same_holder_date_is_not_multiple_events():
    row = notice("561580", (
        "权益登记日：2024年6月3日 除息日：2024年6月4日 "
        "场内：红利发放日：2024年6月7日。 红利发放日（场内）：2024年6月7日"
    ))
    assert row
    assert row["pay_date"] == "2024-06-07"


@pytest.mark.parametrize("amount", ["", "0", "0.0"])
@pytest.mark.parametrize("fields", [
    "红利发放日：2024年6月7日\n权益登记日：2024年6月3日\n除息日：2024年6月4日",
    "权益登记日：2024年6月3日\n除息日：2024年6月4日\n红利发放日：2024年6月7日",
])
def test_missing_or_zero_scheme_amount_never_borrows_other_numbers(amount, fields):
    row = parse_etf_dividend_pdf(
        f"合成示例 515080 年度2024 次数3\n本次分红方案（单位：元/10份）\n{amount}\n{fields}",
        "515080", "invented-amount",
    )
    assert row is None


@pytest.mark.parametrize(("scheme", "amount", "unit"), [
    ("本次分红方案（单位：元/10份）0.5", 0.5, "per_10_shares"),
    ("本次分红方案（单位：元/10 份基金份额）\n12.75", 12.75, "per_10_shares"),
    ("本次分红方案（单位：元/份）\n0.023", 0.023, "per_share"),
    ("本次分红方案（单位：元/份）\n1", 1.0, "per_share"),
])
def test_scheme_amount_and_unit_come_from_the_complete_scheme_cell(scheme, amount, unit):
    row = parse_etf_dividend_pdf(
        f"合成示例 561580 年度2024 次数3\n{scheme}\n"
        "红利发放日：2024年6月7日\n权益登记日：2024年6月3日\n除息日：2024年6月4日",
        "561580", "invented-amount",
    )
    assert row
    assert (row["amount"], row["amount_unit"]) == (amount, unit)


@pytest.mark.parametrize("header", [
    "本次分红方案（单位：元/份或元/10份）",
    "本次分红方案（单位：元/10份或元/份）",
    "本次分红方案（单位：元/份、元/10份）",
    "本次分红方案（单位：元/10份基金份额，税后）",
    "本次分红方案（单位：元/份未知单位）",
    "本次分红方案（单位：元/份",
])
def test_ambiguous_or_unknown_scheme_unit_cannot_admit_cash_dividend(header):
    assert parse_etf_dividend_pdf(
        f"合成示例 515080\n{header}\n1\n"
        "红利发放日：2024年6月7日 权益登记日：2024年6月3日 除息日：2024年6月4日",
        "515080", "invented-unit",
    ) is None


@pytest.mark.parametrize(("header", "unit"), [
    ("本次分红方案（单位：元/份基金份额）", "per_share"),
    ("本次分红方案（单位：元/10份基金份额，含税）", "per_10_shares"),
    ("本次分红方案(单位:元/份,含税)", "per_share"),
])
def test_explicit_issuer_unit_with_optional_gross_tax_text(header, unit):
    row = parse_etf_dividend_pdf(
        f"合成示例 561580\n{header}\n1\n"
        "红利发放日：2024年6月7日 权益登记日：2024年6月3日 除息日：2024年6月4日",
        "561580", "invented-unit",
    )
    assert row
    assert (row["amount"], row["amount_unit"]) == (1.0, unit)


@pytest.mark.parametrize("between", ["", " "])
def test_outside_venue_tightly_after_amount_is_ambiguous(between):
    assert parse_etf_dividend_pdf(
        f"合成示例 515080\n本次分红方案（单位：元/10份）0.5{between}"
        "（场外）红利发放日：2024年6月5日。场内红利发放日：2024年6月7日。"
        "权益登记日：2024年6月3日。除息日：2024年6月4日",
        "515080", "invented-amount-qualifier",
    ) is None


@pytest.mark.parametrize("separator", ["\n（场外）", "（场外）："])
def test_clear_outside_heading_does_not_qualify_scheme_amount(separator):
    row = parse_etf_dividend_pdf(
        f"合成示例 515080\n本次分红方案（单位：元/10份）0.5{separator}"
        "红利发放日：2024年6月5日。场内红利发放日：2024年6月7日。"
        "权益登记日：2024年6月3日。除息日：2024年6月4日",
        "515080", "invented-amount-qualifier",
    )
    assert row
    assert (row["amount"], row["pay_date"]) == (0.5, "2024-06-07")
