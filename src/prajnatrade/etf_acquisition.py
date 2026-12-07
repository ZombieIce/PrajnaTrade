"""Verified ETF HTTP contracts, with unresolved exchange prerequisites kept explicit."""

import calendar
import os
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from prajnatrade.market_provider import (
    SZSE_MONTH,
    TENCENT,
    fetch_provider_response,
    provider_test_url,
)

CN_TZ = ZoneInfo("Asia/Shanghai")
FINALIZATION = time(15, 31)
VOLUME_CONVENTION = (
    "Tencent unadjusted daily reported volume; rounded lots × 100 units; "
    "no post-close prints added; provider auction/post-close aggregation is unverified"
)
PREREQUISITES = (
    "independent SSE exchange calendar",
    "ETF historical listing and dated price-limit rule",
    "independent daily trading status and exchange price_reference",
    "complete ETF dividend/adjustment disclosure coverage",
)


def acquisition_clock() -> datetime:
    override = os.environ.get("PRAJNATRADE_TEST_NOW")
    if override:
        if provider_test_url() is None:
            raise ValueError("A test clock requires isolated loopback provider routing.")
        now = datetime.fromisoformat(override)
        if now.tzinfo is None:
            raise ValueError("The test clock requires an explicit timezone.")
        return now.astimezone(CN_TZ)
    return datetime.now(CN_TZ)


def latest_settled_day(now: datetime) -> str:
    today = now.date()
    return (today if now.time() >= FINALIZATION else today - timedelta(days=1)).isoformat()


def validate_discovery(descriptor: dict, payload: object) -> None:
    """Validate acquisition success without admitting any dividend/status inference."""
    if descriptor["kind"] == "listing_discovery":
        if not isinstance(payload, list):
            raise ValueError("Invalid SZSE listing discovery response.")
        reports = [
            row for row in payload if isinstance(row, dict)
            and isinstance(row.get("metadata"), dict)
            and row["metadata"].get("catalogid") == "1945" and row["metadata"].get("tabkey") == "tab1"
        ]
        if len(reports) != 1 or reports[0].get("error") is not None or not isinstance(reports[0].get("data"), list):
            raise ValueError("SZSE listing discovery query failed.")
    if descriptor["kind"] == "dividend_disclosure_discovery":
        if not isinstance(payload, dict) or payload.get("error") is not None:
            raise ValueError("SZSE ETF disclosure query failed.")
        count, rows = payload.get("announceCount"), payload.get("data")
        if type(count) is not int or count < 0 or not isinstance(rows, list) or len(rows) != count:
            raise ValueError("SZSE ETF disclosure query failed or has incomplete pagination.")
        request = descriptor["request"]
        for row in rows:
            if (
                not isinstance(row, dict) or row.get("secCode") != request["stock"]
                or not isinstance(row.get("publishTime"), str)
                or not request["seDate"][0] <= row["publishTime"][:10] <= request["seDate"][1]
            ):
                raise ValueError("SZSE ETF disclosure query returned an unrelated security/window.")


def pool_responses(pool: dict, start: str, through: str):
    """Yield untouched HTTP payloads and their canonical production request identities.

    Listing/disclosure discovery is archived but cannot substitute for historical
    status, trading rules or parsed dividend announcements.
    """
    first, last = date.fromisoformat(start), date.fromisoformat(through)
    for security in pool["securities"]:
        cursor = first
        while cursor <= last:
            stop = min(cursor + timedelta(days=699), last)
            exchange, symbol = security["exchange"], security["symbol"]
            query = {"exchange": exchange, "symbol": symbol, "start": cursor.isoformat(),
                     "end": stop.isoformat(), "availability_policy": "etf_after_close_v1"}
            code = ("sh" if exchange == "SSE" else "sz") + symbol
            url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
            params = {"param": f"{code},day,{cursor.isoformat()},{stop.isoformat()},640,"}
            yield {
                "kind": "price_archive", "provider": TENCENT, "request": query, "source": url,
                "available_at": stop.isoformat() + "T15:31:00+08:00",
            }, fetch_provider_response(url, params, "https://gu.qq.com/")
            cursor = stop + timedelta(days=1)
    cursor = first.replace(day=1)
    calendar_end = (last.replace(day=28) + timedelta(days=4)).replace(day=1)
    while cursor <= calendar_end:
        end = cursor.replace(day=calendar.monthrange(cursor.year, cursor.month)[1])
        url = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList"
        yield {
            "kind": "exchange_calendar", "provider": SZSE_MONTH, "source": url,
            "request": {"exchange": "SZSE", "start": cursor.isoformat(), "end": end.isoformat()},
        }, fetch_provider_response(url, {"month": f"{cursor.year}-{cursor.month}"}, "https://www.szse.cn/")
        cursor = end + timedelta(days=1)
    url = "https://www.szse.cn/api/report/ShowReport/data"
    yield {"kind": "listing_discovery", "source": url,
           "request": {"SHOWTYPE": "JSON", "CATALOGID": "1945"}}, fetch_provider_response(
        url, {"SHOWTYPE": "JSON", "CATALOGID": "1945"}, "https://www.szse.cn/",
    )
    for security in pool["securities"]:
        if security["exchange"] != "SZSE":
            continue
        url = "https://www.szse.cn/api/disc/announcement/annList"
        body = {"type": 3, "pageSize": 50, "pageNum": 1, "stock": [security["symbol"]],
                "channelCode": ["etfNotice_disc"], "seDate": [start, through]}
        yield {"kind": "dividend_disclosure_discovery", "source": url, "request": body}, fetch_provider_response(
            url, {}, "https://www.szse.cn/", body=body,
        )
