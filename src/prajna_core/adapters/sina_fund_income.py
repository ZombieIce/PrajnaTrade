"""Reconcile the listed fund's distribution table and backward factor. Both sources are Sina."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser

from prajna_core.adapters import a_stock_data, legacy_v1


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.text = []
        self.titles = []
        self.in_title = False
        self.row = self.cell = None
        self.table = None

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
            self.titles.append([])
        elif tag == "table":
            self.table = []
            self.tables.append(self.table)
        elif self.table is not None and tag == "tr":
            self.row = []
            self.table.append(self.row)
        elif self.row is not None and tag in {"td", "th"}:
            self.cell = []
            self.row.append(self.cell)

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag in {"th", "td"}:
            self.cell = None
        elif tag == "tr":
            self.row = self.cell = None
        elif tag == "table":
            self.table = self.row = self.cell = None

    def handle_data(self, data):
        self.text.append(data.strip())
        if self.in_title:
            self.titles[-1].append(data.strip())
        if self.cell is not None:
            self.cell.append(data.strip())


def _cash(text):
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError):
        raise ValueError("invalid_distribution_amount") from None
    if not value.is_finite() or value < 0 or value > 100000:
        raise ValueError("invalid_distribution_amount")
    return value


def _day(text):
    if not re.fullmatch(r"[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}", text):
        raise ValueError("invalid_distribution_date")
    return date(*map(int, re.split(r"[-/]", text))).isoformat()


def _history_markup(raw, symbol):
    if not isinstance(raw, bytes) or len(raw) > 2_000_000 or not re.fullmatch(r"[0-9]{6}", symbol):
        raise ValueError("invalid_history_source")
    try:
        page = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        page = raw.decode("gb18030")
    parsed = _Tables()
    parsed.feed(page)
    return parsed


def parse_history(raw, symbol):
    return _history_rows(raw, symbol, allow_report_zero=False)


def _history_rows(raw, symbol, *, allow_report_zero):
    parsed = _history_markup(raw, symbol)
    heading = "".join(parsed.text)
    identities = re.findall(r"([^()（）<>\s]{0,50})[（(](\d{6})[)）]历史分红", heading)
    if not identities and allow_report_zero:
        # Sina serves an identifying fund-page title but no history header on its no-data page.
        # This is *missing* vendor evidence, never a certificate on its own.
        titles = ["".join(t) for t in parsed.titles]
        fund_title = re.fullmatch(r"([^()（）]+)[（(]([0-9]{6})[)）]_基金行情_新浪财经_新浪网",
                                  titles[0]) if len(titles) == 1 else None
        if (fund_title and fund_title[2] == symbol and "ETF" in fund_title[1].upper()
                and "联接" not in fund_title[1] and "无相关数据" in parsed.text
                and not any(term in heading for term in ("权益登记日", "红利发放日", "每份分红", "每10份分红"))):
            return []
    if len(identities) != 1 or identities[0][1] != symbol or "ETF" not in identities[0][0].upper() or "联接" in identities[0][0]:
        raise ValueError("listed_fund_identity_missing")
    matching = []
    for table in parsed.tables:
        rows = [["".join(cell) for cell in tr] for tr in table]
        for i, row in enumerate(rows):
            if len(row) == 3 and row[:2] == ["权益登记日", "红利发放日"] and row[2] in {"每份分红(元)", "每10份分红(元)"}:
                matching.append((10 if "10" in row[2] else 1, rows[i + 1:]))
    if len(matching) != 1:
        raise ValueError("distribution_table_missing")
    unit, rows = matching[0]
    events, totals = [], []
    for cells in rows:
        if not any(cells):
            continue
        if (match := re.fullmatch(r"合计[:：]([0-9.]+)", "".join(cells))):
            totals.append(_cash(match[1]) / unit)
            continue
        if len(cells) != 3 or totals:
            raise ValueError("incomplete_distribution_table")
        # Sina can display a split as a blank cash cell with a Unix-epoch payment.
        # Discard only this precise placeholder; it is never positive evidence of zero.
        if cells[1] in {"1970/1/1", "1970/01/01", "1970-01-01"} and cells[2] in {"", "-", "--"}:
            _day(cells[0])
            continue
        record, pay, amount = _day(cells[0]), _day(cells[1]), _cash(cells[2]) / unit
        if pay <= record or not amount:
            raise ValueError("invalid_distribution_terms")
        events.append((record, pay, amount))
    if len(set(r for r, _, _ in events)) != len(events) or totals != [sum(a for _, _, a in events)]:
        raise ValueError("unreconciled_distribution_history")
    return sorted(events)


def source_urls(symbol, exchange):
    prefix = legacy_v1.stock_code(exchange, symbol, etf=True)
    return {"history": "https://stock.finance.sina.com.cn/fundInfo/view/FundInfo_JJFH.php?symbol=" + symbol,
            "hfq": f"https://finance.sina.com.cn/realstock/company/{prefix}/hfq.js"}


def acquire_income(symbol, exchange, transport):
    """Call only from the operator's explicit source intake; no retries or price calls."""
    return {key: transport(url, {}, "https://finance.sina.com.cn/", timeout=20)
            for key, url in source_urls(symbol, exchange).items()}


def reconcile_history(capture, symbol, exchange, first, last, *, upcoming=(), allow_report_zero=False):
    """Ex-day/amount must agree uniquely. Never infer publication, record or pay dates from factors."""
    rows = _history_rows(capture["history"], symbol, allow_report_zero=allow_report_zero)
    hfq = a_stock_data.parse_sina_factors(capture["hfq"], exchange, symbol, "hfq")
    if hfq[0]["date"] > first:
        raise ValueError("factor_baseline_after_window")
    cash = {}
    for before, after in zip(hfq, hfq[1:], strict=False):
        old, new = (Decimal(str(x["split"])) for x in (before, after))
        u0, u1 = (Decimal(str(x["dividend"])) for x in (before, after))
        amount = (u1 * new - u0 * old) / old
        if abs(amount) > Decimal("0.000001"):
            cash[after["date"]] = amount
    used, out = set(), []
    for record, pay, amount in rows:
        if pay < first or record > last:
            continue
        # A still-announced distribution that registers inside this window but does not go ex
        # until after it has no current income. Only dated implementation terms can prove that.
        if any(r["record_date"] == record and r["pay_date"] == pay and r["ex_date"] > last
               and Decimal(r["amount_per_unit"]) == amount for r in upcoming):
            continue
        matches = [day for day, value in cash.items() if record < day <= pay and abs(value - amount) <= Decimal("0.000001")]
        if len(matches) != 1 or matches[0] in used:
            raise ValueError("same_origin_distribution_conflict")
        ex = matches[0]
        used.add(ex)
        if ex <= last:
            out.append({"record_date": record, "ex_date": ex, "pay_date": pay, "amount": format(amount, "f")})
    if any(first <= day <= last and day not in used for day in cash):
        raise ValueError("factor_cash_missing_from_history")
    return out
