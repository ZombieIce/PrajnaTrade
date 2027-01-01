"""Decode one reviewed, offline UTF-8 listed-fund distribution table. No fetching, OCR or attestation."""

import re
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from prajna.data.stock_term_objects import term_digest


def reviewed_notice(raw: bytes, item: dict, symbol: str) -> dict:
    """The intake has pinned and hashed raw. The owner supplies independent publication and receipt evidence."""
    if (item.keys() != {"path", "sha256", "format", "source", "available_at", "collected_at", "availability_evidence"}
            or item["format"] != "listed_etf_dividend_v1" or len(raw) > 65536):
        raise ValueError("Unsupported issuer table or incomplete receipt")
    # Closed, single-class layout. Unknown prose, duplicate rows, alternative classes, and approximate dates
    # are not another spelling of an approved fact. Do not scan a whole PDF for three convenient dates.
    title, *lines = raw.decode("utf-8-sig").strip().splitlines()
    heading = re.fullmatch(r"[^\s：:（）()]{1,60}交易型开放式指数证券投资基金收益分配(更正)?公告", title)
    if not heading or not re.fullmatch(r"(?:51|56)[0-9]{4}|(?:588|158|159)[0-9]{3}", symbol):
        raise ValueError("Expected a single listed ETF distribution announcement")
    table = {}
    for line in lines:
        key, sep, val = line.strip().rpartition("：")
        if not sep or key in table or not val.strip():
            raise ValueError("Ambiguous issuer table cell")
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
    fields = {}
    for key, label in (("record_date", "权益登记日"), ("ex_date", "除息日"), ("pay_date", "红利发放日")):
        fields[key] = date.fromisoformat(cell(label + "（场内）", r"[0-9]{4}-[0-9]{2}-[0-9]{2}")).isoformat()
    for ignored in ("权益登记日（场外）", "除息日（场外）", "红利发放日（场外）", "资金划拨日", "登记机构清算日"):
        if ignored in table:
            # Only an unambiguous non-holder date; do not discard qualifications or corrections.
            date.fromisoformat(cell(ignored, r"[0-9]{4}-[0-9]{2}-[0-9]{2}"))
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
