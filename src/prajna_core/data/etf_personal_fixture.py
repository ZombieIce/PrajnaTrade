"""One deterministic offline dataset for installed personal ETF rehearsal."""

from datetime import date, timedelta
from functools import cache
from hashlib import sha256

from prajna_core.contracts.schema import canonical_json, digest

FIXTURE_NAME = "personal-etf-thirteen-v1"
FIXTURE_SOURCE = "synthetic-baostock-sdk"
FIXTURE_ARCHIVE = "fixture-v1"
FIXTURE_EVIDENCE_PURPOSE = "personal_etf_fixture_evidence"
FIXTURE_SYMBOLS = (
    "510300", "510360", "510500", "511260", "512010", "512100", "512480",
    "512660", "512690", "512880", "513300", "515080", "518880",
)
FIXTURE_START = "2024-02-12"
FIXTURE_END = "2024-03-17"


def _table(columns, rows):
    return {"error_code": "0", "fields": columns.split(","), "rows": rows}


def _field(symbol, day, field, clock, value, unit):
    observed = f"{day}T{clock}:00+08:00"
    return {
        "symbol": symbol, "session": day, "field": field, "effective_at": observed,
        "release": {"kind": "exact", "lower": observed, "upper": observed,
                    "basis": "invented_original_release_record"},
        "revision": "original-1", "replaces": None, "state": "original",
        "expires_at": None, "revoked_at": None, "value_sha256": digest({"value": value, "unit": unit}),
    }


@cache
def fixture_capture() -> bytes:
    """Return exact SDK-shaped invented data. No filesystem or provider input."""
    start, end = date.fromisoformat(FIXTURE_START), date.fromisoformat(FIXTURE_END)
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    sessions = [day.isoformat() for day in days if day.weekday() < 5]
    calendar = _table("calendar_date,is_trading_day", [[day.isoformat(), str(int(day.weekday() < 5))] for day in days])
    directory, bars, claims = {}, {}, []
    for offset, symbol in enumerate(FIXTURE_SYMBOLS):
        code = f"sh.{symbol}"
        directory[code] = _table("code,code_name,ipoDate,outDate,type,status",
                                 [[code, "invented ETF", FIXTURE_START, "", "5", "1"]])
        rows = []
        previous = 12 + offset
        for index, day in enumerate(sessions):
            price = 12 + offset + index // (4 + offset % 5)
            quote = str(price)
            rows.append([day, code, quote, quote, quote, quote, str(previous), "100", str(100 * price), "3", "1"])
            previous = price
            claims.extend([
                _field(symbol, day, "etf_open", "09:30", quote, "CNY/unit"),
                _field(symbol, day, "etf_close", "15:00", quote, "CNY/unit"),
                _field(symbol, day, "suspended", "09:00", False, "flag"),
            ])
        bars[code] = _table("date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus", rows)
    return canonical_json({"calendar": calendar, "directory": directory, "bars": bars,
                           "field_evidence": {"schema": "synthetic-etf-field-records-v1", "records": claims}}).encode("ascii")


def fixture_sha256() -> str:
    return sha256(fixture_capture()).hexdigest()


def is_fixture_plan(plan) -> bool:
    """Require the exact offline fixture, not a caller's assertion about a file."""
    return (
        plan.get("data_kind") == "synthetic" and plan.get("source") == FIXTURE_SOURCE
        and plan.get("fixture_sha256") == fixture_sha256()
        and plan.get("profile") == "minimal" and plan.get("asset") == "etf"
        and plan.get("price_basis") == "unadjusted"
        and plan.get("codes") == [f"sh.{symbol}" for symbol in FIXTURE_SYMBOLS]
        and plan.get("interval") == {"start": FIXTURE_START, "end": FIXTURE_END}
    )
