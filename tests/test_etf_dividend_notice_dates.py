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
        "登记机构清算日期：2024年6月5日 券商结算日期：2024年6月6日"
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
    "红利发放日：2024年6月5日 场外",
    "红利发放日（场外）：2024年6月5日",
    "红利发放日：2024-06-05（场外",
    "红利发放日：2024年6月5日（场内）、2024年6月7日（场内）",
])
def test_missing_or_conflicting_holder_payment_is_not_an_event(pay_field):
    assert notice("515080", "权益登记日：2024年6月3日 除息日：2024年6月4日 " + pay_field) is None


def test_unqualified_single_dates_and_listed_iso_dates_remain_supported():
    row = notice("561580", "权益登记日：2024-06-03 除息日：2024年6月4日 现金红利发放日（场内）：2024-06-07")
    assert row
    assert (row["record_date"], row["ex_date"], row["pay_date"]) == ("2024-06-03", "2024-06-04", "2024-06-07")
