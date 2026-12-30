"""Verified ETF HTTP acquisition, binary/PDF decoders, and cross-checks."""

from __future__ import annotations

import calendar
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import zipfile
import zlib
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from prajnatrade.asset_class import is_etf_code
from prajnatrade.market_provider import (
    SZSE_MONTH,
    decode_market_response,
    fetch_provider_response,
    provider_test_url,
    stock_code,
)
from prajnatrade.snapshot import parse_iso_date

CN_TZ = ZoneInfo("Asia/Shanghai")
FINALIZATION = time(15, 31)
VOLUME_CONVENTION = (
    "TDX official post-close package (g4day/{ymd}.zip) reports exact continuous-auction share volume "
    "(0 diff vs SSE yunhq, excludes SZSE post-close/block prints) and exact-tick (0.001) exchange "
    "prev_close (price_reference); Tencent unadjusted daily bars (fqkline/get) report rounded lots × 100 "
    "units for all SSE/SZSE ETFs including STAR 588xxx (empirically within ±50 shares of TDX exact volume)"
)
SEED_PREREQUISITES = (
    "independent SSE exchange calendar",
    "ETF historical listing and dated price-limit rule",
)

_SZSE_MONTH_URL = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList"
_SZSE_REPORT_URL = "https://www.szse.cn/api/report/ShowReport/data"
_SZSE_ANN_URL = "https://www.szse.cn/api/disc/announcement/annList"
_SSE_ETF_LIST_URL = "https://query.sse.com.cn/commonQuery.do"
_EM_ANN_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"
_EM_PDF_TPL = "https://pdf.dfcfw.com/pdf/H2_{art_code}_1.pdf"
_TDX_ZIP_TPL = "https://www.tdx.com.cn/products/data/data/g4day/{ymd}.zip"
_SINA_FACTOR_TPL = "https://finance.sina.com.cn/realstock/company/{prefixed}/{kind}.js"

_TDX_COD_RECORD = 150
_TDX_MD1_BLOCK = 512
_EXCHANGE_TO_TDX_MARKET = {"SSE": "sh", "SZSE": "sz", "BSE": "bj"}

_HALT_TITLE_EXCLUDES = (
    "估值方法",
    "估值调整",
    "停牌股票",
    "大额申购",
    "电子交易",
    "系统停机",
    "暂停申购",
    "暂停赎回",
    "暂停部分",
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
    kind = descriptor["kind"]
    if kind == "listing_discovery":
        if descriptor.get("exchange") == "SSE":
            if not isinstance(payload, dict) or not isinstance(payload.get("result"), list):
                raise ValueError("Invalid SSE ETF listing discovery response.")
            return
        if not isinstance(payload, list):
            raise ValueError("Invalid SZSE listing discovery response.")
        reports = [
            row for row in payload if isinstance(row, dict)
            and isinstance(row.get("metadata"), dict)
            and row["metadata"].get("catalogid") == "1945" and row["metadata"].get("tabkey") == "tab1"
        ]
        if len(reports) != 1 or reports[0].get("error") is not None or not isinstance(reports[0].get("data"), list):
            raise ValueError("SZSE listing discovery query failed.")
    elif kind == "dividend_disclosure_discovery":
        if not isinstance(payload, dict) or payload.get("error") is not None:
            raise ValueError("SZSE ETF disclosure query failed.")
        count, rows = payload.get("announceCount"), payload.get("data")
        if type(count) is not int or count < 0 or not isinstance(rows, list):
            raise ValueError("SZSE ETF disclosure query failed or has malformed pagination.")
        request = descriptor["request"]
        for row in rows:
            raw_sec = row.get("secCode") if isinstance(row, dict) else None
            sec_codes = (
                {c for c in raw_sec if isinstance(c, str)}
                if isinstance(raw_sec, list)
                else ({raw_sec} if isinstance(raw_sec, str) else set())
            )
            if (
                not isinstance(row, dict) or not (sec_codes & set(request["stock"]))
                or not isinstance(row.get("publishTime"), str)
                or not request["seDate"][0] <= row["publishTime"][:10] <= request["seDate"][1]
            ):
                raise ValueError("SZSE ETF disclosure query returned an unrelated security/window.")


def fetch_tdx_daily_package(day: str) -> tuple[str, bytes]:
    """Download one daily TDX post-close zip archive containing exact share volumes and prev_close."""
    ymd = parse_iso_date(day).replace("-", "")
    url = _TDX_ZIP_TPL.format(ymd=ymd)
    return url, fetch_provider_response(url, {}, "https://www.tdx.com.cn/", timeout=60)


def parse_tdx_daily_package(
    content: bytes,
    day: str,
    targets: dict[str, set[str]],
    *, inventory: bool = False,
) -> dict[tuple[str, str], dict]:
    """Decode TDX .cod (150B/record) and .md1 (512B/block) for selected codes. Inventory retains gaps and unpriced observations."""
    day = parse_iso_date(day)
    ymd_short = day.replace("-", "")[2:]
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as error:
        raise ValueError(f"TDX post-close archive for {day} is not a valid zip file.") from error
    names = set(archive.namelist())
    if len(names) != len(archive.namelist()):
        raise ValueError("Duplicate TDX archive members")
    results: dict[tuple[str, str], dict] = {}
    for exchange, symbols in sorted(targets.items()):
        if not symbols:
            continue
        market = _EXCHANGE_TO_TDX_MARKET.get(exchange)
        if market is None or (exchange == "BSE" and not inventory):
            raise ValueError(f"Unsupported exchange {exchange!r} for TDX package.")
        cod_name, md1_name = f"{market}{ymd_short}.cod", f"{market}{ymd_short}.md1"
        if cod_name not in names or md1_name not in names:
            raise ValueError(f"TDX post-close archive for {day} is missing {cod_name}/{md1_name}.")
        cod, md1 = archive.read(cod_name), archive.read(md1_name)
        if len(cod) % _TDX_COD_RECORD or len(md1) % _TDX_MD1_BLOCK:
            raise ValueError(f"TDX {market} archive for {day} has truncated .cod/.md1 blocks.")
        total_records = len(cod) // _TDX_COD_RECORD
        total_blocks = len(md1) // _TDX_MD1_BLOCK
        if not total_records or total_records != total_blocks:
            raise ValueError(f"TDX {market} archive for {day} record/block count mismatch.")
        seen_codes, seen_seqs = set(), set()
        for offset in range(0, len(cod), _TDX_COD_RECORD):
            record = cod[offset : offset + _TDX_COD_RECORD]
            code = record[0:6].rstrip(b"\x00 ").decode("ascii", "replace")
            seq = struct.unpack("<H", record[32:34])[0]
            if not re.fullmatch(r"[0-9]{6}", code):
                raise ValueError(f"TDX {market} code table on {day} contains non-6-digit code {code!r}.")
            if code in seen_codes or seq in seen_seqs or seq >= total_blocks:
                raise ValueError(f"TDX {market} code table on {day} has duplicate/out-of-range seq ({code}, {seq}).")
            seen_codes.add(code)
            seen_seqs.add(seq)
            if code not in symbols:
                continue
            block = md1[seq * _TDX_MD1_BLOCK : (seq + 1) * _TDX_MD1_BLOCK]
            prev_close = struct.unpack("<d", block[4:12])[0]
            open_, high, low, close = struct.unpack("<4d", block[12:44])
            volume = struct.unpack("<Q", block[56:64])[0]
            amount = struct.unpack("<d", block[72:80])[0]
            if not all(math.isfinite(val) for val in (prev_close, open_, high, low, close, amount)):
                raise ValueError(f"TDX {exchange} {code} on {day} contains non-finite numbers.")
            if prev_close <= 0 and not inventory:
                raise ValueError(f"TDX {exchange} {code} on {day} lacks positive prev_close.")
            try:
                name = record[40:72].split(b"\x00")[0].decode("gbk").strip()
            except UnicodeDecodeError as error:
                raise ValueError(f"TDX {exchange} {code} on {day} has invalid GBK name.") from error
            if inventory:
                if not name:
                    raise ValueError(f"Unnamed TDX security {exchange} {code}")
                if min(prev_close, open_, high, low, close, volume, amount) <= 0:
                    empty = not any((open_, high, low, close, volume, amount)) and prev_close >= 0
                    results[exchange, code] = {
                        "date": day, "price_reference": round(prev_close, 4),
                        "status": "zero_block" if empty else "incomplete",
                    }
                    continue
            if open_ == 0 and high == 0 and low == 0 and close == 0 and volume == 0:
                results[exchange, code] = {
                    "date": day,
                    "open": None,
                    "high": None,
                    "low": None,
                    "close": None,
                    "volume": 0,
                    "amount": 0.0,
                    "price_reference": round(prev_close, 4),
                    "status": "suspended",
                }
            else:
                if min(open_, high, low, close) <= 0 or volume <= 0:
                    raise ValueError(f"TDX {exchange} {code} on {day} has incomplete/non-positive OHLCV.")
                results[exchange, code] = {
                    "date": day,
                    "open": round(open_, 4),
                    "high": round(high, 4),
                    "low": round(low, 4),
                    "close": round(close, 4),
                    "volume": int(volume),
                    "amount": round(amount, 2),
                    "price_reference": round(prev_close, 4),
                }
        missing = sorted(symbols - {symbol for ex, symbol in results if ex == exchange})
        if missing and not inventory:
            raise ValueError(f"TDX post-close archive for {day} is missing target {exchange} ETF(s): {', '.join(missing)}.")
    return results


def fetch_szse_calendar_months(
    start: str,
    stop: str,
    *,
    need_next_session: bool = True,
) -> list[tuple[dict, bytes]]:
    """Fetch complete SZSE calendar months covering [start, stop] and next session when needed."""
    first = date.fromisoformat(parse_iso_date(start)).replace(day=1)
    last_date = date.fromisoformat(parse_iso_date(stop))
    last_month = last_date.replace(day=1)

    def _fetch_one(month_start: date) -> tuple[dict, bytes, list[str]]:
        month_end = month_start.replace(day=calendar.monthrange(month_start.year, month_start.month)[1])
        request = {"exchange": "SZSE", "start": month_start.isoformat(), "end": month_end.isoformat()}
        raw = fetch_provider_response(
            _SZSE_MONTH_URL,
            {"month": f"{month_start.year}-{month_start.month}"},
            "https://www.szse.cn/",
        )
        decoded = decode_market_response("exchange_calendar", SZSE_MONTH, request, json.loads(raw), etf=True)
        descriptor = {
            "kind": "exchange_calendar",
            "provider": SZSE_MONTH,
            "source": _SZSE_MONTH_URL,
            "request": request,
        }
        return descriptor, raw, decoded["sessions"]

    collected: list[tuple[dict, bytes]] = []
    cursor = first
    last_sessions: list[str] = []
    while cursor <= last_month:
        descriptor, raw, sessions = _fetch_one(cursor)
        collected.append((descriptor, raw))
        last_sessions = sessions
        cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)

    if need_next_session and not any(day > stop for day in last_sessions):
        descriptor, raw, _ = _fetch_one(cursor)
        collected.append((descriptor, raw))
    return collected


def _collect_paginated(fetch_page, label: str, symbol: str) -> tuple[list[tuple[dict, bytes]], list[dict]]:
    pages: list[tuple[dict, bytes]] = []
    all_rows: list[dict] = []
    page = 1
    expected_total: int | None = None
    expected_pages: int | None = None
    while True:
        descriptor, raw, total, page_count, rows, is_done = fetch_page(page)
        pages.append((descriptor, raw))
        if total == 0:
            if rows:
                raise ValueError(f"{label} for {symbol} reported count=0 with non-empty data.")
            return pages, []
        if expected_total is None:
            expected_total = total
            expected_pages = page_count
        elif expected_total != total or expected_pages != page_count:
            raise ValueError(f"{label} pagination changed mid-query for {symbol}.")
        if not rows:
            raise ValueError(f"{label} page {page} for {symbol} is unexpectedly empty.")
        all_rows.extend(rows)
        if is_done(page, len(all_rows), total, page_count):
            break
        page += 1
    if expected_total is not None and len(all_rows) != expected_total:
        raise ValueError(f"{label} count mismatch for {symbol}: {len(all_rows)} != {expected_total}.")
    return pages, all_rows


def fetch_szse_halts(symbol: str, start: str, end: str) -> tuple[list[tuple[dict, bytes]], list[dict]]:
    """Query SZSE CATALOGID=1798 halt/resumption records with exact case-sensitive parameters."""

    def _fetch_page(page: int):
        params = {
            "SHOWTYPE": "JSON",
            "CATALOGID": "1798",
            "TABKEY": "tab1",
            "txtDmorjc": symbol,
            "txtKsrq": start,
            "txtZzrq": end,
            "PAGENO": str(page),
        }
        raw = fetch_provider_response(_SZSE_REPORT_URL, params, "https://www.szse.cn/")
        payload = json.loads(raw)
        if not isinstance(payload, list):
            raise ValueError(f"SZSE 1798 halt response for {symbol} must be a JSON array.")
        reports = [
            row for row in payload
            if isinstance(row, dict)
            and isinstance(row.get("metadata"), dict)
            and row["metadata"].get("catalogid") == "1798"
            and row["metadata"].get("tabkey") == "tab1"
        ]
        if len(reports) != 1 or reports[0].get("error") is not None:
            raise ValueError(f"SZSE 1798 halt query failed for {symbol}.")
        meta = reports[0]["metadata"]
        data = reports[0].get("data")
        recordcount, pagecount = meta.get("recordcount"), meta.get("pagecount")
        if (
            type(recordcount) is not int or recordcount < 0
            or type(pagecount) is not int or pagecount < 0
            or not isinstance(data, list)
        ):
            raise ValueError(f"SZSE 1798 halt query for {symbol} returned malformed pagination.")
        for row in data:
            if not isinstance(row, dict) or row.get("zqdm") != symbol:
                raise ValueError(f"SZSE 1798 halt query returned unexpected security {row!r} for {symbol}.")
        descriptor = {"kind": "szse_halt_discovery", "source": _SZSE_REPORT_URL, "request": params}
        return descriptor, raw, recordcount, pagecount, data, lambda pg, _n, _tot, pc: pg >= pc

    return _collect_paginated(_fetch_page, "SZSE 1798 halt query", symbol)


def _parse_szse_stamp(value: object, *, is_end: bool) -> tuple[str, str]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing SZSE halt timestamp {value!r}.")
    text = value.strip()
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:\s+(.+))?", text)
    if not match:
        raise ValueError(f"Unrecognized SZSE halt timestamp {value!r}.")
    day = parse_iso_date(match.group(1))
    tail = (match.group(2) or "").strip()
    if not tail:
        return day, "15:00:00" if is_end else "09:30:00"
    if "开市" in tail:
        return day, "09:30:00"
    if "闭市" in tail or "收市" in tail:
        return day, "15:00:00"
    tmatch = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", tail)
    if not tmatch:
        raise ValueError(f"Unrecognized SZSE halt time {tail!r}.")
    hh, mm, ss = int(tmatch.group(1)), int(tmatch.group(2)), int(tmatch.group(3) or "00")
    return day, f"{hh:02d}:{mm:02d}:{ss:02d}"


def build_szse_trading_status(
    symbol: str,
    sessions: list[str],
    halt_rows: list[dict],
    tdx_suspended_days: set[str],
) -> list[dict]:
    """Map SZSE CATALOGID=1798 rows + TDX suspensions into daily trading_status records."""
    session_set = set(sessions)
    by_day: dict[str, dict] = {}
    for row in halt_rows:
        tpsj = str(row.get("tpsj") or "").strip()
        tp_day, tp_time = _parse_szse_stamp(row.get("tpkssj"), is_end=False)
        fp_raw = row.get("fpkssj")
        if tpsj == "1小时":
            fp_day, fp_time = _parse_szse_stamp(fp_raw, is_end=True)
            if fp_day != tp_day or tp_time != "09:30:00" or fp_time >= "15:00:00":
                raise ValueError(f"SZSE 1798 1-hour halt has unexpected window for {symbol}: {row!r}.")
            if tp_day in session_set:
                by_day[tp_day] = {
                    "date": tp_day,
                    "status": "partial_halt",
                    "halt": {"start": f"{tp_day}T09:30:00+08:00", "end": f"{tp_day}T{fp_time}+08:00"},
                }
        elif tpsj in ("1天", "一天", "全天"):
            if isinstance(fp_raw, str) and fp_raw.strip():
                fp_day, fp_time = _parse_szse_stamp(fp_raw, is_end=True)
                if fp_day not in (tp_day, *[d for d in sessions if d > tp_day][:1]) and fp_day < tp_day:
                    raise ValueError(f"SZSE 1798 1-day halt has invalid resumption date for {symbol}: {row!r}.")
            if tp_day in session_set:
                by_day[tp_day] = {
                    "date": tp_day,
                    "status": "suspended",
                    "halt": {"start": f"{tp_day}T09:30:00+08:00", "end": f"{tp_day}T15:00:00+08:00"},
                }
        else:
            fp_day, fp_time = _parse_szse_stamp(fp_raw, is_end=True)
            if fp_day < tp_day:
                raise ValueError(f"SZSE 1798 halt end precedes start for {symbol}: {row!r}.")
            if tp_day == fp_day:
                if tp_time == "09:30:00" and fp_time >= "15:00:00":
                    entry = {
                        "date": tp_day,
                        "status": "suspended",
                        "halt": {"start": f"{tp_day}T09:30:00+08:00", "end": f"{tp_day}T15:00:00+08:00"},
                    }
                elif tp_time == "09:30:00" and tp_time < fp_time < "15:00:00":
                    entry = {
                        "date": tp_day,
                        "status": "partial_halt",
                        "halt": {"start": f"{tp_day}T09:30:00+08:00", "end": f"{tp_day}T{fp_time}+08:00"},
                    }
                else:
                    raise ValueError(f"Unsupported SZSE 1798 intraday halt window for {symbol}: {row!r}.")
                if tp_day in session_set:
                    by_day[tp_day] = entry
            else:
                for day in sessions:
                    if not tp_day <= day <= fp_day:
                        continue
                    if day == tp_day and tp_time > "09:30:00":
                        raise ValueError(f"Unsupported SZSE 1798 multi-day halt start time for {symbol}: {row!r}.")
                    if day == fp_day and fp_time == "09:30:00":
                        continue
                    if day == fp_day and fp_time < "15:00:00":
                        by_day[day] = {
                            "date": day,
                            "status": "partial_halt",
                            "halt": {"start": f"{day}T09:30:00+08:00", "end": f"{day}T{fp_time}+08:00"},
                        }
                    else:
                        by_day[day] = {
                            "date": day,
                            "status": "suspended",
                            "halt": {"start": f"{day}T09:30:00+08:00", "end": f"{day}T15:00:00+08:00"},
                        }

    for day in sorted(tdx_suspended_days & session_set):
        existing = by_day.get(day)
        if existing is None or existing["status"] != "suspended":
            raise ValueError(
                f"TDX reports whole-day suspension for SZSE {symbol} on {day} without matching SZSE 1798 suspension."
            )
    return [by_day.get(day, {"date": day, "status": "trading"}) for day in sessions]


def fetch_szse_announcements(symbol: str, start: str, end: str) -> tuple[list[tuple[dict, bytes]], list[dict]]:
    """Fetch complete paginated SZSE ETF announcements from annList."""
    page_size = 50

    def _fetch_page(page: int):
        body = {
            "type": 3,
            "pageSize": page_size,
            "pageNum": page,
            "stock": [symbol],
            "channelCode": ["etfNotice_disc"],
            "seDate": [start, end],
        }
        raw = fetch_provider_response(_SZSE_ANN_URL, {}, "https://www.szse.cn/", body=body)
        payload = json.loads(raw)
        descriptor = {"kind": "dividend_disclosure_discovery", "source": _SZSE_ANN_URL, "request": body}
        validate_discovery(descriptor, payload)
        enriched = [
            {**row, "pdf_url": ("https://disc.static.szse.cn/download" + row["attachPath"]) if row.get("attachPath") else None}
            for row in payload["data"]
        ]
        return descriptor, raw, payload["announceCount"], None, enriched, lambda _pg, n, tot, _pc: n >= tot

    return _collect_paginated(_fetch_page, "SZSE annList pagination", symbol)


def fetch_sse_announcements(symbol: str, start: str, end: str) -> tuple[list[tuple[dict, bytes]], list[dict]]:
    """Fetch complete paginated SSE ETF announcements from EastMoney (ann_type=FUND, serialized >=1.5s)."""
    page_size = 50

    def _fetch_page(page: int):
        params = {
            "sr": "-1",
            "page_size": str(page_size),
            "page_index": str(page),
            "ann_type": "FUND",
            "client_source": "web",
            "stock_list": symbol,
            "f_node": "0",
            "s_node": "0",
            "begin_time": start,
            "end_time": end,
        }
        raw = fetch_provider_response(_EM_ANN_URL, params, "https://data.eastmoney.com/")
        payload = json.loads(raw)
        if (
            not isinstance(payload, dict)
            or payload.get("success") != 1
            or payload.get("error") not in ("", None)
            or not isinstance(payload.get("data"), dict)
        ):
            raise ValueError(f"EastMoney announcement query failed for {symbol}.")
        data = payload["data"]
        hits, rows = data.get("total_hits"), data.get("list")
        if type(hits) is not int or hits < 0 or not isinstance(rows, list):
            raise ValueError(f"EastMoney announcement query for {symbol} returned malformed pagination.")
        enriched = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("art_code"), str) or not isinstance(row.get("title"), str):
                raise ValueError(f"Malformed EastMoney announcement row for {symbol}.")
            enriched.append({**row, "pdf_url": _EM_PDF_TPL.format(art_code=row["art_code"])})
        descriptor = {"kind": "sse_announcement_discovery", "source": _EM_ANN_URL, "request": params}
        return descriptor, raw, hits, None, enriched, lambda _pg, n, tot, _pc: n >= tot

    return _collect_paginated(_fetch_page, "EastMoney announcement query", symbol)


def _decode_pdf_literal(raw_bytes: bytes) -> str:
    out = bytearray()
    i = 0
    while i < len(raw_bytes):
        ch = raw_bytes[i]
        if ch == 0x5C and i + 1 < len(raw_bytes):
            nxt = raw_bytes[i + 1]
            escapes = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
            if nxt in (ord("("), ord(")"), ord("\\")):
                out.append(nxt)
                i += 2
                continue
        out.append(ch)
        i += 1
    return out.decode("utf-8", "ignore")


def _extract_pdf_text_stdlib(pdf_bytes: bytes) -> str:
    chunks: list[str] = []
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", pdf_bytes, re.DOTALL):
        body = match.group(1)
        try:
            decoded = zlib.decompress(body)
        except zlib.error:
            decoded = body
        for token in re.finditer(rb"<([0-9A-Fa-f\s]+)>|\(((?:\\.|[^\\()])*)\)", decoded):
            hex_part, lit_part = token.group(1), token.group(2)
            if hex_part is not None:
                cleaned = re.sub(rb"\s+", b"", hex_part)
                if len(cleaned) % 2:
                    continue
                raw = bytes.fromhex(cleaned.decode("ascii"))
                if raw.startswith(b"\xfe\xff"):
                    chunks.append(raw[2:].decode("utf-16-be", "ignore"))
                elif len(raw) >= 2 and len(raw) % 2 == 0 and raw[0] == 0:
                    chunks.append(raw.decode("utf-16-be", "ignore"))
                else:
                    chunks.append(raw.decode("utf-8", "ignore"))
            elif lit_part is not None:
                chunks.append(_decode_pdf_literal(lit_part))
    return "\n".join(part for part in chunks if part.strip())


def extract_pdf_text(pdf_bytes: bytes) -> str:
    """Extract text from a PDF using pdftotext when available, falling back to stdlib stream decoding."""
    if not pdf_bytes.startswith(b"%PDF"):
        raise ValueError("Downloaded announcement attachment is not a valid PDF.")
    if binary := shutil.which("pdftotext"):
        proc = subprocess.run(
            [binary, "-enc", "UTF-8", "-", "-"],
            input=pdf_bytes,
            capture_output=True,
            check=False,
            timeout=15,
        )
        if proc.returncode == 0:
            text = proc.stdout.decode("utf-8", "replace").strip()
            if text:
                return text
    text = _extract_pdf_text_stdlib(pdf_bytes).strip()
    if not text:
        raise ValueError("Unable to extract text from announcement PDF.")
    return text


def is_etf_halt_title(title: str) -> bool:
    if any(token in title for token in _HALT_TITLE_EXCLUDES):
        return False
    return any(token in title for token in ("临时停牌", "停复牌", "停牌公告", "复牌公告")) or "停牌" in title


def _normalize_zh_text(text: str) -> str:
    collapsed = re.sub(r"[ \t\r\f\v]+", " ", text)
    collapsed = re.sub(r"(\d)\s*(年|月|日)\s*", r"\1\2", collapsed)
    return collapsed.replace("：", ":")


def _format_ymd(year: str, month: str, day: str) -> str:
    return date(int(year), int(month), int(day)).isoformat()


def _format_hhmm(value: str) -> str:
    hh, mm = value.split(":")[:2]
    return f"{int(hh):02d}:{int(mm):02d}:00"


def parse_sse_halt_pdf(text: str, symbol: str, notice_date: str) -> list[dict]:
    """Extract explicit intraday/full-day halt windows from an SSE ETF halt announcement PDF."""
    if symbol not in text:
        raise ValueError(f"SSE halt PDF on {notice_date} does not reference target symbol {symbol}.")
    normalized = _normalize_zh_text(text)
    events: list[dict] = []
    # Pattern 1: YYYY年M月D日开市起至当日HH:MM停牌
    for match in re.finditer(
        r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(?:上午)?(?:开市|0?9:30)起?(?:至|到)(?:当日|当天)?\s*(\d{1,2}:\d{2})(?::\d{2})?\s*(?:止)?\s*停牌",
        normalized,
    ):
        day = _format_ymd(match.group(1), match.group(2), match.group(3))
        end_time = _format_hhmm(match.group(4))
        events.append({
            "date": day,
            "status": "partial_halt",
            "halt": {"start": f"{day}T09:30:00+08:00", "end": f"{day}T{end_time}+08:00"},
        })
    # Pattern 2: YYYY年M月D日开市起停牌...HH:MM复牌
    if not events:
        for match in re.finditer(
            r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(?:上午)?(?:开市|0?9:30)起?\s*停牌[^。\n]{0,80}?(\d{1,2}:\d{2})(?::\d{2})?\s*(?:起)?\s*复牌",
            normalized,
        ):
            day = _format_ymd(match.group(1), match.group(2), match.group(3))
            end_time = _format_hhmm(match.group(4))
            events.append({
                "date": day,
                "status": "partial_halt",
                "halt": {"start": f"{day}T09:30:00+08:00", "end": f"{day}T{end_time}+08:00"},
            })
    # Pattern 3: full-day halt
    if not events:
        for match in re.finditer(
            r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(?:开市起?至(?:当日|当天)?收市|全天)停牌",
            normalized,
        ):
            day = _format_ymd(match.group(1), match.group(2), match.group(3))
            events.append({
                "date": day,
                "status": "suspended",
                "halt": {"start": f"{day}T09:30:00+08:00", "end": f"{day}T15:00:00+08:00"},
            })
    if not events:
        raise ValueError(f"Could not reliably determine halt window from SSE halt PDF for {symbol} ({notice_date}).")
    return events


def build_sse_trading_status(
    symbol: str,
    sessions: list[str],
    halt_events: list[dict],
    tdx_suspended_days: set[str],
) -> list[dict]:
    """Reconcile TDX full-day suspensions and parsed SSE halt PDF events across sessions."""
    session_set = set(sessions)
    by_day: dict[str, dict] = {}
    for event in halt_events:
        day = event["date"]
        if day not in session_set:
            continue
        prior = by_day.get(day)
        if prior is not None and prior != event:
            raise ValueError(f"Conflicting SSE halt notices for {symbol} on {day}.")
        by_day[day] = event
    for day in sorted(tdx_suspended_days & session_set):
        existing = by_day.get(day)
        if existing is not None and existing["status"] != "suspended":
            raise ValueError(f"TDX suspension for SSE {symbol} on {day} conflicts with {existing['status']} notice.")
        by_day[day] = {
            "date": day,
            "status": "suspended",
            "halt": {"start": f"{day}T09:30:00+08:00", "end": f"{day}T15:00:00+08:00"},
        }
    return [by_day.get(day, {"date": day, "status": "trading"}) for day in sessions]


def is_etf_dividend_title(title: str) -> bool:
    if "预告" in title or "估值" in title:
        return False
    return any(token in title for token in ("分红", "收益分配", "派息"))


def _extract_labeled_date(normalized: str, label: str) -> str | None:
    idx = normalized.find(label)
    if idx < 0:
        return None
    window = normalized[idx : idx + 240]
    match = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", window)
    if match:
        return _format_ymd(match.group(1), match.group(2), match.group(3))
    iso = re.search(r"(\d{4}-\d{2}-\d{2})", window)
    return parse_iso_date(iso.group(1)) if iso else None


# A flattened issuer table is only accepted when its date fields can be
# completely consumed. A newline alone is not a field boundary.
_DIVIDEND_VENUE_TEXT = r"场\s*[内外](?:\s*(?:基金\s*)?份额)?"
_DIVIDEND_VENUE_SUFFIX = r"\s*[（(]\s*(" + _DIVIDEND_VENUE_TEXT + r")\s*[)）]"
_DIVIDEND_DATE_TOKEN = r"(?:\d{4}年\d{1,2}月\d{1,2}日|\d{4}-\d{2}-\d{2})(?!\d)"
_DIVIDEND_TABLE_HEADING = re.compile(
    r"(?:(?:(?P<bare>" + _DIVIDEND_VENUE_TEXT + r")|[（(]\s*(?P<bracket>"
    + _DIVIDEND_VENUE_TEXT + r")\s*[)）])\s*(?P<prefix_colon>:)?\s*)?"
    r"(?P<label>权益登记日|除息日|(?:现金\s*)?红利发放日|(?:登记机构|券商)?(?:清算|结算)日期|资金划拨日期)"
    r"(?:\s*[（(]\s*(?P<suffix>" + _DIVIDEND_VENUE_TEXT + r")\s*[)）])?\s*:?\s*"
)
_DIVIDEND_DATE_CELL = re.compile(
    r"(?:(\d{4})年(\d{1,2})月(\d{1,2})日|(\d{4}-\d{2}-\d{2})(?!\d))"
    r"(?:" + _DIVIDEND_VENUE_SUFFIX + r")?"
)
_DIVIDEND_TRAILING_DATE = re.compile(_DIVIDEND_DATE_TOKEN + r"\s*$")
_DIVIDEND_CELL_SEPARATOR = re.compile(r"(?:\s*[,，、/;；]\s*|\s+)")
_DIVIDEND_REQUIRED_FIELDS = {"权益登记日", "除息日", "红利发放日"}


def _dividend_venue(value: str | None) -> str | None:
    return ("外" if "外" in value else "内") if value else None


def _dividend_cell_dates(cell: str, venue: str | None) -> set[str] | None:
    """Read a complete date-cell list, rejecting any unsupported residual text."""
    dates = set()
    pos = 0
    while match := _DIVIDEND_DATE_CELL.match(cell, pos):
        year, month, day, iso, suffix = match.groups()
        suffix = _dividend_venue(suffix)
        if venue and suffix and venue != suffix:
            return None
        value = parse_iso_date(iso) if iso else _format_ymd(year, month, day)
        if (suffix or venue) != "外":
            dates.add(value)
        pos = match.end()
        if pos == len(cell):
            return dates
        separator = _DIVIDEND_CELL_SEPARATOR.match(cell, pos)
        if separator is None:
            return None
        pos = separator.end()
    return None


def _listed_dividend_table(text: str) -> tuple[float, dict[str, str]] | None:
    headings = list(_DIVIDEND_TABLE_HEADING.finditer(text))
    if not headings:
        return None
    amount_prefix = text[:headings[0].start()]
    first_heading = headings[0]
    # A parenthesized outside venue on the same line, without a colon,
    # could qualify the amount rather than the first heading.
    if (first_heading["bracket"] and _dividend_venue(first_heading["bracket"]) == "外"
            and not first_heading["prefix_colon"] and not re.search(r"\n\s*$", amount_prefix)):
        return None
    amount_cell = amount_prefix.strip()
    # The scheme amount must be one complete, explicit positive decimal
    # cell. Never borrow date digits or numbers preceding the scheme.
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", amount_cell):
        return None
    amount = float(amount_cell)
    if not 0 < amount < 1000:
        return None
    fields = []
    for heading in headings:
        start = heading.start()
        prefix = heading["bare"] or heading["bracket"]
        # A parenthesized venue joined to a preceding date may be that
        # date's suffix, not the next heading. An outside-venue overlap is
        # financially ambiguous and cannot be assigned to either field.
        if heading["bracket"] and not heading["prefix_colon"] and _DIVIDEND_TRAILING_DATE.search(text[:start]):
            if _dividend_venue(prefix) == "外":
                return None
            start = heading.start("label")
            prefix = None
        suffix = heading["suffix"]
        if prefix and suffix and _dividend_venue(prefix) != _dividend_venue(suffix):
            return None
        label = re.sub(r"^现金\s*", "", heading["label"])
        fields.append((start, heading.end(), label, _dividend_venue(prefix or suffix)))
    result = {label: set() for label in _DIVIDEND_REQUIRED_FIELDS}
    for index, (_, value_start, label, venue) in enumerate(fields):
        value_end = fields[index + 1][0] if index + 1 < len(fields) else len(text)
        cell = text[value_start:value_end].strip().removesuffix("。").strip()
        dates = _dividend_cell_dates(cell, venue)
        if dates is None:
            return None
        if label in result:
            result[label].update(dates)
    if any(len(dates) != 1 for dates in result.values()):
        return None
    return amount, {label: next(iter(dates)) for label, dates in result.items()}


def parse_etf_dividend_pdf(
    text: str,
    symbol: str,
    implementation_reference: str,
    *,
    available_at: str | None = None,
) -> dict | None:
    """Parse an official CSRC-template ETF cash dividend PDF into a dividend_announcement payload."""
    if symbol not in text or not any(is_etf_code(exchange, symbol) for exchange in ("SSE", "SZSE")):
        return None
    normalized = _normalize_zh_text(text)
    scheme_match = re.search(
        r"本次分红方案\s*[（(]\s*单位\s*[:：]?\s*元\s*/\s*(10\s*)?份"
        r"(?:\s*基金\s*份额)?(?:\s*[,，]?\s*含税)?\s*[)）]",
        normalized,
    )
    if not scheme_match:
        return None
    table = _listed_dividend_table(normalized[scheme_match.end():])
    if table is None:
        return None
    amount, dates = table
    record_date, ex_date, pay_date = (dates[label] for label in ("权益登记日", "除息日", "红利发放日"))
    unit = "per_10_shares" if scheme_match.group(1) else "per_share"
    payload = {
        "symbol": symbol,
        "event_id": f"{symbol}:{ex_date}",
        "stage": "implementation",
        "security_class": "ETF",
        "currency": "CNY",
        "amount": amount,
        "amount_unit": unit,
        "implementation_reference": implementation_reference,
        "record_date": record_date,
        "ex_date": ex_date,
        "pay_date": pay_date,
    }
    if available_at is not None:
        payload["available_at"] = available_at
    return payload


def is_etf_share_adjustment_title(title: str) -> bool:
    if any(token in title for token in ("预告", "估值", "风险提示")):
        return False
    return any(token in title for token in ("份额折算", "份额拆分", "份额合并", "折算比例", "折算结果"))


def parse_etf_share_adjustment_pdf(
    text: str,
    symbol: str,
    implementation_reference: str,
) -> dict | None:
    """Parse an official ETF share split/conversion PDF into a share_adjustment_announcement payload."""
    if symbol not in text:
        return None
    normalized = _normalize_zh_text(text)
    ex_date = None
    for label in ("基金份额折算日", "份额折算日", "折算基准日", "折算日", "拆分日", "合并日", "除权日"):
        ex_date = _extract_labeled_date(normalized, label)
        if ex_date is not None:
            break
    ratio = None
    direct_match = re.search(
        r"(?:折算|拆分|合并)比例[^0-9]{0,24}(\d+(?:\.\d+)?)",
        normalized,
    )
    if direct_match:
        ratio = float(direct_match.group(1))
    else:
        per_unit = re.search(
            r"每\s*(10|1)\s*份[^0-9]{0,24}(?:折算|拆分|合并)为\s*(\d+(?:\.\d+)?)\s*份",
            normalized,
        )
        if per_unit:
            denom = float(per_unit.group(1))
            ratio = float(per_unit.group(2)) / denom
    if ex_date is None or ratio is None or ratio <= 0:
        return None
    return {
        "symbol": symbol,
        "event_id": f"{symbol}:{ex_date}:share_adjustment",
        "type": "share_adjustment",
        "ex_date": ex_date,
        "ratio": round(ratio, 8),
        "ratio_unit": "new_shares_per_old_share",
        "implementation_reference": implementation_reference,
    }


def fetch_sina_adjust_factors(exchange: str, symbol: str) -> tuple[tuple[dict, bytes], tuple[dict, bytes]]:
    """Fetch Sina qfq.js and hfq.js factor series for one ETF."""
    prefixed = stock_code(exchange, symbol, etf=True)
    referer = "https://finance.sina.com.cn/"
    out = []
    for kind in ("qfq", "hfq"):
        url = _SINA_FACTOR_TPL.format(prefixed=prefixed, kind=kind)
        raw = fetch_provider_response(url, {}, referer)
        out.append((
            {"kind": f"sina_{kind}_factor", "source": url, "request": {"exchange": exchange, "symbol": symbol, "kind": kind}},
            raw,
        ))
    return out[0], out[1]


def parse_sina_adjust_js(raw: bytes, symbol: str, kind: str) -> list[dict]:
    """Parse Sina qfq/hfq JS response using raw_decode to skip trailing /* base64 */ comments."""
    text = raw.decode("utf-8", "replace")
    brace = text.find("{")
    if brace < 0:
        raise ValueError(f"Sina {kind}.js for {symbol} did not contain JSON.")
    try:
        payload, _ = json.JSONDecoder().raw_decode(text[brace:])
    except json.JSONDecodeError as error:
        raise ValueError(f"Sina {kind}.js JSON decode failed for {symbol}: {error}") from error
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"Sina {kind}.js returned empty data for {symbol}.")
    parsed: list[dict] = []
    for row in rows:
        if not isinstance(row, dict) or "d" not in row or "f" not in row:
            raise ValueError(f"Malformed Sina {kind}.js entry for {symbol}.")
        day = parse_iso_date(row["d"])
        factor = float(row["f"])
        if factor != 1.0:
            raise ValueError(f"Sina {kind}.js fund factor f={factor} != 1 for {symbol} on {day}.")
        if "s" not in row or "u" not in row:
            raise ValueError(f"Sina {kind}.js fund entry lacks s/u fields for {symbol} on {day}.")
        split = float(row["s"])
        dividend = float(row["u"])
        if not (math.isfinite(split) and split > 0 and math.isfinite(dividend) and dividend >= 0):
            raise ValueError(f"Invalid Sina {kind}.js s/u values for {symbol} on {day}.")
        parsed.append({"date": day, "split": split, "dividend": dividend})
    return parsed


def extract_sina_etf_events(
    qfq_raw: bytes,
    hfq_raw: bytes,
    symbol: str,
    start: str,
    end: str,
) -> list[dict]:
    """Verify qfq/hfq invariants and extract ex-date dividend/split events in [start, end]."""
    qfq = sorted(parse_sina_adjust_js(qfq_raw, symbol, "qfq"), key=lambda r: r["date"])
    hfq = sorted(parse_sina_adjust_js(hfq_raw, symbol, "hfq"), key=lambda r: r["date"])
    if [r["date"] for r in qfq] != [r["date"] for r in hfq]:
        raise ValueError(f"Sina qfq/hfq date mismatch for {symbol}.")
    if qfq[-1]["split"] != 1.0 or abs(qfq[-1]["dividend"]) > 1e-12:
        raise ValueError(f"Sina qfq latest row for {symbol} must have s=1, u=0.")
    if hfq[0]["split"] != 1.0 or abs(hfq[0]["dividend"]) > 1e-12:
        raise ValueError(f"Sina hfq earliest row for {symbol} must have s=1, u=0.")

    u_sums = [q["dividend"] + h["dividend"] for q, h in zip(qfq, hfq, strict=True)]
    s_prods = [q["split"] * h["split"] for q, h in zip(qfq, hfq, strict=True)]
    if max(u_sums) - min(u_sums) > 1e-3:
        raise ValueError(f"Sina qfq.u + hfq.u invariant violated for {symbol}.")
    if max(s_prods) - min(s_prods) > max(1e-6, max(s_prods) * 1e-5):
        raise ValueError(f"Sina qfq.s * hfq.s invariant violated for {symbol}.")

    events: list[dict] = []
    # Using hfq series sorted chronologically: raw -> (raw + u) * s.
    # Going from step i-1 (before ex_date) to step i (on ex_date):
    # (P_old + u_prev) * s_prev == (P_ex + u_curr) * s_curr
    # => P_old = (P_ex * (s_curr / s_prev)) + (u_curr * s_curr - u_prev * s_prev) / s_prev
    for idx in range(1, len(hfq)):
        prev_row, curr_row = hfq[idx - 1], hfq[idx]
        ex_date = curr_row["date"]
        if not start <= ex_date <= end:
            continue
        s_prev = Decimal(str(prev_row["split"]))
        s_curr = Decimal(str(curr_row["split"]))
        u_prev = Decimal(str(prev_row["dividend"]))
        u_curr = Decimal(str(curr_row["dividend"]))
        share_ratio = s_curr / s_prev
        cash_per_share = (u_curr * s_curr - u_prev * s_prev) / s_prev
        if abs(share_ratio - Decimal(1)) > Decimal("1e-6") or abs(cash_per_share) > Decimal("1e-6"):
            events.append({
                "ex_date": ex_date,
                "share_ratio": float(share_ratio),
                "cash_per_share": float(cash_per_share),
            })
    return events


def fetch_listing_discoveries(pool: dict, through: str) -> list[tuple[dict, bytes]]:
    """Archive SZSE 1945 and SSE ETFGM_SEARCH_L listing snapshots for pool discovery."""
    exchanges = {sec["exchange"] for sec in pool["securities"]}
    archived: list[tuple[dict, bytes]] = []
    if "SZSE" in exchanges:
        raw = fetch_provider_response(
            _SZSE_REPORT_URL,
            {"SHOWTYPE": "JSON", "CATALOGID": "1945", "TABKEY": "tab1"},
            "https://www.szse.cn/",
        )
        descriptor = {
            "kind": "listing_discovery",
            "exchange": "SZSE",
            "source": _SZSE_REPORT_URL,
            "request": {"SHOWTYPE": "JSON", "CATALOGID": "1945", "TABKEY": "tab1"},
        }
        validate_discovery(descriptor, json.loads(raw))
        archived.append((descriptor, raw))
    if "SSE" in exchanges:
        params = {
            "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
            "STAT_DATE": through,
            "isPagination": "true",
            "pageHelp.pageSize": "10000",
            "pageHelp.pageNo": "1",
            "pageHelp.beginPage": "1",
            "pageHelp.cacheSize": "1",
            "pageHelp.endPage": "1",
        }
        raw = fetch_provider_response(_SSE_ETF_LIST_URL, params, "https://www.sse.com.cn/")
        descriptor = {
            "kind": "listing_discovery",
            "exchange": "SSE",
            "source": _SSE_ETF_LIST_URL,
            "request": params,
        }
        validate_discovery(descriptor, json.loads(raw))
        archived.append((descriptor, raw))
    return archived
