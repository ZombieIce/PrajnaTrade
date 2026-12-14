"""Native snapshot validation shared by operator publication and historical selection."""

import json
import re

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import session, text
from prajna_core.data.calendar_preview import unique_sample_keys
from prajna_core.data.daily_package import check_source_license, package_instant, require_columns
from prajna_core.data.field_diagnostics import plausible_field
from prajna_core.data.market_versions import membership_source

INDEX_SIZE = {"hs300": 300, "sz50": 50, "zz500": 500}
_CLOCKS = {"query_date", "update_date", "effective_date", "available_at"}


def main_board_code(symbol):
    # Preserve STAR and ChiNext names in the denominator, never add them to the trading scope.
    if not isinstance(symbol, str) or not re.fullmatch("[0-9]{6}", symbol):
        raise ValueError("Expected six-digit stock code")
    if symbol.startswith(("688", "689", "300", "301")):
        return False
    legacy_v1.stock_code("SSE" if symbol.startswith("6") else "SZSE", symbol)
    return True


def _check_row(row, collected):
    fields = _CLOCKS | {"series", "members"}
    if isinstance(row, dict) and row.get("series") == "industry":
        fields.update({"taxonomy", "taxonomy_version"})
    require_columns(row, fields, "snapshot")
    series = text(row["series"], "series")
    if series not in (*INDEX_SIZE, "industry"):
        raise ValueError("Unknown membership series")
    query = session(row["query_date"], "query_date")
    if not session(row["update_date"], "update_date") <= query <= collected.date().isoformat():
        raise ValueError("Expected update_date <= query_date <= collection date")
    if row["effective_date"] is not None:
        session(row["effective_date"], "effective_date")
    available = row["available_at"]
    if available is not None:
        if isinstance(available, str) and len(available) == 10:
            late = session(available, "available_at") > collected.date().isoformat()
        else:
            late = package_instant(available, "available_at") > collected
        if late:
            raise ValueError("Availability later than collection")
    if series == "industry":
        _check_industry(row)
    else:
        _check_index(series, row["members"])
    return series, query


def _check_industry(row):
    text(row["taxonomy"], "taxonomy")
    if row["taxonomy_version"] is not None:
        text(row["taxonomy_version"], "taxonomy_version")
    members = row["members"]
    if not isinstance(members, dict) or not members:
        raise ValueError("Expected nonempty industry map")
    for symbol, industry in members.items():
        main_board_code(symbol)
        if not plausible_field("industry", industry, symbol):
            raise ValueError("Expected a reported industry; omit missing names")


def _check_index(series, members):
    if not isinstance(members, list) or not members:
        raise ValueError("Expected index roster")
    for symbol in members:
        main_board_code(symbol)
        if series == "sz50" and not symbol.startswith("6"):
            raise ValueError("Expected Shanghai stock for sz50")
    if len(set(members)) != len(members) or len(members) > INDEX_SIZE[series]:
        raise ValueError("Duplicate or oversized index roster")


def decode_snapshots(raw):
    history = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_sample_keys)
    require_columns(history, {"schema", "data_kind", "license", "source", "collected_at", "snapshots"}, "history")
    if history["schema"] != "cn-membership-v1" or history["data_kind"] not in ("synthetic", "real", "replay"):
        raise ValueError("Expected cn-membership-v1 with declared data kind")
    check_source_license(history)
    collected = package_instant(history["collected_at"], "collected_at")
    rows = history["snapshots"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected nonempty snapshots")
    rows.sort(key=lambda row: _check_row(row, collected))
    for prior, row in zip(rows, rows[1:], strict=False):
        if prior["series"] != row["series"]:
            continue
        if prior["query_date"] == row["query_date"]:
            raise ValueError("Duplicate series and query date")
        if prior["update_date"] > row["update_date"]:
            raise ValueError("Regressing update_date")
    return history


def load_snapshots(data_root, snapshot_id, data_kind):
    """Trusted bind only. Keep all unselected dates and identities out of research projections."""
    history = decode_snapshots(membership_source(data_root, snapshot_id))
    if history["data_kind"] != data_kind:
        raise ValueError("Snapshot and directory data kinds differ")
    return history
