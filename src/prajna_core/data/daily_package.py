"""Strict local cn-daily-v1 wire contract. No provider calls or inferred gaps."""

import json
import re
from datetime import date, datetime, time
from decimal import Decimal, localcontext
from hashlib import sha256

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import session, text
from prajna_core.data.calendar_preview import check_calendar, check_listing, unique_sample_keys
from prajna_core.data.field_catalog import FIELDS

_HEADER = {"schema": "cn-daily-v1", "frequency": "1d", "timezone": "Asia/Shanghai", "price_basis": "unadjusted"}
_PRICES = {"open", "high", "low", "close", "previous_close"}
_BAR = _PRICES | {"volume", "amount", "turnover"}
_FLAGS = {"st", "suspended"}


def require_columns(item, fields, name):
    if not isinstance(item, dict) or item.keys() != fields:
        raise ValueError(f"Unexpected or missing {name} fields")


def daily_units(kinds) -> dict[str, str]:
    """Use the diagnostic catalog for the included kinds; no lots or percentages."""
    names = {"calendar", "security", *_FLAGS}
    if "stock" in kinds:
        names.update(_BAR)
    if "etf" in kinds:
        names.update("etf_" + name for name in _BAR - {"turnover"})
    return {key: FIELDS[key].unit for key in sorted(names)}


def package_instant(value, name):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-5][0-9])",
        value,
    ):
        raise ValueError(f"Expected ISO {name} with timezone")
    try:
        return legacy_v1.evidence_instant(value, name).astimezone(legacy_v1.CN_TZ)
    except (OverflowError, ValueError):
        raise ValueError(f"Invalid {name}") from None


def _metadata(package, *, fields=False):
    header = {**_HEADER, "schema": "cn-fields-v1", "price_basis": "reported_snapshot"} if fields else _HEADER
    tables = {"pack", "observations", "convention"} if fields else {"daily", "status"}
    if fields and isinstance(package, dict) and package.get("source") == "eastmoney-dividend":
        tables.add("evidence")
    require_columns(package, header.keys() | {"data_kind", "source", "license", "collected_at", "units",
                                      "calendar", "securities"} | tables, "package")
    for key, expected in header.items():
        if package[key] != expected:
            raise ValueError(f"Expected {key}={expected}")
    if package["data_kind"] not in ("synthetic", "replay", "real"):
        raise ValueError("Invalid data_kind")
    check_source_license(package)
    return package_instant(package["collected_at"], "collected_at")


def check_source_license(package):
    license_info = package["license"]
    require_columns(license_info, {"reference", "scope"}, "license")
    if license_info["scope"] != "private_research_and_archive":
        raise ValueError("Missing license for private research and archival")
    for name, value in (("license reference", license_info["reference"]), ("source", package["source"])):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", text(value, name)):
            raise ValueError(f"Expected a non-secret {name} identifier")


def _identities(securities, calendar, collected):
    if not isinstance(securities, dict) or not securities:
        raise ValueError("Expected securities")
    for symbol, item in securities.items():
        require_columns(item, {"exchange", "security_type", "board", "listing", "delisting",
                      "delisting_announced_at"}, "security")
        _, listing = check_listing(symbol, item, calendar)
        if date.fromisoformat(listing).weekday() >= 5:
            raise ValueError("Weekend listing")
        if item["board"] != ("main" if item["security_type"] == "stock" else "etf"):
            raise ValueError("Invalid security board")
        end = item["delisting"]
        if end is not None and session(end, "delisting") <= listing:
            raise ValueError("Invalid delisting date")
        announced = item["delisting_announced_at"]
        if announced is not None and (end is None or package_instant(announced, "delisting announcement") > collected):
            raise ValueError("Unsubstantiated delisting announcement")


def daily_decimal(value, key):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,12})?", value):
        raise ValueError(f"Invalid exact decimal {key}")
    result = Decimal(value)
    if key in _PRICES and result <= 0:
        raise ValueError(f"Expected positive {key}")
    return result


def daily_close(day: str) -> datetime:
    """Earliest possible final daily bar in the Shanghai snapshot convention."""
    return datetime.combine(date.fromisoformat(day), time(15), legacy_v1.CN_TZ)


def _bar(row, etf, available):
    if available < daily_close(row["date"]):
        raise ValueError("Daily bar unavailable before close")
    price = {key: daily_decimal(row[key], key) for key in sorted(_PRICES) if key != "previous_close" or row[key] is not None}
    if not all(price["low"] <= price[key] <= price["high"] for key in ("open", "close")):
        raise ValueError("Inconsistent OHLC")
    volume = row["volume"]
    if type(volume) is not int or not 0 <= volume < 2**63:
        raise ValueError("Invalid volume")
    # The package declares exact CNY and the same execution universe as the
    # high/low. Never guess an implicit lots multiplier or rounding tolerance.
    amount = daily_decimal(row["amount"], "amount")
    with localcontext() as context:
        context.prec = 50  # 30 price digits x up to 19 integer volume digits
        if not price["low"] * volume <= amount <= price["high"] * volume:
            raise ValueError("Inconsistent amount, volume and OHLC units")
    if row["turnover"] is not None:
        if etf or (daily_decimal(row["turnover"], "turnover") and not volume):
            raise ValueError("Inconsistent turnover")


def _records(package, name, collected):
    records = package.pop(name)
    if not isinstance(records, list) or not records:
        raise ValueError(f"Expected nonempty {name} records")
    seen = {}
    for row in records:
        fields = _BAR if name == "daily" else _FLAGS
        require_columns(row, {"date", "symbol", "available_at"} | fields, name)
        day, symbol = session(row["date"], "date"), text(row["symbol"], "symbol")
        key = day, symbol
        if key in seen:
            raise ValueError(f"Unexpected duplicate {name}: {symbol} {day}")
        item = package["securities"].get(symbol)
        if not item:
            raise ValueError("Missing security identity")
        if item["exchange"] not in package["calendar"].get(day, ()):
            raise ValueError("Expected open session")
        if day < item["listing"] or (item["delisting"] is not None and day >= item["delisting"]):
            raise ValueError("Evidence outside listing/delisting interval")
        available = package_instant(row["available_at"], "available_at")
        if available > collected:
            raise ValueError("Availability later than collected_at")
        etf = item["security_type"] == "etf"
        if name == "daily":
            _bar(row, etf, available)
        else:
            for flag in sorted(_FLAGS):
                if row[flag] is not None and (type(row[flag]) is not bool or (etf and flag == "st")):
                    raise ValueError(f"Invalid {flag} flag")
        seen[key] = row
    return seen


def snapshot_header(raw: bytes, *, fields: bool) -> tuple[dict, datetime, dict]:
    package = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_sample_keys)
    collected = _metadata(package, fields=fields)
    calendar = package["calendar"]
    interval = check_calendar(calendar)
    securities = package["securities"]
    _identities(securities, calendar, collected)
    return package, collected, interval.to_json()


def decode_daily(raw: bytes) -> tuple[dict, dict]:
    """Validate before archiving anything; preserve missing rows, exact decimals and receipt clocks."""
    package, collected, interval = snapshot_header(raw, fields=False)
    calendar, securities = package["calendar"], package["securities"]
    if package["units"] != daily_units({item["security_type"] for item in securities.values()}):
        raise ValueError("Expected exact catalog units for the included security types")
    daily = _records(package, "daily", collected)
    status = _records(package, "status", collected)
    for key, row in daily.items():
        if row["volume"] and status.get(key, {}).get("suspended"):
            raise ValueError("Positive volume while suspended")
    del package["calendar"], package["securities"]
    rows = {
        "calendar": [{"date": day, "open_exchanges": sorted(markets)} for day, markets in sorted(calendar.items())],
        "securities": [{"symbol": symbol, **item} for symbol, item in sorted(securities.items())],
        "daily": [daily[key] for key in sorted(daily)],
        "status": [status[key] for key in sorted(status)],
    }
    return {
        **package, "scope": "market_data_version", "package_sha256": sha256(raw).hexdigest(),
        "counts": {name: len(records) for name, records in rows.items()}, "interval": interval,
    }, rows
