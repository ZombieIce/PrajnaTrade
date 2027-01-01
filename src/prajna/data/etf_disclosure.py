"""Decode reviewed offline single-class listed-fund tables (UTF-8 or bounded text-layer PDF). No fetching, OCR or attestation."""

import os
import re
import selectors
import shutil
import subprocess
import tempfile
import time
from datetime import date, datetime
from datetime import time as wall_time
from decimal import Decimal
from zoneinfo import ZoneInfo

from prajna.data.daily_parquet import qualified
from prajna.data.stock_term_objects import term_digest

_PDF = "listed_etf_dividend_pdf_v1"
_SSE = "listed_etf_sse_cash_table_pdf_v1"
NOTICE_FORMATS = frozenset(("listed_etf_dividend_v1", _PDF, _SSE))


def _pdf_text(raw: bytes, max_pages: int) -> str:
    """Extract an entire bounded document; read one extra page to detect truncation."""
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
            proc = subprocess.Popen([binary, "-layout", "-enc", "UTF-8", "-eol", "unix", "-l", str(max_pages + 1), "-", "-"],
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
    if not 1 <= out.count(b"\f") <= max_pages or not out.endswith(b"\f"):
        raise ValueError("Expected exactly one PDF page" if max_pages == 1 else "Unsupported PDF page count")
    return out.decode("utf-8")


def _pdf_cells(raw: bytes) -> tuple[str, list[tuple[str, str]]]:
    lines = [line.strip() for line in _pdf_text(raw, 1).splitlines() if line.strip()]
    if not lines:
        raise ValueError("Missing selectable PDF text layer")
    rows = []
    for line in lines[1:]:
        parts = re.split(r" {2,}", line)
        if len(parts) != 2:
            raise ValueError("Missing or ambiguous PDF table columns")
        rows.append((parts[0], parts[1]))
    return lines[0], rows


def _sse_cash_table(raw: bytes, symbol: str, public: str):
    """A cash-only, single-class SSE implementation: validate venue, holder settlement and date precision."""
    if not qualified(symbol).endswith(".XSHG"):
        raise ValueError("An SSE implementation requires an XSHG share class")
    # The extractor confirms the trailing form feed. Never drop an image-only attachment or blank continuation.
    pages = _pdf_text(raw, 6).split("\f")[:-1]
    if not all(any(ch.isalnum() for ch in page) for page in pages):
        raise ValueError("Expected selectable text on every disclosure page")
    lines = ["".join(line.split()) for page in pages for line in page.splitlines() if line.strip()]
    text = "\n".join(lines)
    cn = r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日"

    def one(pattern, body):
        hits = list(re.finditer(pattern, body, re.MULTILINE))
        if len(hits) != 1:
            raise ValueError("Missing or ambiguous listed-fund disclosure field")
        return hits[0]

    def day(match, i=1):
        return date(*(int(match[k]) for k in range(i, i + 3))).isoformat()

    if re.search(r"更正|撤销|撤回|取消分红|暂缓分红|推迟分红|延期分红|终止分红|外币|港元|美元|下属分级基金", text):
        raise ValueError("Unsupported or revised cash implementation")
    markers = ("公告基本信息", "与分红相关的其他信息", "其他需要提示的事项")
    head = re.compile(r"^(?:1\.?公告基本信息|2\.?与分红相关的其他信息|3\.?其他需要提示的事项)$", re.M)
    sections = [re.sub(r"^\d\.?", "", m) for m in head.findall(text)]
    if sections == list(markers):
        header, basic, table, notes = head.split(text)
    elif sections == list(markers[:2]) and text.count("一、收益发放办法") == 1:
        header, basic, remaining = head.split(text)
        table, notes = remaining.split("一、收益发放办法")
    else:
        raise ValueError("Missing or ambiguous disclosure sections")
    published = day(one(r"^公告送出日期[：:]" + cn + "$", header))
    clock = datetime.fromisoformat(public)
    end_of_day = datetime.combine(date.fromisoformat(published), wall_time.max, ZoneInfo("Asia/Shanghai"))
    if clock.tzinfo is None or clock != end_of_day:
        raise ValueError("Use a conservative end-of-day availability bound for a date-only disclosure")
    # Do not accept one convenient matching row alongside another conflicting or malformed one.
    for body, keys in ((basic, ("基金主代码", "基金名称", "本次分红方案", "有关年度分红次数的说明")),
                       (table, ("权益登记日", "除息日", "现金红利发放日"))):
        if any(sum(line.startswith(k) for line in body.splitlines()) != 1 for k in keys):
            raise ValueError("Missing or ambiguous listed-fund table row")
    name = one(r"^基金名称([^\n]+(?:\n(?!基金简称|基金主代码)[^\n]+)?)(?=\n基金简称|\n基金主代码)", basic)[1].replace("\n", "")
    if (not re.fullmatch(r"[\w]{1,60}交易型开放式指数证券投资基金", name)
            or not re.search(re.escape(name) + "(收益分配|分红)公告", header.replace("\n", ""))
            or one(r"^基金主代码([0-9]{6})$", basic)[1] != symbol):
        raise ValueError("Wrong share class or unsupported distribution")
    amount = one(r"^本次分红方案[（(]单位[：:]元/10份基金份额[）)]([0-9]+(?:\.[0-9]+)?)$", basic)[1]
    y, n = one(r"^有关年度分红次数的说明(?:本次分红为)?(\d{4})年(?:度)?(?:的)?第([1-9]|[一二三四五六七八九十]+)次分红。?$",
               basic).groups()
    ordinals = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
    if int(y) not in (int(published[:4]), int(published[:4])-1) or not (n.isdecimal() or n in ordinals):
        raise ValueError("Invalid distribution ordinal")
    ref = f"distribution-{y}-{int(n) if n.isdecimal() else ordinals.index(n)+1}"
    joint = cn + r"（场内）" + cn + r"（场外）$"
    basic_text, body, compact = (part.replace("\n", "") for part in (basic, table, notes))
    if "场外" in table:
        record, pay = (one("^"+key+joint, table) for key in ("权益登记日", "现金红利发放日"))
        confirmation = one("本基金场内基金份额的权益登记日为"+cn+"，场外基金份额的权益登记日为"+cn, compact)
        if (day(record) != day(confirmation) or day(record, 4) != day(confirmation, 4)
                or "本基金场内及场外份额的收益分配方式均为现金分红" not in basic_text
                or "权益登记日下午上海证券交易所交易结束后，登记在册" not in body):
            raise ValueError("Inconsistent joint-market entitlement")
    else:
        record, pay = (one("^"+key+cn+"$", table) for key in ("权益登记日", "现金红利发放日"))
        if ("本基金收益分配采取现金方式" not in basic_text
                or not re.search(r"分红对象权益登记日(?:当日)?下午上海证券交易所交易结束后，?"
                                 r"在中国证券登记结算有限责任公司上海分公司登记在册的本基金全体基金份额持有人", body)):
            raise ValueError("Missing listed cash entitlement")
    ex = day(one("^除息日"+cn+r"(?:（场内）|-)?$", table))
    payment = one("投资者可在(?:"+cn+"|红利发放日)领取现金红利", body+compact)
    if payment[1] and day(payment) != day(pay):
        raise ValueError(f"Inconsistent listed-session holder payment: table={day(pay)}, instructions={day(payment)}")
    return (name + "收益分配公告",
            [("基金主代码", symbol), ("公告编号", ref), ("本次分红方案（单位：人民币元/10份）", amount),
             ("权益登记日（场内）", day(record)), ("除息日（场内）", ex), ("红利发放日（场内）", day(pay))])


def reviewed_notice(raw: bytes, item: dict, symbol: str) -> dict:
    """The intake has pinned and hashed raw. The owner supplies independent publication and receipt evidence."""
    if (item.keys() != {"path", "sha256", "format", "source", "available_at", "collected_at", "availability_evidence"}
            or item["format"] not in NOTICE_FORMATS or len(raw) > (4 << 20 if item["format"] == _SSE else 65536)):
        raise ValueError("Unsupported issuer table or incomplete receipt")
    # Closed, single-class layout. Unknown prose, duplicate rows, alternative classes, and approximate dates
    # are not another spelling of an approved fact. Do not scan a whole PDF for three convenient dates.
    if item["format"] == _SSE:
        title, pairs = _sse_cash_table(raw, symbol, item["available_at"])
    elif item["format"] == _PDF:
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
