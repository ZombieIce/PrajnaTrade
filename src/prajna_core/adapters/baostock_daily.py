"""Convert only the pinned BaoStock result-set schema, never provider code or URLs."""

import json
import re
from decimal import Decimal, localcontext
from hashlib import sha256

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.acquisition import AcquisitionIssue, AcquisitionRejected
from prajna_core.contracts.schema import digest, session
from prajna_core.data.calendar_preview import check_calendar, unique_sample_keys
from prajna_core.data.daily_package import (
    DailyValidationError,
    daily_decimal,
    isolate_etf_amount_conflicts,
    require_columns,
    transient_daily_rows,
)
from prajna_core.data.etf_field_evidence import (
    PERSONAL_ARCHIVE,
    personal_field_scope,
    synthetic_field_cells,
    synthetic_field_scope,
)
from prajna_core.data.etf_personal_fixture import is_fixture_plan
from prajna_core.data.pack_snapshot import snapshot_summary

COLUMNS = {
    "stock": (
        "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,"
        "pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST"
    ),
    "calendar": "calendar_date,is_trading_day",
    "directory": "code,code_name,ipoDate,outDate,type,status",
    "etf": "date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus",
}


def _rows(table, role):
    require_columns(table, {"fields", "rows", "error_code"}, role)
    if table["error_code"] != "0" or table["fields"] != COLUMNS[role].split(","):
        raise ValueError("Provider result code or fields changed")
    if not isinstance(table["rows"], list):
        raise ValueError("Expected result rows")
    for row in table["rows"]:
        if not isinstance(row, list) or not all(isinstance(item, str) for item in row):
            raise ValueError("Expected SDK strings")
        yield dict(zip(table["fields"], row, strict=True))


def _board_rows(table, role, issue):
    try:
        yield from _rows(table, role)
    except ValueError:
        raise AcquisitionRejected(issue) from None


def _flag(value):
    if value not in ("0", "1"):
        raise ValueError("Unexpected provider status")
    return value == "1"


def _calendar(table, interval):
    calendar = {}
    for row in _rows(table, "calendar"):
        day = session(row["calendar_date"], "provider calendar")
        if day in calendar:
            raise ValueError("Duplicate session")
        calendar[day] = ["SSE", "SZSE"] if _flag(row["is_trading_day"]) else []
    if check_calendar(calendar).to_json() != interval:
        raise ValueError("Provider calendar does not match request")
    return calendar


def confirmed_closure(capture, interval):
    """One bounded SDK result covering each requested day, no directory or bars."""
    data = json.loads(capture, object_pairs_hook=unique_sample_keys)
    require_columns(data, {"calendar"}, "closed session calendar")
    if any(_calendar(data["calendar"], interval).values()):
        raise ValueError("Calendar-only evidence contains a trading day")
    return data["calendar"]


def _security(row, *, etf=True):
    code = row["code"]
    if row["type"] != ("5" if etf else "1") or _flag(row["status"]) == bool(row["outDate"]):
        raise ValueError("Unexpected provider asset or listing status")
    return {
        "exchange": "SSE" if code.startswith("sh.") else "SZSE",
        "security_type": "etf" if etf else "stock",
        "board": "etf" if etf else "main",
        "listing": row["ipoDate"],
        "delisting": row["outDate"] or None,
        "delisting_announced_at": None,
    }


def _bar(candidate, row, *, empty_halts=None):
    if row["adjustflag"] != "3":
        raise DailyValidationError(AcquisitionIssue.DAILY_BASIS_INVALID, "Expected unadjusted daily shares or fund units")
    # Only the all-A feed can supply a status-only halt with unknown volume.
    empty_halt = empty_halts is not None and row["tradestatus"] == "0" and row["volume"] == ""
    if not empty_halt and not re.fullmatch(r"(?:0|[1-9][0-9]{0,18})", row["volume"]):
        raise DailyValidationError(AcquisitionIssue.DAILY_VOLUME_INVALID, "Expected unadjusted daily shares or fund units")
    identity = {
        "symbol": row["code"][3:],
        "date": row["date"],
        "available_at": candidate["collected_at"],
    }
    try:
        suspended = not _flag(row["tradestatus"])
        st = _flag(row["isST"]) if "isST" in row else None
    except ValueError:
        raise DailyValidationError(AcquisitionIssue.DAILY_FLAGS_INVALID, "Unexpected provider status") from None
    candidate["status"].append({**identity, "st": st, "suspended": suspended})
    turnover = None
    if row.get("turn"):
        with localcontext() as context:
            context.prec = 32
            turnover = format(daily_decimal(row["turn"], "turn") / 100, "f")
    if suspended:
        prices = [row[k] for k in ("open", "high", "low", "close")]
        amount_missing = empty_halt and row["amount"] == ""
        if (
            (not empty_halt and int(row["volume"]))
            or (not amount_missing and daily_decimal(row["amount"], "amount"))
            or row.get("turn")
            or (any(prices) and len({daily_decimal(price, "close") for price in prices}) != 1)
        ):
            raise DailyValidationError(AcquisitionIssue.SUSPENSION_CONFLICT, "Contradictory suspension")
        if empty_halt:
            if row["preclose"]:
                daily_decimal(row["preclose"], "previous_close")
            # Side evidence for continuity only. Never invent a bar or zero quantity.
            empty_halts[identity["date"], identity["symbol"]] = row["close"] or None
            return
        if not any(prices):
            return
    candidate["daily"].append(
        {
            **identity,
            **{key: row[key] for key in ("open", "high", "low", "close", "amount")},
            "volume": int(row["volume"]),
            "previous_close": row["preclose"] or None,
            "turnover": turnover,
        }
    )


def _halt_references(calendar_days, last, candidate, rows, empty_halts):
    # Confirm continuity without filling a missing row or enlarging the
    # query. A flat halt is a source placeholder, never a reported trade.
    opened = {
        exchange: {
            day: index
            for index, day in enumerate(
                day for day, markets in sorted(calendar_days.items()) if exchange in markets
            )
        }
        for exchange in ("SSE", "SZSE")
    }
    quoted = {(row["date"], row["symbol"]): row for row in rows["daily"]}
    placeholders = set()
    unknown = 0
    for state in rows["status"]:
        day, symbol = state["date"], state["symbol"]
        calendar = opened[candidate["securities"][symbol]["exchange"]]
        index = calendar[day]
        prev, price = last.get(symbol, (None, None))
        if prev != index - 1:
            price = None
        bar = quoted.get((day, symbol))
        if state["suspended"]:
            placeholder = bar["close"] if bar is not None else empty_halts.get((day, symbol))
            if placeholder is not None:
                placeholders.add((day, symbol))
                if price is None:
                    unknown += 1
                elif Decimal(placeholder) != price:
                    raise DailyValidationError(
                        AcquisitionIssue.SUSPENSION_CONFLICT, "Halt placeholder disagrees with preceding actual trade"
                    )
        elif bar is None:
            price = None
        elif bar["volume"] > 0:
            price = Decimal(bar["close"])
        # A genuinely reported, zero-volume open session establishes
        # continuity without becoming a new actual-trade reference.
        last[symbol] = index, price
    return placeholders, unknown


def _without_halt_prices(candidate, rows, empty_halts):
    placeholders, unknown = _halt_references(candidate["calendar"], {}, candidate, rows, empty_halts)
    candidate["daily"] = [
        row for row in candidate["daily"] if (row["date"], row["symbol"]) not in placeholders
    ]
    rows["daily"] = [
        row for row in rows["daily"] if (row["date"], row["symbol"]) not in placeholders
    ]
    return len(placeholders), unknown


def _check_successful_requests(plan, tables, calendar, requests, reused):
    open_sessions = sum(bool(exchanges) for exchanges in calendar.values())
    if not open_sessions:
        raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
    if plan["asset"] == "etf":
        directory_calls = len(plan["codes"])
        directory_calls -= ("directory" in reused)
        expected = 1 + directory_calls + len(plan["codes"]) - ("calendar" in reused)
    else:
        # The pinned SDK continues every full 2,000-row directory page,
        # even when the following terminal page is empty (at most 16 pages).
        directory_calls = len(tables["directory"]["rows"]) // 2000 + 1
        if directory_calls > 16:
            raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
        expected = 1 + directory_calls + open_sessions
    if requests != expected:
        raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
    return directory_calls


class BoardRange:
    """Compare original captures while available. Never alter single-shard coverage or identities."""

    def __init__(self, interval, *, enclosing=None):
        self.interval = interval
        self._enclosing = enclosing
        self._calendar = {}
        self._last = {}
        self._directory = None
        self._unknown = 0
        self._conflict = None

    def break_continuity(self):
        """An uncovered calendar interval proves neither a holiday nor a preceding trade."""
        self._calendar.clear()
        self._last.clear()

    def observe(self, directory, candidate, rows, empty_halts):
        if self._enclosing is not None:
            self._enclosing.observe(directory, candidate, rows, empty_halts)
        if self._conflict:
            return
        # A record can be invisible to this slice yet active elsewhere in
        # the request. Re-project the full raw response, not local members.
        try:
            identity = digest(_board_directory(directory, self.interval))
        except AcquisitionRejected:
            self._conflict = "directory_conflict"
            return
        if self._directory is not None and identity != self._directory:
            self._conflict = "directory_conflict"
            return
        self._directory = identity
        self._calendar.update(candidate["calendar"])
        try:
            _, unknown = _halt_references(self._calendar, self._last, candidate, rows, empty_halts)
        except DailyValidationError as error:
            self._conflict = error.issue.value
            return
        self._unknown += unknown

    def evidence(self):
        if self._conflict:
            return {"reason": self._conflict}
        if not self._directory:
            raise AcquisitionRejected(AcquisitionIssue.ARCHIVE_REJECTED)
        return {
            "range_directory_sha256": self._directory,
            "range_unverified_halt_reference_rows": self._unknown,
        }


def normalize_sdk(plan, capture, collected_at, *, successful_requests: int | None = None, board_range=None,
                  personal=False, precision=False):
    tables = json.loads(capture.decode("utf-8"), object_pairs_hook=unique_sample_keys)
    has_evidence = isinstance(tables, dict) and "field_evidence" in tables
    bundled = has_evidence and is_fixture_plan(plan) and sha256(capture).hexdigest() == plan["fixture_sha256"]
    if has_evidence and not (bundled or synthetic_field_scope(plan)):
        raise ValueError("Field claims are supported only by a native fixed-basket synthetic capture")
    evidence = tables.pop("field_evidence") if has_evidence else None
    reused = {}
    if isinstance(tables, dict) and "reused_components" in tables:
        if not personal:
            raise ValueError("Unexpected ETF batch response proof")
        reused = tables.pop("reused_components")
    require_columns(tables, {"calendar", "directory", "bars"}, "capture")
    calendar = _calendar(tables["calendar"], plan["interval"])
    candidate = {
        "schema": "cn-daily-v1",
        "frequency": "1d",
        "price_basis": "unadjusted",
        "timezone": "Asia/Shanghai",
        "calendar": calendar,
        "securities": {},
        "units": plan["units"],
        "collected_at": collected_at,
        "daily": [],
        "status": [],
    }
    empty_halts, isolated, warnings = {}, [], []
    try:
        if plan["asset"] == "etf":
            upstream = _funds(plan, tables, candidate)
            if personal:
                isolated, warnings = isolate_etf_amount_conflicts(
                    candidate, precision=personal_field_scope(plan, PERSONAL_ARCHIVE) and precision,
                )
        else:
            upstream = _board(plan, tables, candidate, empty_halts)
        directory_calls = (
            _check_successful_requests(plan, tables, calendar, successful_requests, reused)
            if successful_requests is not None else None
        )
        rows = transient_daily_rows(candidate, precision_warnings=warnings)
        if board_range is not None:
            board_range.observe(tables["directory"], candidate, rows, empty_halts)
        halt_prices, unverified_halts = _without_halt_prices(candidate, rows, empty_halts)
    except DailyValidationError as error:
        if plan["asset"] == "stock":
            raise AcquisitionRejected(error.issue) from None
        raise
    coverage = {
        "halt_price_placeholders": halt_prices,
        "unverified_halt_reference_rows": unverified_halts,
        **snapshot_summary(candidate, rows, allow_empty=True),
        "counts": {k: len(v) for k, v in rows.items()},
        "zero_volume_rows": sum(row["volume"] == 0 for row in rows["daily"]),
        "suspended_rows": sum(row["suspended"] for row in rows["status"]),
        "upstream_daily_rows": upstream,
        "historical_membership_verified": False,
    }
    if isolated:
        coverage["quarantined"] = isolated
    if warnings:
        coverage["precision_warnings"] = warnings
    if empty_halts:  # Preserve the exact coverage binding of existing archives.
        coverage["missing_volume_halt_rows"] = len(empty_halts)
    cells = synthetic_field_cells(evidence, rows, candidate, bundled=bundled) if has_evidence else None
    return candidate, coverage, directory_calls, cells


def _funds(plan, tables, candidate):
    require_columns(tables["directory"], set(plan["codes"]), "ETF identity")
    require_columns(tables["bars"], set(plan["codes"]), "ETF response")
    for code in plan["codes"]:
        (security,) = _rows(tables["directory"][code], "directory")
        if security["code"] != code:
            raise ValueError("ETF identity mismatch")
        candidate["securities"][code[3:]] = _security(security)
        for row in _rows(tables["bars"][code], "etf"):
            if row["code"] != code:
                raise ValueError("ETF response mismatch")
            _bar(candidate, row)
    return sum(len(table["rows"]) for table in tables["bars"].values())


def _board_check(issue, check, *args, **kwargs):
    try:
        return check(*args, **kwargs)
    except ValueError:
        raise AcquisitionRejected(issue) from None


def _main_code(code):
    if not re.fullmatch(r"(?:sh|sz|bj)\.[0-9]{6}", code):
        raise ValueError("Invalid exchange/code")
    # Keep only the platform's supported ordinary A-share namespace. The
    # code alone is never an identity; require a matching dated basic record.
    if code.startswith("bj.") or not code[3:].startswith(("60", "00")):
        return False
    legacy_v1.stock_code("SSE" if code.startswith("sh.") else "SZSE", code[3:])
    return True


def _board_directory(directory, interval):
    start, end = interval["start"], interval["end"]
    identities = {}
    for row in _board_rows(directory, "directory", AcquisitionIssue.DIRECTORY_SCHEMA_INVALID):
        code = row["code"]
        # Index identifiers such as sh.000001 are not stocks.
        if row["type"] != "1" or not _board_check(AcquisitionIssue.DIRECTORY_CODE_INVALID, _main_code, code):
            continue
        item = _board_check(AcquisitionIssue.DIRECTORY_STATUS_INVALID, _security, row, etf=False)
        listed = _board_check(AcquisitionIssue.LISTING_DATE_INVALID, session, item["listing"], "listing")
        out = item["delisting"]
        if out and _board_check(AcquisitionIssue.DELISTING_DATE_INVALID, session, out, "delisting") <= listed:
            raise AcquisitionRejected(AcquisitionIssue.LISTING_INTERVAL_INVALID)
        if listed > end or (out and out <= start):
            continue
        if code[3:] in identities:
            raise AcquisitionRejected(AcquisitionIssue.IDENTITY_AMBIGUOUS)
        identities[code[3:]] = item
    return identities


def _board(plan, tables, candidate, empty_halts):
    identities = _board_directory(tables["directory"], plan["interval"])
    candidate["securities"] = identities
    days = {day for day, opened in candidate["calendar"].items() if opened}
    _board_check(AcquisitionIssue.DAILY_SCHEMA_INVALID, require_columns, tables["bars"], days, "daily stock responses")
    upstream = 0
    for day in sorted(days):
        seen = set()
        for row in _board_rows(tables["bars"][day], "stock", AcquisitionIssue.DAILY_SCHEMA_INVALID):
            code = row["code"]
            if day != row["date"]:
                raise AcquisitionRejected(AcquisitionIssue.DAILY_DATE_MISMATCH)
            if code in seen:
                raise AcquisitionRejected(AcquisitionIssue.DAILY_DUPLICATE)
            seen.add(code)
            if _board_check(AcquisitionIssue.DAILY_CODE_INVALID, _main_code, code):
                if code[3:] not in identities:
                    raise AcquisitionRejected(AcquisitionIssue.IDENTITY_MISSING)
                _bar(candidate, row, empty_halts=empty_halts)
        if not seen:
            raise AcquisitionRejected(AcquisitionIssue.DAILY_EMPTY)
        upstream += len(seen)
    return upstream
