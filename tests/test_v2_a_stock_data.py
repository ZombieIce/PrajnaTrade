import json
from pathlib import Path

import pytest
from test_etf_sync_cli import build_tdx_zip

from prajna_core.adapters import a_stock_data

FIXTURES = Path(__file__).parent / "fixtures" / "a_stock_data_v3.10.5"


def test_tencent_requires_raw_bars_and_keeps_the_reported_volume_unit():
    raw = (FIXTURES / "tencent_sh510300_day.json").read_bytes()
    first, *_ = a_stock_data.parse_tencent_daily(raw, "SSE", "510300", etf=True)
    assert first == {
        "date": "2026-12-03",
        "open": 4.137,
        "close": 4.129,
        "high": 4.153,
        "low": 4.123,
        "volume": 593_608_200,
        "volume_unit": "shares",
        "source_volume_unit": "lots",
        "amount": None,
        "price_basis": "unadjusted",
    }
    payload = json.loads(raw)
    node = payload["data"]["sh510300"]
    node["qfqday"] = node.pop("day")
    with pytest.raises(ValueError, match="unadjusted"):
        a_stock_data.parse_tencent_daily(json.dumps(payload).encode(), "SSE", "510300", etf=True)


def test_eastmoney_cash_is_per_ten_shares_and_not_issuer_terms():
    raw = (FIXTURES / "eastmoney_600519_dividend.json").read_bytes()
    page = a_stock_data.parse_eastmoney_dividend_page(raw, "600519")
    assert (page["pages"], page["count"]) == (3, 29)
    first = page["records"][0]
    assert first["source_role"] == "vendor"
    assert first["source_amount"] == "280.2423"
    assert first["cash_per_share"] == "28.02423"
    assert first["pay_date"] is None


def test_sina_etf_factors_keep_cash_and_split_outside_execution_prices():
    raw = (FIXTURES / "sina_sh510300_qfq.js").read_bytes()
    factors = a_stock_data.parse_sina_factors(raw, "SSE", "510300", "qfq")
    assert len(factors) == 15
    assert next(row for row in factors if row["date"] == "2025-06-18") == {
        "date": "2025-06-18", "split": 1.0, "dividend": 0.123, "price_basis": "forward_adjusted",
    }
    with pytest.raises(ValueError, match="Sina"):
        a_stock_data.parse_sina_factors(raw, "SSE", "510300", "hfq")


def test_tdx_preserves_exact_shares_and_yuan_and_rejects_missing_symbols():
    day = "2026-12-03"
    raw = build_tdx_zip(day, {"sh": [{
        "code": "510300", "prev_close": 4.1, "open": 4.137, "close": 4.129,
        "high": 4.153, "low": 4.123, "volume": 593_608_163, "amount": 2_447_849_886.61,
    }]})
    rows = a_stock_data.parse_tdx_daily(raw, day, {"SSE": {"510300"}})
    assert rows["SSE", "510300"] == {
        "date": day, "open": 4.137, "close": 4.129, "high": 4.153, "low": 4.123,
        "volume": 593_608_163, "volume_unit": "shares", "source_volume_unit": "shares",
        "amount": 2_447_849_886.61, "amount_unit": "CNY", "price_basis": "unadjusted",
        "price_reference": 4.1,
    }
    with pytest.raises(ValueError, match="missing.*510500"):
        a_stock_data.parse_tdx_daily(raw, day, {"SSE": {"510300", "510500"}})
