"""Normalize audited A-share provider responses without discarding raw evidence."""

import json
import re
import zipfile
import zlib
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Protocol

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import PriceBasis
from prajna_core.contracts.schema import session

_PRICE_BASES: dict[str, PriceBasis] = {
    "": "unadjusted", "raw": "unadjusted", "none": "unadjusted", "unadjusted": "unadjusted",
    "qfq": "forward_adjusted", "forward_adjusted": "forward_adjusted",
    "hfq": "backward_adjusted", "backward_adjusted": "backward_adjusted",
}


class Transport(Protocol):
    def __call__(self, url: str, params: dict, referer: str, *, timeout: int = 20) -> bytes: ...


class ArchiveResponse(Protocol):
    def __call__(self, descriptor: dict, raw: bytes, collected_at: str, /) -> dict: ...


def canonical_price_basis(value: str) -> PriceBasis:
    if value not in _PRICE_BASES:
        raise ValueError(f"Unsupported provider price basis: {value!r}.")
    return _PRICE_BASES[value]


def _decimal(value: object, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"Invalid provider {field}: {value!r}.")
    try:
        number = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"Invalid provider {field}: {value!r}.") from error
    if not number.is_finite():
        raise ValueError(f"Non-finite provider {field}: {value!r}.")
    return number


def _json_object(raw: bytes) -> dict:
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Expected a provider JSON object.")
    return payload


def parse_tencent_daily(
    raw: bytes, exchange: str, symbol: str, *, etf: bool = False,
) -> list[dict]:
    payload = legacy_v1.decode_market_response(
        "price_archive", legacy_v1.TENCENT,
        {"exchange": exchange, "symbol": symbol, "start": "1900-01-01", "end": "9999-12-31"},
        _json_object(raw), etf=etf,
    )
    rows = {}
    for row in payload["records"]:
        day = session(row["date"], "Tencent date")
        opening, high, low, close = (
            float(_decimal(row[field], field)) for field in ("open", "high", "low", "close")
        )
        shares = _decimal(row["volume"], "Tencent lots") * 100
        if (
            not 0 < low <= min(opening, close) <= max(opening, close) <= high < float("inf")
            or not 0 <= shares < 2**63 or shares != shares.to_integral_value()
            or day in rows
        ):
            raise ValueError(f"Invalid or duplicate Tencent OHLCV for {symbol} on {day}.")
        rows[day] = {
            "date": day, "open": opening, "high": high, "low": low, "close": close,
            "volume": int(shares), "volume_unit": "shares", "source_volume_unit": "lots",
            "amount": None, "price_basis": "unadjusted",
        }
    return [rows[day] for day in sorted(rows)]


def parse_eastmoney_dividend_page(raw: bytes, symbol: str) -> dict:
    """Parse one vendor page, not evidence that all dividends were discovered."""
    payload = _json_object(raw)
    result = payload.get("result")
    if payload.get("code") != 0 or payload.get("success") is not True or not isinstance(result, dict):
        raise ValueError(f"Eastmoney dividend request failed for {symbol}.")
    pages, count, data = (result.get(field) for field in ("pages", "count", "data"))
    if (
        type(pages) is not int or type(count) is not int or pages < 1
        or not isinstance(data, list) or count < len(data)
        or (pages == 1 and count != len(data)) or (count and not data)
    ):
        raise ValueError(f"Invalid Eastmoney dividend pagination for {symbol}.")
    records = []
    for row in data:
        if not isinstance(row, dict) or row.get("SECURITY_CODE") != symbol or "PRETAX_BONUS_RMB" not in row:
            raise ValueError(f"Invalid Eastmoney dividend record for {symbol}.")
        amount = row["PRETAX_BONUS_RMB"]
        source_amount = _decimal(amount, "Eastmoney RMB per ten shares") if amount is not None else None
        if source_amount is not None and source_amount < 0:
            raise ValueError(f"Negative Eastmoney dividend for {symbol}.")
        records.append({
            "symbol": symbol, "source_role": "vendor",
            "source_amount": str(source_amount) if source_amount is not None else None,
            "source_unit": "CNY_per_10_shares",
            "cash_per_share": str(source_amount / 10) if source_amount is not None else None,
            "record_date": _eastmoney_date(row.get("EQUITY_RECORD_DATE")),
            "ex_date": _eastmoney_date(row.get("EX_DIVIDEND_DATE")),
            "notice_date": _eastmoney_date(row.get("NOTICE_DATE")),
            "pay_date": None,
        })
    return {"pages": pages, "count": count, "records": records}


def _eastmoney_date(value: object) -> str | None:
    if value is None:
        return None
    day = value.removesuffix(" 00:00:00") if isinstance(value, str) else value
    return session(day, "Eastmoney dividend date")


def parse_sina_factors(raw: bytes, exchange: str, symbol: str, kind: str, *, etf: bool = True) -> list[dict]:
    """Parse ETF factor evidence; never infer issuer terms or adjust OHLC here."""
    prefixed = legacy_v1.stock_code(exchange, symbol, etf=etf)
    text = raw.decode("utf-8").lstrip()
    prefix = re.match(rf"var\s+{prefixed}{kind}\s*=\s*(?=\{{)", text) if kind in ("qfq", "hfq") else None
    if prefix is None:
        raise ValueError(f"Sina factor response does not identify {prefixed} {kind}.")
    payload, _ = json.JSONDecoder().raw_decode(text, prefix.end())
    if not isinstance(payload, dict):
        raise ValueError(f"Invalid Sina factor response for {prefixed} {kind}.")
    rows = payload.get("data")
    if (
        not isinstance(rows, list)
        or type(payload.get("total")) is not int
        or payload["total"] != len(rows)
        or any(
            not isinstance(row, dict) or any(isinstance(row.get(key), bool) for key in ("f", "s", "u"))
            for row in rows
        )
    ):
        raise ValueError(f"Sina factor response is incomplete or malformed for {prefixed} {kind}.")
    if not etf:
        parsed = []
        for row in rows:
            day = session(row.get("d"), "Sina factor date")
            factor = float(_decimal(row.get("f"), "Sina stock factor"))
            if not 0 < factor < float("inf") or "s" in row or "u" in row:
                raise ValueError(f"Invalid stock factor for {prefixed} {kind} on {day}.")
            parsed.append({"date": day, "factor": factor, "price_basis": canonical_price_basis(kind)})
        if not parsed or len({row["date"] for row in parsed}) != len(parsed):
            raise ValueError(f"Empty or duplicate Sina stock factors for {prefixed} {kind}.")
        return sorted(parsed, key=lambda row: row["date"])
    try:
        parsed = sorted(legacy_v1.parse_sina_adjust_js(raw, symbol, kind), key=lambda row: row["date"])
    except (TypeError, OverflowError) as error:
        raise ValueError(f"Malformed Sina factor values for {prefixed} {kind}.") from error
    edge = parsed[-1] if kind == "qfq" else parsed[0]
    if len({row["date"] for row in parsed}) != len(parsed) or (edge["split"], edge["dividend"]) != (1, 0):
        raise ValueError(f"Sina factor response has duplicate dates or an invalid {kind} basis for {prefixed}.")
    return [{**row, "price_basis": canonical_price_basis(kind)} for row in parsed]


def parse_tdx_daily(
    raw: bytes, day: str, targets: dict[str, set[str]], *, etf: bool = True,
) -> dict[tuple[str, str], dict]:
    """Normalize requested TDX records; an all-zero block is only a vendor observation."""
    if not any(targets.values()):
        raise ValueError("TDX daily archive requires at least one target.")
    for exchange, symbols in targets.items():
        for symbol in symbols:
            legacy_v1.stock_code(exchange, symbol, etf=etf)
    try:
        rows = legacy_v1.parse_tdx_daily_package(raw, day, targets)
    except (zipfile.BadZipFile, EOFError, zlib.error) as error:
        raise ValueError(f"Cannot decompress the TDX daily archive for {day}.") from error
    for (exchange, symbol), row in rows.items():
        if row["amount"] < 0 or row["volume"] >= 2**63:
            raise ValueError(f"Invalid TDX units for {exchange} {symbol} on {day}.")
        row.update(
            volume_unit="shares", source_volume_unit="shares",
            amount_unit="CNY", price_basis=canonical_price_basis("raw"),
        )
    return rows


class TencentWindowError(ValueError):
    """The provider returned bars inconsistent with the requested window."""


def tencent_daily_windows(start: str, end: str):
    """Split inclusive date bounds below the provider's practical request limit."""
    cursor, last = date.fromisoformat(start), date.fromisoformat(end)
    while cursor <= last:
        stop = cursor + timedelta(days=min(699, (last - cursor).days))
        yield cursor.isoformat(), stop.isoformat()
        if stop == last:
            break
        cursor = stop + timedelta(days=1)


def parse_tencent_window(
    raw: bytes, exchange: str, symbol: str, start: str, end: str, *, etf: bool,
) -> list[dict]:
    """Validate a captured window before either caching or replaying it."""
    bars = parse_tencent_daily(raw, exchange, symbol, etf=etf)
    if len(bars) >= 640 or any(not start <= row["date"] <= end for row in bars):
        raise TencentWindowError("Tencent response is truncated or outside its requested interval.")
    return bars


def acquire_tencent_daily(
    exchange: str, symbol: str, start: str, end: str, collected_at: str, *,
    etf: bool, transport: Transport, archive: ArchiveResponse,
):
    """Select the first valid Tencent endpoint for each disjoint date request."""
    prefixed = legacy_v1.stock_code(exchange, symbol, etf=etf)
    for cursor, stop in tencent_daily_windows(start, end):
        request = {
            "exchange": exchange, "symbol": symbol, "start": cursor, "end": stop,
            "availability_policy": "etf_after_close_v1" if etf else "session_close",
        }
        params = {"param": f"{prefixed},day,{cursor},{stop},640,"}
        errors, inconsistent = [], False
        for host in legacy_v1.TENCENT_HOSTS:
            url = host + "/appstock/app/fqkline/get"
            descriptor = {"provider": legacy_v1.TENCENT, "source": url, "request": request, "params": params}
            raw = None
            try:
                raw = transport(url, params, "https://gu.qq.com/")
                bars = parse_tencent_window(raw, exchange, symbol, cursor, stop, etf=etf)
            except (ValueError, OSError) as error:
                reason = str(error)
                errors.append(f"{url}: {reason}")
                inconsistent |= isinstance(error, TencentWindowError)
                archive(
                    {**descriptor, "kind": "provider_selection", "outcome": "rejected", "reason": reason,
                     "has_response": raw is not None},
                    raw if raw is not None else b"", collected_at,
                )
                continue
            archive({**descriptor, "kind": "provider_selection", "outcome": "selected"}, raw, collected_at)
            yield descriptor, raw, bars
            break
        else:
            error_class = TencentWindowError if inconsistent else ValueError
            raise error_class(f"Tencent unadjusted daily acquisition failed for {symbol} {cursor}–{stop}: "
                              + "; ".join(errors))


def acquire_etf_factors(
    exchange: str, symbol: str, start: str, end: str, collected_at: str, *,
    transport: Transport, archive: ArchiveResponse,
) -> list[dict]:
    """Archive paired vendor factors and return the implied events for corroboration."""
    prefixed = legacy_v1.stock_code(exchange, symbol, etf=True)
    responses = []
    for kind in ("qfq", "hfq"):
        url = f"https://finance.sina.com.cn/realstock/company/{prefixed}/{kind}.js"
        raw = transport(url, {}, "https://finance.sina.com.cn/")
        archive({
            "kind": "adjustment_factors", "provider": "sina", "source": url,
            "request": {"symbol": symbol, "exchange": exchange, "kind": kind},
            "price_basis": canonical_price_basis(kind),
        }, raw, collected_at)
        if parse_sina_factors(raw, exchange, symbol, kind)[0]["date"] > start:
            raise ValueError(f"Sina {kind} factors for {symbol} do not cover {start}.")
        responses.append(raw)
    return legacy_v1.extract_sina_etf_events(responses[0], responses[1], symbol, start, end)


def acquire_tdx_daily(
    day: str, targets: dict[str, set[str]], collected_at: str, *,
    etf: bool, transport: Transport, archive: ArchiveResponse,
) -> tuple[dict, dict[tuple[str, str], dict]]:
    """Acquire one explicit TDX package, retaining the ZIP independently of replay rows."""
    url = f"https://www.tdx.com.cn/products/data/data/g4day/{day.replace('-', '')}.zip"
    descriptor = {"kind": "provider_selection", "provider": legacy_v1.TDX_DAILY,
                  "source": url, "request": {"date": day}}
    raw = None
    try:
        raw = transport(url, {}, "https://www.tdx.com.cn/", timeout=60)
        rows = parse_tdx_daily(raw, day, targets, etf=etf)
    except (ValueError, OSError) as error:
        reason = (f"TDX {day} has no published package"
                  if isinstance(error, legacy_v1.ProviderHTTPError) and error.status_code == 404
                  else f"TDX {day} acquisition failed: {error}")
        archive({**descriptor, "outcome": "rejected", "reason": reason,
                 "has_response": raw is not None}, raw if raw is not None else b"", collected_at)
        raise ValueError(reason) from error
    original = archive({**descriptor, "outcome": "selected"}, raw, collected_at)
    return {"source": url, "original": original}, rows
