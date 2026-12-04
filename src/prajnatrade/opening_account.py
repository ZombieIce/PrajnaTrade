"""Reusable, content-addressed stock opening accounts (no simulated history)."""

from __future__ import annotations

import json
import math
import re
from datetime import date
from pathlib import Path
from sys import float_info
from typing import Any

from prajnatrade.asset_class import ETF, asset_class
from prajnatrade.lot_execution import POSITION_PURPOSES
from prajnatrade.protected_eval import evaluation_store, write_trusted_record_once
from prajnatrade.snapshot import canonical_hash, manifest, stock_pool_lots

_KIND = "stock_opening_account"


def _session(value: object, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"{label} must be an ISO trading date.")
    return date.fromisoformat(value).isoformat()


def _evidence(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} requires a nonempty evidence reference.")
    return value.strip()


def _number(value: object, label: str) -> float:
    if type(value) not in (int, float) or not 0 <= value <= float_info.max:
        raise ValueError(f"{label} must be finite and nonnegative.")
    return float(value)


def _quantity(value: object, *, may_be_zero: bool) -> int:
    if type(value) is not int or not (0 if may_be_zero else 1) <= value <= 2**53:
        raise ValueError("Opening quantities must be whole shares in the supported range.")
    return value


def _lots(rows: object, symbols: set[str], start: str) -> list[dict]:
    if not isinstance(rows, list):
        raise ValueError("Opening lots must be an array.")
    lots, identities = [], set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {
                "symbol", "lot_id", "position_purpose", "quantity", "acquired_on",
                "cost_per_share", "evidence",
            }
        ):
            raise ValueError("Opening lots require identity, purpose, quantity, acquisition, cost and evidence.")
        symbol = row["symbol"]
        if not isinstance(symbol, str) or symbol not in symbols:
            raise ValueError("Opening lot symbol is outside the frozen pool.")
        lot_id = _evidence(row["lot_id"], "lot_id")
        # Imported IDs cannot collide with the engine's symbol:date:purpose acquisition IDs.
        if ":" in lot_id or (symbol, lot_id) in identities:
            raise ValueError("Opening lot IDs must be unique per symbol and cannot contain ':'.")
        identities.add((symbol, lot_id))
        if row["position_purpose"] not in POSITION_PURPOSES:
            raise ValueError("Opening lot purpose must be core or swing.")
        acquired = row["acquired_on"]
        if acquired is not None:
            acquired = _session(acquired, "acquired_on")
            if acquired >= start:
                raise ValueError("Opening lots must be acquired before the opening session.")
        cost = row["cost_per_share"]
        if cost is not None:
            cost = _number(cost, "cost_per_share")
        pending = [field for field, value in (("acquired_on", acquired), ("cost_per_share", cost)) if value is None]
        lots.append({
            **row, "lot_id": lot_id, "quantity": _quantity(row["quantity"], may_be_zero=False),
            "acquired_on": acquired, "cost_per_share": cost,
            "evidence": _evidence(row["evidence"], "opening lot"),
            **({"status": "pending_verification", "pending_fields": pending} if pending else {}),
        })
    # The input order breaks same-day FIFO ties; an unknown date grants no sellability.
    return sorted(lots, key=lambda row: (row["symbol"], row["acquired_on"] or start))


def _record_entitlements(rows: object, symbols: set[str], start: str) -> list[dict]:
    if not isinstance(rows, list):
        raise ValueError("Opening record_entitlements must be an array.")
    records, identities = [], set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"symbol", "event_id", "record_date", "quantity", "evidence"}:
            raise ValueError("Opening record entitlement requires symbol, event ID, date, quantity and evidence.")
        symbol = row["symbol"]
        if not isinstance(symbol, str) or symbol not in symbols:
            raise ValueError("Opening record entitlement symbol is outside the frozen pool.")
        event_id = _evidence(row["event_id"], "event_id")
        record_date = _session(row["record_date"], "record_date")
        if record_date >= start or (symbol, event_id) in identities:
            raise ValueError("Opening evidence must identify one pre-opening record date per dividend event.")
        identities.add((symbol, event_id))
        records.append({
            "symbol": symbol, "event_id": event_id, "record_date": record_date,
            "quantity": _quantity(row["quantity"], may_be_zero=True),
            "evidence": _evidence(row["evidence"], "record entitlement"),
        })
    return sorted(records, key=lambda row: (row["symbol"], row["event_id"]))


def _account_body(source: object, pool: dict) -> dict[str, Any]:
    required = {"schema_version", "scope", "start_date", "cash", "cash_evidence"}
    if (
        not isinstance(source, dict)
        or not required <= source.keys() <= required | {"lots", "record_entitlements"}
        or type(source["schema_version"]) is not int
        or source["schema_version"] != 1
        or source["scope"] not in ("synthetic", "real")
    ):
        raise ValueError("Opening account requires schema_version 1, real/synthetic scope, date and cash evidence.")
    symbols = set(stock_pool_lots(pool))
    if source["scope"] == "real" and asset_class(pool) != ETF:
        raise ValueError("Real opening account scope requires a cn_etf stock pool.")
    start = _session(source["start_date"], "start_date")
    return {
        "kind": _KIND,
        "schema_version": 1,
        "scope": source["scope"],
        "stock_pool": pool,
        "start_date": start,
        "cash": _number(source["cash"], "cash"),
        "cash_evidence": _evidence(source["cash_evidence"], "cash"),
        "lots": _lots(source.get("lots", []), symbols, start),
        "record_entitlements": _record_entitlements(source.get("record_entitlements", []), symbols, start),
    }


def verify_opening_account(account: object, account_id: str) -> dict[str, Any]:
    """Verify an opening account document against an independently supplied ID."""
    if not isinstance(account, dict):
        raise ValueError("Opening account is not an object.")
    body = {key: value for key, value in account.items() if key != "opening_account_id"}
    if (
        body.get("kind") != _KIND
        or account.get("opening_account_id") != account_id
        or canonical_hash(body) != account_id
    ):
        raise ValueError("Opening account failed its content-address check.")
    source = {
        key: body.get(key) for key in ("schema_version", "scope", "start_date", "cash", "cash_evidence")
    }
    if not isinstance(body.get("lots"), list) or not all(isinstance(lot, dict) for lot in body["lots"]):
        raise ValueError("Invalid frozen opening lots.")
    source["lots"] = [
        {key: value for key, value in lot.items() if key not in {"status", "pending_fields"}}
        for lot in body["lots"]
    ]
    source["record_entitlements"] = body.get("record_entitlements")
    if _account_body(source, body.get("stock_pool")) != body:
        raise ValueError("Opening account has inconsistent frozen fields.")
    return account


def _location(store: Path, account_id: str) -> Path:
    if not isinstance(account_id, str) or not re.fullmatch(r"[a-f0-9]{64}", account_id):
        raise ValueError("Invalid opening account ID.")
    return store / "opening-accounts" / f"{account_id}.json"


def freeze_opening_account(
    store: Path, snapshot_store: Path, snapshot_id: str, source: object,
) -> dict[str, Any]:
    """Freeze opening balances bound to the exact sealed stock pool (metadata only)."""
    metadata = manifest(snapshot_store, snapshot_id)
    body = _account_body(source, metadata.get("stock_pool"))
    if body["scope"] != metadata["data_kind"]:
        raise ValueError("Opening account scope must match the sealed snapshot data_kind.")
    account_id = canonical_hash(body)
    account = {**body, "opening_account_id": account_id}
    path = _location(evaluation_store(store), account_id)
    return verify_opening_account(write_trusted_record_once(path, account), account_id)


def load_opening_account(store: Path, account_id: str) -> dict[str, Any]:
    """Read and verify a frozen opening account without reading any market data."""
    path = _location(evaluation_store(store, read_only=True), account_id)
    with path.open(encoding="utf-8") as file:
        return verify_opening_account(json.load(file), account_id)


def opening_stock_balances(account: dict[str, Any]) -> tuple[dict[str, float], dict[str, list[dict]]]:
    """Make independent opening position and lot balances from a verified document."""
    lots: dict[str, list[dict]] = {symbol: [] for symbol in stock_pool_lots(account["stock_pool"])}
    for lot in account["lots"]:
        lots[lot["symbol"]].append({
            key: list(value) if key == "pending_fields" else value
            for key, value in lot.items() if key != "symbol"
        })
    return {symbol: math.fsum(lot["quantity"] for lot in rows) for symbol, rows in lots.items()}, lots


def opening_record_lots(account: dict[str, Any], opening_lots: dict[str, list[dict]]) -> dict:
    """Use dated opening lots only where they reconcile independent record-date proof."""
    records: dict[str, dict] = {}
    for record in account["record_entitlements"]:
        day, symbol = record["record_date"], record["symbol"]
        lots = [lot for lot in opening_lots[symbol]
                if lot["acquired_on"] is not None and lot["acquired_on"] <= day]
        if sum(lot["quantity"] for lot in lots) == record["quantity"]:
            records.setdefault(day, {})[symbol] = lots
    return records
