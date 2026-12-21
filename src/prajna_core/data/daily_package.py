"""Strict local cn-daily-v1 wire contract. No provider calls or inferred gaps."""

import json
import re
from datetime import date, datetime, time
from decimal import Decimal, localcontext
from hashlib import sha256

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.acquisition import AcquisitionIssue
from prajna_core.contracts.schema import session, text
from prajna_core.data.calendar_preview import check_calendar, check_listing, unique_sample_keys
from prajna_core.data.field_catalog import FIELDS

_HEADER = {"schema": "cn-daily-v1", "frequency": "1d", "timezone": "Asia/Shanghai", "price_basis": "unadjusted"}
_PRICES = {"open", "high", "low", "close", "previous_close"}
_BAR = _PRICES | {"volume", "amount", "turnover"}
_FLAGS = {"st", "suspended"}
_PRECISION_FIELDS = ["amount", "volume", "low", "high"]
_PRECISION_REASON = "baostock_etf_amount_precision_v2"
_LEGACY_PRECISION_REASON = "baostock_etf_whole_yuan_rounding"
# Immutable v1 readback contract, never used to select ETFs for a new publication.
_V1_RECEIPT_SECURITIES = frozenset({"511260", "513300", "518880"})


class DailyValidationError(ValueError):
    """Preserve the local validator message and identify the failed check for acquisition."""

    def __init__(self, issue: AcquisitionIssue, message: str):
        super().__init__(message)
        self.issue = issue


def require_columns(item, fields, name):
    if not isinstance(item, dict) or item.keys() != fields:
        raise ValueError(f"Unexpected or missing {name} fields")


def daily_units(kinds, *, historical=False) -> dict[str, str]:
    """Use the diagnostic catalog for the included kinds; no lots or percentages."""
    names = {"calendar", "security", *_FLAGS}
    if historical:
        names.add("delisting_period")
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
    if not fields and isinstance(package, dict) and "directory_basis" in package:
        header = {**header, "directory_basis": "historical_intervals"}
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


# Identities reserved by checked-in cn-daily-v1 examples, not a heuristic
# over provider names. The fixture license never grants market-data rights.
_FIXTURE_SOURCES = frozenset({
    "fixture-bars", "prajna-invented-intervals", "prajna-synthetic-fixture", "synthetic-daily", "synthetic-etf", "synthetic-baostock-sdk",
})


def check_local_origin(
    manifest: dict, source: str | None, license_reference: str | None, expected_data_kind: str | None,
) -> None:
    """Compare the manual operator's pins. This is not authentication or a license grant."""
    origin = manifest["source"], manifest["license"]["reference"]
    if "quarantined" in (origin[0].casefold(), origin[1].casefold()):
        raise ValueError("Quarantined input")
    synthetic = manifest["data_kind"] == "synthetic"
    if not synthetic and (origin[0].casefold() in _FIXTURE_SOURCES or origin[1].casefold() == "fixture-v1"):
        raise ValueError("A reserved synthetic fixture source or license cannot be used for real or replay data")
    if expected_data_kind is not None and expected_data_kind != manifest["data_kind"]:
        raise ValueError("Expected --expect-data-kind to match the package")
    if any(value.casefold() in {"unknown", "none", "null", "unverified", "na", "not_authorized"}
           for value in origin):
        raise ValueError("Expected named source and license identifiers, not placeholders")
    if synthetic and source is None and license_reference is None:
        return
    if (source, license_reference) != origin:
        raise ValueError("Expected --source and --license-reference matching the package")
    if not synthetic:
        if expected_data_kind is None:
            raise ValueError("Provide --expect-data-kind for real or replay files")
        collected = package_instant(manifest["collected_at"], "collected_at")
        if collected > datetime.now(legacy_v1.CN_TZ):
            raise ValueError("Future collected_at: verify the package and the operator clock")


def check_publication_origin(meta, kind, plan=None):
    """Verify declarations and operator pins at the point of reuse, never attest actual rights."""
    check_source_license(meta)
    package_instant(meta["collected_at"], "collected_at")
    source, grant = meta["source"], meta["license"]["reference"]
    check_local_origin(meta, plan["source"] if plan else source,
                       plan["license_reference"] if plan else grant, kind)
    if kind != "synthetic" and source.casefold() in {
        "prajna-invented-events", "prajna-invented-filings", "fixture-board", "synthetic",
        "synthetic-capital", "synthetic-universe", "synthetic-financial", "synthetic-index",
        "synthetic-industry", "synthetic-actions", "synthetic-nav", "invented-index-and-industry",
    }:
        raise ValueError("Synthetic example cannot provide real published evidence")


def _notice(stamp, collected, name):
    if isinstance(stamp, str) and len(stamp) == 10:
        if session(stamp, name) > collected.date().isoformat():
            raise ValueError(f"Future {name}")
    elif package_instant(stamp, name) > collected:
        raise ValueError(f"Future {name}")


def _trade_dates(item, calendar, collected):
    for key in ("first_trade", "last_trade"):
        if item[key] is None:
            continue
        day = session(item[key], key)
        if (day < item["listing"] or (item["delisting"] and day >= item["delisting"])
                or date.fromisoformat(day).weekday() >= 5 or day > collected.date().isoformat()
                or (day in calendar and item["exchange"] not in calendar[day])):
            raise ValueError(f"Invalid {key} session")
    if item["first_trade"] and item["last_trade"] and item["first_trade"] > item["last_trade"]:
        raise ValueError("Invalid trade order")


def _trade_evidence(securities, daily, status):
    for symbol, item in securities.items():
        first, last = item["first_trade"], item["last_trade"]
        for day in (first, last):
            if day and (daily.get((day, symbol), {}).get("volume") == 0
                        or status.get((day, symbol), {}).get("suspended")):
                raise ValueError("Declared trade conflicts with zero volume or suspension")
    for (day, symbol), row in daily.items():
        item = securities[symbol]
        first, last = item["first_trade"], item["last_trade"]
        if row["volume"] and ((first and day < first) or (last and day > last)):
            raise ValueError("Positive volume outside trade interval")


def _identities(securities, calendar, collected, historical):
    if not isinstance(securities, dict) or not securities:
        raise ValueError("Expected securities")
    keys = {"exchange", "security_type", "board", "listing", "delisting", "delisting_announced_at"}
    if historical:
        keys.update({"listing_announced_at", "first_trade", "last_trade"})
    for symbol, item in securities.items():
        if not re.fullmatch(r"[0-9]{6}", symbol):
            raise ValueError("Expected six-digit security identity")
        require_columns(item, keys, "security")
        if historical and item["security_type"] != "stock":
            raise ValueError("Historical directory requires main-board stocks")
        _, listing = check_listing(symbol, item, calendar)
        if date.fromisoformat(listing).weekday() >= 5:
            raise DailyValidationError(AcquisitionIssue.WEEKEND_LISTING, "Weekend listing")
        if item["board"] != ("main" if item["security_type"] == "stock" else "etf"):
            raise ValueError("Invalid security board")
        end = item["delisting"]
        if end is not None and session(end, "delisting") <= listing:
            raise ValueError("Invalid delisting date")
        announced = item["delisting_announced_at"]
        if historical:
            _trade_dates(item, calendar, collected)
            if item["listing_announced_at"] is not None:
                _notice(item["listing_announced_at"], collected, "listing announcement")
            if announced is not None:
                if not end:
                    raise ValueError("Missing delisting date")
                _notice(announced, collected, "delisting announcement")
        elif announced is not None and (end is None or package_instant(announced, "delisting announcement") > collected):
            raise ValueError("Unsubstantiated delisting announcement")


def daily_decimal(value, key):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,12})?", value):
        message = f"Invalid exact decimal {key}"
        if key in _PRICES:
            raise DailyValidationError(AcquisitionIssue.PRICE_INVALID, message)
        if key == "amount":
            raise DailyValidationError(AcquisitionIssue.AMOUNT_INVALID, message)
        if key in {"turn", "turnover"}:
            raise DailyValidationError(AcquisitionIssue.TURNOVER_INVALID, message)
        raise ValueError(message)
    result = Decimal(value)
    if key in _PRICES and result <= 0:
        raise DailyValidationError(AcquisitionIssue.PRICE_INVALID, f"Expected positive {key}")
    return result


def daily_close(day: str) -> datetime:
    """Earliest possible final daily bar in the Shanghai snapshot convention."""
    return datetime.combine(date.fromisoformat(day), time(15), legacy_v1.CN_TZ)


def _bar(row, etf, available, *, precision=False):
    if available < daily_close(row["date"]):
        raise ValueError("Daily bar unavailable before close")
    price = {key: daily_decimal(row[key], key) for key in sorted(_PRICES) if key != "previous_close" or row[key] is not None}
    if not all(price["low"] <= price[key] <= price["high"] for key in ("open", "close")):
        raise DailyValidationError(AcquisitionIssue.OHLC_INCONSISTENT, "Inconsistent OHLC")
    volume = row["volume"]
    if type(volume) is not int or not 0 <= volume < 2**63:
        raise DailyValidationError(AcquisitionIssue.DAILY_VOLUME_INVALID, "Invalid volume")
    amount = daily_decimal(row["amount"], "amount")
    with localcontext() as context:
        context.prec = 50  # 30 price digits x up to 19 integer volume digits
        outside = max(Decimal(0), price["low"] * volume - amount, amount - price["high"] * volume)
        if outside > 0 and not (
            precision and etf and volume > 0 and amount > 0
            and amount == amount.to_integral_value() and outside <= Decimal("0.50")
        ):
            raise DailyValidationError(
                AcquisitionIssue.AMOUNT_VOLUME_INCONSISTENT, "Inconsistent amount, volume and OHLC units"
            )
    if row["turnover"] is not None:
        if etf or (daily_decimal(row["turnover"], "turnover") and not volume):
            raise DailyValidationError(AcquisitionIssue.TURNOVER_INVALID, "Inconsistent turnover")
    return outside > 0


def _precision_fact(row, reason):
    return {"symbol": row["symbol"], "session": row["date"], "fields": _PRECISION_FIELDS, "reason": reason}


def recorded_precision_policy(warnings):
    """Reread the policy bound into this shard, never restamp a historical receipt."""
    if not warnings:
        return False
    reasons = {w["reason"] for w in warnings}
    if len(reasons) != 1 or not reasons <= {_PRECISION_REASON, _LEGACY_PRECISION_REASON}:
        raise ValueError("Unknown or mixed ETF precision policies")
    return reasons.pop()


def _check_precision_envelope(reason, securities):
    if reason == _LEGACY_PRECISION_REASON and not set(securities) <= _V1_RECEIPT_SECURITIES:
        raise ValueError("Outside the legacy ETF precision receipt scope")


def isolate_etf_amount_conflicts(candidate, *, precision=False):
    """Keep values intact; distinguish admitted source precision from excluded conflicts."""
    good, isolated, warnings = [], [], []
    reason = _PRECISION_REASON if precision is True else precision
    _check_precision_envelope(reason, candidate["securities"])
    for row in candidate["daily"]:
        try:
            rounded = _bar(row, candidate["securities"][row["symbol"]]["security_type"] == "etf",
                           package_instant(row["available_at"], "available_at"), precision=precision)
        except DailyValidationError as error:
            if error.issue != AcquisitionIssue.AMOUNT_VOLUME_INCONSISTENT:
                raise
            isolated.append(_precision_fact(row, error.issue.value))
        else:
            good.append(row)
            if rounded:
                warnings.append(_precision_fact(row, reason))
    # Status remains independent of suspect prices.
    candidate["daily"] = good
    return isolated, sorted(warnings, key=lambda w: (w["symbol"], w["session"]))


def _records(package, name, collected, *, allow_empty=False, precision_warnings=()):
    records = package.pop(name)
    if not isinstance(records, list) or (not records and not allow_empty):
        raise ValueError(f"Expected nonempty {name} records")
    seen, matched = {}, []
    reason = recorded_precision_policy(precision_warnings)
    _check_precision_envelope(reason, package["securities"])
    fields = _BAR if name == "daily" else _FLAGS
    if name == "status" and "directory_basis" in package:
        fields = fields | {"delisting_period"}
    for row in records:
        require_columns(row, {"date", "symbol", "available_at"} | fields, name)
        day, symbol = session(row["date"], "date"), text(row["symbol"], "symbol")
        key = day, symbol
        if key in seen:
            raise ValueError(f"Unexpected duplicate {name} record")
        item = package["securities"].get(symbol)
        if not item:
            raise ValueError("Missing security identity")
        if item["exchange"] not in package["calendar"].get(day, ()):
            raise ValueError("Expected open session")
        if day < item["listing"] or (item["delisting"] is not None and day >= item["delisting"]):
            raise DailyValidationError(
                AcquisitionIssue.EVIDENCE_OUTSIDE_LISTING, "Evidence outside listing/delisting interval"
            )
        available = package_instant(row["available_at"], "available_at")
        if available > collected:
            raise ValueError("Availability later than collected_at")
        etf = item["security_type"] == "etf"
        if name == "daily":
            rounded = _bar(row, etf, available, precision=bool(reason))
            if rounded:
                matched.append(_precision_fact(row, reason))
        else:
            for flag in sorted(fields):
                if row[flag] is not None and (type(row[flag]) is not bool or (etf and flag == "st")):
                    raise ValueError(f"Invalid {flag} flag")
        seen[key] = row
    if sorted(matched, key=lambda w: (w["symbol"], w["session"])) != list(precision_warnings):
        raise ValueError("ETF rounding warnings do not match the exact daily observations")
    return seen


def snapshot_header(raw: bytes, *, fields: bool) -> tuple[dict, datetime, dict]:
    package = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_sample_keys)
    collected = _metadata(package, fields=fields)
    calendar = package["calendar"]
    interval = check_calendar(calendar)
    securities = package["securities"]
    _identities(securities, calendar, collected, "directory_basis" in package)
    return package, collected, interval.to_json()


def decode_daily(raw: bytes, *, precision_warnings=()) -> tuple[dict, dict]:
    """Validate before archiving anything; preserve missing rows, exact decimals and receipt clocks."""
    package, collected, interval = snapshot_header(raw, fields=False)
    if precision_warnings and (
        package["source"] != "baostock-public-daily" or package["data_kind"] != "real"
        or package["license"]["reference"] != "baostock-personal-daily-v1"
        or any(item["security_type"] != "etf" for item in package["securities"].values())
    ):
        raise ValueError("ETF rounding is restricted to native personal BaoStock history")
    rows = _daily_rows(package, collected, precision_warnings=precision_warnings)
    del package["calendar"], package["securities"]
    return {
        **package, "scope": "market_data_version", "package_sha256": sha256(raw).hexdigest(),
        "counts": {name: len(records) for name, records in rows.items()}, "interval": interval,
    }, rows


def transient_daily_rows(candidate: dict, *, precision_warnings=()) -> dict:
    """Inspect a source in memory, without manufacturing any license or publication."""
    collected = package_instant(candidate["collected_at"], "collected_at")
    check_calendar(candidate["calendar"])
    _identities(candidate["securities"], candidate["calendar"], collected, False)
    return _daily_rows(candidate.copy(), collected, allow_empty=True, precision_warnings=precision_warnings)


def _daily_rows(package, collected, *, allow_empty=False, precision_warnings=()):
    calendar, securities = package["calendar"], package["securities"]
    kinds = {item["security_type"] for item in securities.values()}
    if package["units"] != daily_units(kinds, historical="directory_basis" in package):
        raise ValueError("Expected exact catalog units for the included security types")
    daily = _records(package, "daily", collected, allow_empty=allow_empty, precision_warnings=precision_warnings)
    status = _records(package, "status", collected, allow_empty=allow_empty)
    if "directory_basis" in package:
        _trade_evidence(securities, daily, status)
    for key, row in daily.items():
        if row["volume"] and status.get(key, {}).get("suspended"):
            raise ValueError("Positive volume while suspended")
    return {
        "calendar": [{"date": day, "open_exchanges": sorted(markets)} for day, markets in sorted(calendar.items())],
        "securities": [{"symbol": symbol, **item} for symbol, item in sorted(securities.items())],
        "daily": [daily[key] for key in sorted(daily)],
        "status": [status[key] for key in sorted(status)],
    }
