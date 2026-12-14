"""Operator reconstruction only. Never send raw event metadata to a research process."""

from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path

from prajna_core.contracts.schema import sha256_text
from prajna_core.data.daily_package import package_instant
from prajna_core.data.field_catalog import FIELDS
from prajna_core.data.historical_directory import directory_day, field_visible, visible_notice
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.market_versions import field_clock, read_field_version
from prajna_core.data.share_events import SHARES, decode_share_events
from prajna_core.workspace.roots import contains_root


def read_local_evidence(path: Path, expected: str, label: str) -> bytes:
    raw = read_local_packet(path, label)
    if sha256(raw).hexdigest() != sha256_text(expected, f"{label} digest"):
        raise ValueError(f"Invalid {label} size or digest")
    return raw


def checked_capital_history(raw, kind, identities):
    """Validate identities against the authorized directory, not an unscoped operator report."""
    packet, groups = decode_share_events(raw, kind, identities)
    return package_instant(packet["collected_at"], "event collection"), groups


def _select(groups, day, cutoff):
    selected = {}
    for (symbol, key, effective), chain in groups.items():
        if effective > day:
            continue
        for row in reversed(chain):
            if visible_notice(row["published"], day, cutoff):
                fields = selected.setdefault(symbol, {})
                if key not in fields or effective > fields[key]["effective"]:
                    fields[key] = row
                break
    return selected


def market_cap(close: str, shares: int) -> str:
    """Multiply checked unadjusted CNY/share by an absolute number of shares."""
    with localcontext() as ctx:
        ctx.prec = 50  # up to 30 price digits and 19 integer share digits
        return format(Decimal(close) * shares, "f")


def _stock(events, bar, cutoff, stale):
    reasons = {}
    values = {}
    for field in SHARES:
        values[field] = None
        if FIELDS[field].reserved_reason:
            reasons[field] = FIELDS[field].reserved_reason
        elif stale:
            reasons[field] = "stale_event_snapshot"
        elif field not in events:
            reasons[field] = "missing_effective_public_event"
        else:
            values[field] = events[field]["value"]
    total, circulating = values["total_shares"], values["circulating_a_shares"]
    if total == 0:
        values["total_shares"] = None
        reasons["total_shares"] = "nonpositive_total_shares"
    if total is not None and circulating is not None and circulating > total:
        values["circulating_a_shares"] = None
        reasons["circulating_a_shares"] = "exceeds_total_shares"
    close = available = correction = cap = None
    if bar is not None and field_visible(bar, "close", cutoff):
        close = bar["close"]
        available, correction = field_clock(bar, "close")
    else:
        reasons["raw_close"] = "missing_timely_close"
    if close and values["total_shares"]:
        cap = market_cap(close, values["total_shares"])
    else:
        reasons["total_market_cap"] = "missing_input"
    return {**values, "raw_close": close, "close_available_at": available,
            "close_correction_received_at": correction, "events": events,
            "total_market_cap": cap, "reasons": reasons}


def selection_caps(history, day, cutoff, scope, inputs):
    """Join only authorized, already clock-filtered Build rows. No operator metadata leaves."""
    collected, groups = history
    selected = _select(groups, day, cutoff)
    for symbol in scope:
        row = inputs.get(symbol, {})
        bar = row if "close" in row else None
        result = _stock(selected.get(symbol, {}), bar, cutoff, collected < cutoff)
        yield symbol, result["total_market_cap"], {
            key: reason for key, reason in result["reasons"].items() if key in ("raw_close", "total_shares")
        }


def _comparison(root, reported, report, identities):
    day = report["date"]
    meta, rows = read_field_version(root, reported, day=day)
    if (meta["pack"] != "universe" or meta["convention"] != "reported-total-v1"
            or meta["data_kind"] != report["data_kind"]
            or not meta["interval"]["start"] <= day <= meta["interval"]["end"]):
        raise ValueError("Expected matching daily reported universe snapshot")
    by_symbol = {r["symbol"]: r for r in rows["securities"]}
    comparison = {}
    for row in rows["observations"]:
        symbol, field = row["symbol"], row["field"]
        if symbol not in report["symbols"]:
            continue
        if any(by_symbol[symbol][k] != identities[symbol][k] for k in ("listing", "exchange", "security_type")):
            raise ValueError("Different reported security identity")
        own = report["symbols"][symbol][field]
        with localcontext() as ctx:
            ctx.prec = 52
            difference = None if own is None else Decimal(own) - Decimal(row["value"])
        comparison.setdefault(symbol, {})[field] = {
            "value": row["value"], "available_at": row["available_at"], "unit": meta["units"][field],
            "difference": None if difference is None else format(difference, "f"),
            "conflict": None if difference is None else difference != 0,
        }
    return {
        "source": meta["source"], "version_id": reported, "collected_at": meta["collected_at"],
        "basis": "reported_snapshot", "decision_input": False, "tolerance": "0",
        "caps_without_reference": sum(
            stock["total_market_cap"] is not None and "total_market_cap" not in comparison.get(symbol, {})
            for symbol, stock in report["symbols"].items()
        ),
        "exact_cap_matches": sum(item.get("total_market_cap", {}).get("conflict") is False
                                 for item in comparison.values()),
        "exact_total_share_matches": sum(item.get("total_shares", {}).get("conflict") is False
                                         for item in comparison.values()),
        "comparison": "reconstructed_minus_reported", "symbols": comparison,
    }


def read_capital(data_root: Path, version_id: str, path: Path, expected_sha256: str, *,
                 day: str, as_of: str, reported_version: str | None = None) -> dict:
    """Explain each historical member, keeping unknowns independent of the price union."""
    report, _, _ = capital_snapshot(data_root, version_id, path, expected_sha256, day=day, as_of=as_of,
                                    reported_version=reported_version)
    return report


def capital_snapshot(data_root: Path, version_id: str, path: Path, expected_sha256: str, *,
                     day: str, as_of: str, reported_version: str | None = None) -> tuple[dict, dict, list]:
    """Also retain pinned join dimensions on the operator host, without a second read."""
    version, rows, opened, cutoff = directory_day(data_root, version_id, day=day, as_of=as_of, table="daily")
    if contains_root(data_root, path):
        raise ValueError("Supply event evidence outside managed assets")
    identities = {r["symbol"]: r for r in rows["securities"]}
    packet, groups = decode_share_events(
        read_local_evidence(path, expected_sha256, "share-event"), version["data_kind"], identities,
    )
    selected = _select(groups, day, cutoff)
    bars = {r["symbol"]: r for r in rows["daily"]}
    stale = package_instant(packet["collected_at"], "event collection") < cutoff
    symbols, unresolved = {}, []
    for symbol, item in identities.items():
        if (item["exchange"] not in opened or item["listing"] > day
                or (item["delisting"] and day >= item["delisting"])):
            continue
        if visible_notice(item["listing_announced_at"], day, cutoff):
            symbols[symbol] = _stock(selected.get(symbol, {}), bars.get(symbol), cutoff, stale)
        else:
            unresolved.append(symbol)
    missing = sorted(symbol for symbol, stock in symbols.items() if stock["total_market_cap"] is None)
    report = {
        "scope": "historical_capital", "status": "completed", "data_kind": version["data_kind"],
        "date": day, "as_of": cutoff.isoformat(), "version_id": version_id,
        "price_collected_at": version["collected_at"],
        "price_source": version["source"], "price_basis": version["price_basis"],
        "event_sha256": expected_sha256, "event_source": packet["source"],
        "event_collected_at": packet["collected_at"], "formula": "unadjusted_A_close * total_shares",
        "units": {**packet["units"], "raw_close": FIELDS["close"].unit,
                  "total_market_cap": FIELDS["total_market_cap"].unit},
        "effective_count": len(unresolved) + len(symbols), "unresolved_listings": sorted(unresolved),
        "missing_market_cap": missing, "reconstructed_count": len(symbols) - len(missing),
        "excluded_basis": ["retrospective"], "event_coverage_verified": False, "forward_eligible": False,
        "symbols": symbols, "formal_validation_eligible": False, "full_market_verified": False,
    }
    if reported_version is not None:
        report["review_only"] = _comparison(data_root, reported_version, report, identities)
    return report, identities, rows["calendar"]
