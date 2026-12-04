"""Fetch or decode the market responses archived by operator data sync."""

import calendar
import ipaddress
import json
import os
import re
from datetime import date
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from prajnatrade.asset_class import is_etf_code
from prajnatrade.snapshot import parse_iso_date

TENCENT = "tencent-day-v1"
SZSE_MONTH = "szse-calendar-month-v1"
BAOSTOCK = "baostock-day-v1"
EXCHANGE_RECORDS = "exchange-records-v1"
MARKET_EVIDENCE_KINDS = frozenset({"exchange_calendar", "price_archive", "security_profile", "trading_status"})
_PROVIDER_KINDS = {
    TENCENT: {"price_archive"}, BAOSTOCK: {"price_archive"},
    SZSE_MONTH: {"exchange_calendar"}, EXCHANGE_RECORDS: MARKET_EVIDENCE_KINDS,
}
_PREFIX = {"SSE": "sh", "SZSE": "sz"}
_TENCENT_HOSTS = ("https://web.ifzq.gtimg.cn", "https://proxy.finance.qq.com/ifzqgtimg", "https://ifzq.gtimg.cn")
_SZSE_CALENDAR_URL = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList"
_OHLC = ("open", "high", "low", "close")


def market_query(kind: str, provider: str, request: dict, *, etf: bool = False) -> tuple[str, str, str]:
    if kind not in _PROVIDER_KINDS.get(provider, ()):
        raise ValueError(f"Unsupported market provider {provider!r} for {kind!r}.")
    exchange = request.get("exchange")
    if exchange not in _PREFIX or (provider == SZSE_MONTH and exchange != "SZSE"):
        raise ValueError(f"Invalid exchange {exchange!r} for market provider {provider}.")
    start, end = (parse_iso_date(request.get(field)) for field in ("start", "end"))
    if start > end:
        raise ValueError("Market request start is after end.")
    if kind != "exchange_calendar":
        stock_code(exchange, request.get("symbol"), etf=etf)
    policies = (None, "session_close", "etf_after_close_v1") if etf else (None, "session_close")
    if request.get("availability_policy") not in policies:
        raise ValueError("Unknown market availability policy.")
    return exchange, start, end


def stock_code(exchange: str, symbol: object, *, etf: bool = False) -> str:
    if etf:
        if exchange not in _PREFIX or not isinstance(symbol, str) or not is_etf_code(exchange, symbol):
            raise ValueError(f"{exchange} {symbol!r} is outside the supported cn_etf scope.")
        return _PREFIX[exchange] + symbol
    pattern = {"SSE": r"60[0135]\d{3}", "SZSE": r"00[0-3]\d{3}"}.get(exchange)
    if pattern is None or not isinstance(symbol, str) or re.fullmatch(pattern, symbol) is None:
        raise ValueError(f"{exchange} {symbol!r} is outside the ordinary A-share main-board scope.")
    return _PREFIX[exchange] + symbol


def _month_bounds(start: str) -> tuple[str, str]:
    target = date.fromisoformat(start)
    last = calendar.monthrange(target.year, target.month)[1]
    return target.replace(day=1).isoformat(), target.replace(day=last).isoformat()


def provider_test_url() -> str | None:
    """Enable routing and clocks only in an explicitly isolated loopback test process."""
    override = os.environ.get("PRAJNATRADE_TEST_PROVIDER_URL")
    if not override:
        return None
    target = urlsplit(override)
    try:
        loopback = ipaddress.ip_address(target.hostname or "").is_loopback
    except ValueError:
        loopback = False
    if (
        os.environ.get("PRAJNATRADE_TEST_ISOLATED") != "1" or not loopback
        or target.scheme != "http" or target.username or target.password
        or target.path not in ("", "/") or target.query or target.fragment
    ):
        raise ValueError("Provider test routing requires an isolated process and a numeric loopback HTTP origin.")
    return override.rstrip("/")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Provider redirects are not accepted.")


def fetch_provider_response(url: str, params: dict, referer: str, *, body: dict | None = None) -> bytes:
    """Read fixed provider URLs; test routing never falls back to the external network."""
    override = provider_test_url()
    if override:
        original = urlsplit(url)
        url = f"{override}/{original.netloc}{original.path}"
    if params:
        url += "?" + urlencode(params)
    headers = {"Referer": referer, "User-Agent": "Mozilla/5.0"}
    data = None
    if body is not None:
        data = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        headers["Content-Type"] = "application/json"
    opener = build_opener(*([ProxyHandler({})] if override else []), _NoRedirect())
    try:
        with opener.open(Request(url, data=data, headers=headers), timeout=20) as response:
            return response.read()
    except OSError as error:
        raise ValueError(f"Could not acquire market response from {url}: {error}") from error


def fetch_market_response(kind: str, provider: str, request: dict, *, etf: bool = False) -> bytes:
    """Acquire only fixed, credential-free provider endpoints and return untouched bytes."""
    exchange, start, end = market_query(kind, provider, request, etf=etf)
    if provider == SZSE_MONTH:
        if _month_bounds(start) != (start, end):
            raise ValueError("One SZSE calendar request must cover a complete calendar month.")
        target = date.fromisoformat(start)
        return fetch_provider_response(_SZSE_CALENDAR_URL, {"month": f"{target.year}-{target.month}"}, "https://www.szse.cn/")
    if provider != TENCENT:
        raise ValueError(f"{provider} requires a local archived response path.")
    if (date.fromisoformat(end) - date.fromisoformat(start)).days > 700:
        raise ValueError("Tencent daily requests cover at most 700 calendar days each.")
    symbol = stock_code(exchange, request["symbol"], etf=etf)
    for host in _TENCENT_HOSTS:
        try:
            raw = fetch_provider_response(host + "/appstock/app/fqkline/get", {"param": f"{symbol},day,{start},{end},640,"}, "https://gu.qq.com/")
            decode_market_response(kind, provider, request, json.loads(raw), etf=etf)
        except ValueError:
            continue
        return raw
    raise ValueError(f"Tencent did not return an unadjusted daily response for {symbol} {start}–{end}.")


def decode_market_response(kind: str, provider: str, request: dict, payload: dict, *, etf: bool = False) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("A market provider response must be a JSON object.")
    exchange, start, end = market_query(kind, provider, request, etf=etf)
    if provider == EXCHANGE_RECORDS:
        if payload.get("exchange", exchange) != exchange or payload.get("symbol", request.get("symbol")) != request.get("symbol"):
            raise ValueError("Archived exchange record identity differs from its request.")
        if kind == "price_archive" and isinstance(payload.get("records"), list):
            return {**payload, "records": [
                {**{key: payload.get(key) for key in ("price_basis", "volume_unit")}, **row}
                if isinstance(row, dict) else row for row in payload["records"]
            ]}
        return payload
    if provider == SZSE_MONTH:
        return _szse_month(payload, start, end)
    symbol = stock_code(exchange, request["symbol"], etf=etf)
    if provider == BAOSTOCK:
        return {"records": _baostock_rows(payload, symbol)}
    return {"records": _tencent_rows(payload, symbol)}


def _szse_month(payload: dict, start: str, end: str) -> dict:
    rows = payload.get("data")
    if not isinstance(rows, list) or _month_bounds(start) != (start, end):
        raise ValueError("Invalid SZSE monthly calendar response or request.")
    seen, sessions = set(), []
    for row in rows:
        if not isinstance(row, dict) or str(row.get("jybz")) not in ("0", "1"):
            raise ValueError("Invalid SZSE calendar trading flag.")
        raw = row.get("jyrq")
        if isinstance(raw, str) and re.fullmatch(r"\d{8}", raw):
            raw = f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
        day = parse_iso_date(raw)
        if day in seen or not start <= day <= end:
            raise ValueError(f"Invalid or duplicate SZSE calendar date {day}.")
        seen.add(day)
        if str(row["jybz"]) == "1":
            sessions.append(day)
    if len(seen) != date.fromisoformat(end).day:
        raise ValueError("SZSE monthly calendar is incomplete.")
    return {"sessions": sessions}


def _tencent_rows(payload: dict, symbol: str) -> list[dict]:
    data = payload.get("data")
    if payload.get("code") != 0 or not isinstance(data, dict) or set(data) != {symbol}:
        raise ValueError(f"Tencent daily response identity differs from {symbol}.")
    prices = data[symbol]
    if not isinstance(prices, dict) or not isinstance(prices.get("day"), list):
        raise ValueError(f"Tencent must return unadjusted day rows for {symbol}.")
    rows = []
    for fields in prices["day"]:
        if not isinstance(fields, list) or len(fields) < 6:
            raise ValueError(f"Malformed Tencent daily row for {symbol}.")
        day, opening, close, high, low, volume = fields[:6]
        rows.append({
            "date": day, "open": opening, "high": high, "low": low, "close": close,
            "volume": volume, "volume_unit": "lots", "price_basis": "unadjusted",
        })
    return rows


def _baostock_rows(payload: dict, symbol: str) -> list[dict]:
    fields, records = payload.get("fields"), payload.get("rows")
    required = {"date", "code", *_OHLC, "volume", "preclose", "adjustflag", "tradestatus", "isST"}
    if (
        payload.get("error_code") != "0" or not isinstance(fields, list)
        or not all(isinstance(field, str) for field in fields)
        or not required <= set(fields) or len(set(fields)) != len(fields) or not isinstance(records, list)
    ):
        raise ValueError("Invalid archived BaoStock daily response.")
    rows = []
    for record in records:
        if not isinstance(record, list) or len(record) != len(fields):
            raise ValueError("Malformed archived BaoStock daily row.")
        values = dict(zip(fields, record, strict=True))
        if values["code"] != f"{symbol[:2]}.{symbol[2:]}" or values["adjustflag"] != "3":
            raise ValueError(f"BaoStock requires matching security identity and unadjusted prices for {symbol}.")
        if values["tradestatus"] not in ("0", "1") or values["isST"] not in ("0", "1"):
            raise ValueError(f"Invalid BaoStock status for {symbol} on {values['date']}.")
        # BaoStock may repeat the prior quote for a suspension. Only the
        # exchange notice can confirm the no-trade shape for sealing.
        suspended = values["tradestatus"] == "0"
        rows.append({
            "date": values["date"], **{key: values[key] if not suspended else None for key in _OHLC},
            "volume": values["volume"], "volume_unit": "shares", "price_basis": "unadjusted",
            "status": "suspended" if suspended else "trading", "risk_warning": values["isST"] == "1",
            # Published preclose can be an ex-rights reference; never use it as raw prior close.
            "price_reference": values["preclose"] if not suspended else None,
        })
    return rows
