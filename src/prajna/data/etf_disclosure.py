"""Decode reviewed offline single-class listed-fund tables (UTF-8 or single-page text-layer PDF). No fetching, OCR or attestation."""

import os
import re
import selectors
import shutil
import subprocess
import tempfile
import time
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from prajna.data.stock_term_objects import term_digest

_PDF = "listed_etf_dividend_pdf_v1"
NOTICE_FORMATS = frozenset(("listed_etf_dividend_v1", _PDF))


def _pdf_cells(raw: bytes) -> tuple[str, list[tuple[str, str]]]:
    """Read at most two pages to reject multi-page forms; never discard another page as 'irrelevant'."""
    if not raw.startswith(b"%PDF-"):
        raise ValueError("Expected original PDF bytes")
    binary = shutil.which("pdftotext", path="/usr/bin:/opt/homebrew/bin:/usr/local/bin")
    if not binary:
        raise ValueError("PDF text layer requires offline Poppler pdftotext")
    out = bytearray()
    deadline = time.monotonic() + 5
    # Anonymous input, no caller-controlled path/arguments/environment; cap output while consuming it.
    with tempfile.TemporaryFile() as src:
        src.write(raw)
        src.seek(0)
        try:
            proc = subprocess.Popen([binary, "-layout", "-enc", "UTF-8", "-eol", "unix", "-l", "2", "-", "-"],
                                    stdin=src, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    cwd="/", env={"LC_ALL": "C", "HOME": "/nonexistent"})
        except OSError as exc:
            raise ValueError("Unavailable offline PDF text extractor") from exc
        with proc, selectors.DefaultSelector() as sel:
            try:
                sel.register(proc.stdout, selectors.EVENT_READ)
                while len(out) <= 65536:
                    if not sel.select(max(deadline-time.monotonic(), 0)):
                        raise ValueError("PDF text extraction timeout")
                    chunk = os.read(proc.stdout.fileno(), 8192)
                    if not chunk:
                        break
                    out += chunk
                if len(out) > 65536 or proc.wait(timeout=max(deadline-time.monotonic(), 0)) != 0:
                    raise ValueError("Unsupported PDF text layer or size")
            except subprocess.TimeoutExpired as exc:
                raise ValueError("PDF text extraction timeout") from exc
            finally:
                if proc.poll() is None:
                    proc.kill()
    if out.count(b"\f") != 1 or not out.endswith(b"\f"):
        raise ValueError("Expected exactly one PDF page")
    lines = [line.strip() for line in out[:-1].decode("utf-8").split("\n") if line.strip()]
    if not lines:
        raise ValueError("Missing selectable PDF text layer")
    rows = []
    for line in lines[1:]:
        parts = re.split(r" {2,}", line)
        if len(parts) != 2:
            raise ValueError("Missing or ambiguous PDF table columns")
        rows.append((parts[0], parts[1]))
    return lines[0], rows


def reviewed_notice(raw: bytes, item: dict, symbol: str) -> dict:
    """The intake has pinned and hashed raw. The owner supplies independent publication and receipt evidence."""
    if (item.keys() != {"path", "sha256", "format", "source", "available_at", "collected_at", "availability_evidence"}
            or item["format"] not in NOTICE_FORMATS or len(raw) > 65536):
        raise ValueError("Unsupported issuer table or incomplete receipt")
    # Closed, single-class layout. Unknown prose, duplicate rows, alternative classes, and approximate dates
    # are not another spelling of an approved fact. Do not scan a whole PDF for three convenient dates.
    if item["format"] == _PDF:
        title, pairs = _pdf_cells(raw)
    else:
        title, *lines = raw.decode("utf-8-sig").strip().splitlines()
        pairs = []
        for line in lines:
            key, sep, val = line.strip().rpartition("：")
            if not sep:
                raise ValueError("Ambiguous issuer table cell")
            pairs.append((key, val))
    heading = re.fullmatch(r"[^\s：:（）()]{1,60}交易型开放式指数证券投资基金收益分配(更正)?公告", title)
    if not heading or not re.fullmatch(r"(?:51|56)[0-9]{4}|(?:588|158|159)[0-9]{3}", symbol):
        raise ValueError("Expected a single listed ETF distribution announcement")
    table = {}
    for key, val in pairs:
        if key in table or not val.strip():
            raise ValueError(f"Ambiguous issuer table cell: {key}")
        table[key] = val.strip()

    def cell(name, pattern):
        value = table.pop(name, "")
        if not re.fullmatch(pattern, value):
            raise ValueError(f"Missing or ambiguous issuer field: {name}")
        return value

    if cell("基金主代码", r"[0-9]{6}") != symbol:
        raise ValueError("Unexpected listed ETF share class")
    ref = cell("公告编号", r"[A-Za-z0-9_-]{1,100}")
    correction = bool(heading[1])
    original = cell("原实施公告编号", r"[A-Za-z0-9_-]{1,100}") if correction else ref
    if correction and original == ref:
        raise ValueError("Correction must cite a distinct implementation")
    units = {"本次分红方案（单位：人民币元/份）": "per_share",
             "本次分红方案（单位：人民币元/10份）": "per_10_shares"}
    supplied = units.keys() & table.keys()
    if len(supplied) != 1:
        raise ValueError("Expected exactly one explicit CNY distribution unit")
    unit = supplied.pop()
    amount_text = cell(unit, r"(?:0|[1-9][0-9]{0,6})(?:\.[0-9]{1,10})?")
    if Decimal(amount_text) <= 0:
        raise ValueError("A distribution is not a zero-coverage attestation")
    def trading_date(label):
        value = cell(label, r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise ValueError(f"Invalid calendar date in issuer field: {label}") from exc

    fields = {}
    for key, label in (("record_date", "权益登记日"), ("ex_date", "除息日"), ("pay_date", "红利发放日")):
        fields[key] = trading_date(label + "（场内）")
    for ignored in ("权益登记日（场外）", "除息日（场外）", "红利发放日（场外）", "资金划拨日", "登记机构清算日"):
        if ignored in table:
            # Only an unambiguous non-holder date; do not discard qualifications or corrections.
            trading_date(ignored)
    if table:
        raise ValueError("Unsupported or ambiguous extra issuer fields")
    public, receipt = (datetime.fromisoformat(item[k]) for k in ("available_at", "collected_at"))
    if public.utcoffset() is None or receipt.utcoffset() is None or receipt < public:
        raise ValueError("Missing or inconsistent disclosure clocks")
    return dict(symbol=symbol, source_role="issuer_announcement", source=item["source"],
                security_class="listed_etf", currency="CNY", event_id=f"{symbol}:{original}",
                implementation_reference=original, stage="correction" if correction else "implementation",
                notice_reference=ref, source_sha256=term_digest(item["sha256"]),
                date=str(public.astimezone(ZoneInfo("Asia/Shanghai")).date()), available_at=item["available_at"],
                collected_at=item["collected_at"], availability_evidence=term_digest(item["availability_evidence"]),
                amount_unit=units[unit], amount=float(amount_text), **fields)
