"""Fetch or decode the market responses archived by operator data sync."""

import calendar
import http.client
import ipaddress
import json
import os
import re
import ssl
import threading
import time
from datetime import date
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

from prajnatrade.asset_class import is_etf_code
from prajnatrade.snapshot import parse_iso_date

TENCENT = "tencent-day-v1"
TDX_DAILY = "tdx-g4day-v1"
SZSE_MONTH = "szse-calendar-month-v1"
SZSE_HALT_1798 = "szse-halt-1798-v1"
SSE_STATUS = "sse-etf-status-v1"
BAOSTOCK = "baostock-day-v1"
EXCHANGE_RECORDS = "exchange-records-v1"
MARKET_EVIDENCE_KINDS = frozenset({"exchange_calendar", "price_archive", "security_profile", "trading_status"})
_PROVIDER_KINDS = {
    TENCENT: {"price_archive"},
    TDX_DAILY: {"price_archive"},
    BAOSTOCK: {"price_archive"},
    SZSE_MONTH: {"exchange_calendar"},
    SZSE_HALT_1798: {"trading_status"},
    SSE_STATUS: {"trading_status"},
    EXCHANGE_RECORDS: MARKET_EVIDENCE_KINDS,
}
_PREFIX = {"SSE": "sh", "SZSE": "sz"}
_TENCENT_HOSTS = ("https://web.ifzq.gtimg.cn", "https://proxy.finance.qq.com/ifzqgtimg", "https://ifzq.gtimg.cn")
TENCENT_HOSTS = _TENCENT_HOSTS
_SZSE_CALENDAR_URL = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList"
_OHLC = ("open", "high", "low", "close")
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_EASTMONEY_MIN_INTERVAL = 1.55
_SZSE_MIN_INTERVAL = 1.0
_DEFAULT_HOST_MIN_INTERVAL = 0.15
_EASTMONEY_LOCK = threading.Lock()
_HOST_LOCKS: dict[str, threading.Lock] = {}
_HOST_LOCKS_GUARD = threading.Lock()
_LAST_REQUEST_AT: dict[str, float] = {}


class ProviderHTTPError(ValueError):
    """HTTP error carrying the status code returned by the provider."""

    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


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


def ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if hasattr(ssl, "OP_IGNORE_UNEXPECTED_EOF"):
        ctx.options |= ssl.OP_IGNORE_UNEXPECTED_EOF
    return ctx


def _is_eastmoney_host(host: str) -> bool:
    normalized = host.lower()
    return normalized == "pdf.dfcfw.com" or normalized == "eastmoney.com" or normalized.endswith(".eastmoney.com")


def _host_throttle(host: str) -> tuple[str, threading.Lock, float]:
    normalized = host.lower()
    if _is_eastmoney_host(normalized):
        return "eastmoney", _EASTMONEY_LOCK, _EASTMONEY_MIN_INTERVAL
    with _HOST_LOCKS_GUARD:
        lock = _HOST_LOCKS.setdefault(normalized, threading.Lock())
    interval = _SZSE_MIN_INTERVAL if normalized.endswith(".szse.cn") or normalized == "szse.cn" else _DEFAULT_HOST_MIN_INTERVAL
    return normalized, lock, interval


def _is_retryable_http_error(error: HTTPError) -> bool:
    return error.code in _RETRYABLE_STATUS_CODES


def fetch_provider_response(
    url: str,
    params: dict,
    referer: str,
    *,
    body: dict | None = None,
    timeout: int = 20,
    max_retries: int = 3,
) -> bytes:
    """Read fixed provider URLs; test routing never falls back to the external network."""
    if max_retries < 1:
        raise ValueError("max_retries must be at least 1.")
    original = urlsplit(url)
    host = original.hostname or ""
    override = provider_test_url()
    request_url = f"{override}/{original.netloc}{original.path}" if override else url
    if params:
        request_url += "?" + urlencode(params)
    headers = {
        "Referer": referer,
        "User-Agent": _BROWSER_UA,
        "Accept": "application/json, text/plain, */*",
        "Connection": "close",
    }
    data = None
    if body is not None:
        data = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        headers["Content-Type"] = "application/json"
    handlers = [*([ProxyHandler({})] if override else []), HTTPSHandler(context=ssl_context()), _NoRedirect()]
    opener = build_opener(*handlers)
    throttle_active = (not override) or os.environ.get("PRAJNATRADE_TEST_ENABLE_THROTTLE") == "1"
    bucket, lock, min_interval = _host_throttle(host)

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        with lock:
            if throttle_active:
                last_at = _LAST_REQUEST_AT.get(bucket)
                if last_at is not None:
                    wait = min_interval - (time.monotonic() - last_at)
                    if wait > 0:
                        time.sleep(wait)
            try:
                with opener.open(Request(request_url, data=data, headers=headers), timeout=timeout) as response:
                    return response.read()
            except HTTPError as error:
                last_error = error
                if not _is_retryable_http_error(error):
                    raise ProviderHTTPError(
                        f"Could not acquire market response from {request_url}: HTTP {error.code}",
                        status_code=error.code,
                    ) from error
                if attempt == max_retries:
                    raise ProviderHTTPError(
                        f"Could not acquire market response from {request_url}: HTTP {error.code}",
                        status_code=error.code,
                    ) from error
            except (
                http.client.RemoteDisconnected,
                http.client.IncompleteRead,
                ssl.SSLError,
                TimeoutError,
                ConnectionError,
                URLError,
                OSError,
            ) as error:
                last_error = error
                if attempt == max_retries:
                    raise ValueError(f"Could not acquire market response from {request_url}: {error}") from error
            finally:
                if throttle_active:
                    _LAST_REQUEST_AT[bucket] = time.monotonic()
        time.sleep((0.01 if override else 1.0) * attempt)
    raise ValueError(f"Could not acquire market response from {request_url}: {last_error}")


def fetch_tencent_daily(symbol: str, start: str, end: str, *, etf: bool = False) -> tuple[str, bytes]:
    """Acquire unadjusted Tencent daily bars rotating across the three verified endpoints."""
    if not isinstance(symbol, str) or len(symbol) < 3 or symbol[:2] not in ("sh", "sz"):
        raise ValueError(f"Invalid prefixed Tencent symbol {symbol!r}.")
    exchange = "SSE" if symbol.startswith("sh") else "SZSE"
    code = symbol[2:]
    request = {
        "exchange": exchange,
        "symbol": code,
        "start": start,
        "end": end,
        "availability_policy": "etf_after_close_v1" if etf else "session_close",
    }
    market_query("price_archive", TENCENT, request, etf=etf)
    if (date.fromisoformat(end) - date.fromisoformat(start)).days > 700:
        raise ValueError("Tencent daily requests cover at most 700 calendar days each.")
    for host in _TENCENT_HOSTS:
        source_url = host + "/appstock/app/fqkline/get"
        try:
            raw = fetch_provider_response(source_url, {"param": f"{symbol},day,{start},{end},640,"}, "https://gu.qq.com/")
            decode_market_response("price_archive", TENCENT, request, json.loads(raw), etf=etf)
        except ValueError:
            continue
        return source_url, raw
    raise ValueError(f"Tencent did not return an unadjusted daily response for {symbol} {start}–{end}.")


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
    symbol = stock_code(exchange, request["symbol"], etf=etf)
    _, raw = fetch_tencent_daily(symbol, start, end, etf=etf)
    return raw


def decode_market_response(kind: str, provider: str, request: dict, payload: dict, *, etf: bool = False) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("A market provider response must be a JSON object.")
    exchange, start, end = market_query(kind, provider, request, etf=etf)
    if provider in (EXCHANGE_RECORDS, TDX_DAILY, SZSE_HALT_1798, SSE_STATUS):
        if payload.get("exchange", exchange) != exchange or payload.get("symbol", request.get("symbol")) != request.get("symbol"):
            raise ValueError("Archived exchange record identity differs from its request.")
        if kind == "price_archive":
            records = payload.get("records")
            if not isinstance(records, list):
                raise ValueError(f"Price archive for {provider} requires a records list.")
            defaults = (
                {"price_basis": "unadjusted", "volume_unit": "shares"}
                if provider == TDX_DAILY
                else {key: payload.get(key) for key in ("price_basis", "volume_unit")}
            )
            return {
                **payload,
                "records": [
                    {**defaults, **row} if isinstance(row, dict) else row
                    for row in records
                ],
            }
        if kind == "trading_status" and provider in (SZSE_HALT_1798, SSE_STATUS):
            if not isinstance(payload.get("records"), list):
                raise ValueError(f"Trading status archive for {provider} requires a records list.")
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
