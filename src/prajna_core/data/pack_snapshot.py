"""Validate a whole snapshot before publication. Never splice sources or infer historical eligibility."""

import re
from bisect import bisect_left
from decimal import Decimal
from hashlib import sha256

from prajna_core.adapters.a_stock_data import parse_eastmoney_dividend_page
from prajna_core.contracts.schema import canonical_json, digest, session, text
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.daily_package import decode_daily, package_instant, snapshot_header
from prajna_core.data.field_catalog import FIELDS
from prajna_core.data.field_diagnostics import plausible_field

# Small, explicit wire conventions. Enhanced evidence is not a PIT ledger.
ENHANCED = {
    "universe": ("reported-total-v1", {"total_shares", "total_market_cap", "circulating_a_shares"}),
    "financial": ("consolidated-ytd-v1", {"total_assets", "net_profit", "operating_cash_flow"}),
    "industry": ("reported-industry-v1", {"industry"}),
    "index": ("reported-membership-v1", {"index_members"}),
    "actions": ("reported-per-share-v1", {"dividend", "bonus_ratio", "split_ratio"}),
    "nav": ("reported-nav-v1", {"etf_nav"}),
}


def _check_dividend_page(meta, securities, observations):
    # A captured Eastmoney page does not establish complete history or payment.
    if meta["pack"] != "actions" or len(securities) != 1 or set(meta["units"]) != {"dividend"}:
        raise ValueError("Expected one Eastmoney dividend symbol")
    evidence = canonical_json(meta.pop("evidence")).encode("ascii")
    page = parse_eastmoney_dividend_page(evidence, next(iter(securities)))
    expected = [(item["date"], Decimal(item["value"])) for item in observations]
    received = []
    for record in page["records"]:
        if record["ex_date"] is None or record["cash_per_share"] is None:
            raise ValueError("Incomplete Eastmoney ex-date or amount")
        received.append((record["ex_date"], Decimal(record["cash_per_share"])))
    if sorted(expected) != sorted(received):
        raise ValueError("Eastmoney ex-date or per-share cash mismatch")
    meta["evidence_sha256"] = sha256(evidence).hexdigest()


def _decode_fields(raw, name):
    meta, collected, interval = snapshot_header(raw, fields=True)
    convention, allowed = ENHANCED[name]
    units = meta["units"]
    if (
        meta["pack"] != name
        or meta["convention"] != convention
        or not isinstance(units, dict)
        or not units
        or not units.keys() <= allowed
        or units != {k: FIELDS[k].unit for k in units}
    ):
        raise ValueError("Unexpected pack, convention, fields or units")
    calendar, securities = meta.pop("calendar"), meta.pop("securities")
    observations = meta.pop("observations")
    if not isinstance(observations, list) or not observations:
        raise ValueError("Expected observations")
    seen = {}
    for row in observations:
        if not isinstance(row, dict) or row.keys() != {
            "symbol",
            "date",
            "field",
            "value",
            "available_at",
        }:
            raise ValueError("Invalid observation columns")
        day, symbol, field = (
            session(row["date"], "date"),
            text(row["symbol"], "symbol"),
            text(row["field"], "field"),
        )
        key = day, symbol, field
        item = securities.get(symbol)
        if (
            not item
            or item["exchange"] not in calendar.get(day, ())
            or day < item["listing"]
            or (item["delisting"] and day >= item["delisting"])
            or key in seen
            or field not in units
        ):
            raise ValueError("Invalid observation identity, field or date")
        if package_instant(row["available_at"], "available_at") > collected:
            raise ValueError("Observation available after collection")
        value = row["value"]
        if FIELDS[field].unit in {"CNY", "CNY/share", "ratio", "CNY/unit"}:
            if not isinstance(value, str) or not re.fullmatch(
                r"-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,12})?", value
            ):
                raise ValueError("Expected exact decimal string")
            value = float(value)  # Sign check only. Store original exact wire value.
        if not plausible_field(field, value, symbol):
            raise ValueError("Invalid observation value")
        seen[key] = {**row, "value": canonical_json(row["value"])}
    if {k[2] for k in seen} != units.keys():
        raise ValueError("Declared field missing from observations")
    if meta["source"] == "eastmoney-dividend":
        _check_dividend_page(meta, securities, observations)
    rows = {
        "calendar": [{"date": k, "open_exchanges": sorted(v)} for k, v in sorted(calendar.items())],
        "securities": [{"symbol": k, **v} for k, v in sorted(securities.items())],
        "observations": [seen[key] for key in sorted(seen)],
    }
    return {
        **meta,
        "scope": "market_data_version",
        "package_sha256": sha256(raw).hexdigest(),
        "counts": {k: len(v) for k, v in rows.items()},
        "interval": interval,
    }, rows


def snapshot_summary(meta, rows, *, allow_empty=False):
    _, bound = settlement_bound(meta["collected_at"])
    sessions = [row for row in rows["calendar"] if row["date"] <= bound and row["open_exchanges"]]
    records = rows.get("daily", rows.get("observations"))
    days = [row["date"] for row in records if row["date"] <= bound]
    if not days and not allow_empty:
        raise ValueError("No settled observations")
    cutoffs = {}
    missing = None
    if "daily" in rows:
        # Avoid materializing the market-calendar x securities product.
        by_market = {
            e: [s["date"] for s in sessions if e in s["open_exchanges"]] for e in ("SSE", "SZSE")
        }
        expected = 0
        for item in rows["securities"]:
            opened = by_market[item["exchange"]]
            stop = bisect_left(opened, item["delisting"]) if item["delisting"] else len(opened)
            expected += stop - bisect_left(opened, item["listing"])
        missing = expected - len(days)
        for table in ("daily", "status"):
            cutoffs[table] = max(
                (r["date"] for r in rows[table] if r["date"] <= bound), default=None
            )
    else:
        for field in meta["units"]:
            cutoffs[field] = max(
                (r["date"] for r in records if r["field"] == field and r["date"] <= bound),
                default=None,
            )
    return {
        "latest_settled": sessions[-1]["date"] if sessions else None,
        "available_through": max(days, default=None),
        "field_cutoffs": cutoffs,
        "first_observation": min(days, default=None),
        "missing_sessions": missing,
    }


def inspect_pack(raw, name, source, kind, *, precision_warnings=()):
    """Derive declared scope from validated bytes; this by itself never authorizes publication."""
    if name in {"daily", "etf"}:
        meta, rows = decode_daily(raw, precision_warnings=precision_warnings)
    else:
        meta, rows = _decode_fields(raw, name)
    if source == "eastmoney-dividend" and name != "actions":
        raise ValueError("Eastmoney dividend capture is for actions only")
    scope = {key: meta[key] for key in ("schema", "data_kind", "units")}
    scope["calendar"] = {r["date"]: r["open_exchanges"] for r in rows["calendar"]}
    scope["securities"] = {
        s["symbol"]: {k: v for k, v in s.items() if k != "symbol"} for s in rows["securities"]
    }
    if meta["source"] != source or meta["data_kind"] != kind:
        raise ValueError("Snapshot scope mismatch")
    expected_kind = "etf" if name in ("etf", "nav") else "stock"
    if any(s["security_type"] != expected_kind for s in rows["securities"]):
        raise ValueError("Wrong asset type")
    return meta, rows, snapshot_summary(meta, rows), digest(scope)


def decode_pack(raw, name, source, kind, scope_sha256, *, precision_warnings=()):
    meta, rows, summary, observed = inspect_pack(raw, name, source, kind, precision_warnings=precision_warnings)
    if observed != scope_sha256:
        raise ValueError("Snapshot scope mismatch")
    return meta, rows, summary
