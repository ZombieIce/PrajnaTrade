"""Operator-owned, content-addressed daily read lists, not Discovery credentials."""

from pathlib import Path

from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest
from prajna_core.data.daily_package import daily_units, package_instant
from prajna_core.data.market_versions import archive_build, load_build, read_market_version


def _names(values, name):
    if (not isinstance(values, (list, tuple)) or not values or any(type(v) is not str for v in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"Expected distinct {name}")
    return sorted(values)


_FIELDS = {
    kind: daily_units({kind}).keys() - {"calendar", "security"} - ({"st"} if kind == "etf" else set())
    for kind in ("etf", "stock")
}


def daily_fields(kind: str, fields) -> set[str]:
    """Applicable field names (stock and ETF units are deliberately distinct)."""
    return _FIELDS[kind].intersection(fields)


def _columns(fields, *, verify_only=False):
    columns = {"calendar": None, "securities": None}
    status = {"st", "suspended"}
    for table, names in (("daily", set(fields) - status), ("status", set(fields) & status)):
        if names:
            values = sorted({name.removeprefix("etf_") for name in names})
            columns[table] = [] if verify_only else ["date", "symbol", "available_at", *values]
    return columns


def build_daily(data_root: Path, version_id: str, *, symbols, fields, start, end, as_of) -> dict:
    """A fixed universe; no listing, common coverage or split inferred from quotes."""
    interval = DateRange(start, end)
    cutoff = package_instant(as_of, "as_of")
    symbols = _names(symbols, "symbols")
    fields = _names(fields, "fields")
    if not set(fields) <= _FIELDS["etf"] | _FIELDS["stock"]:
        raise ValueError("Unknown daily field")
    version, rows = read_market_version(
        data_root, version_id, interval=interval, symbols=symbols, columns=_columns(fields, verify_only=True),
    )
    if start < version["interval"]["start"] or end > version["interval"]["end"]:
        raise ValueError("Interval outside market version")
    securities = rows["securities"]
    if len(securities) != len(symbols):
        raise ValueError("Unknown security in daily Build")
    kinds = {item["security_type"] for item in securities}
    if not set(fields) <= set().union(*(_FIELDS[kind] for kind in kinds)):
        raise ValueError("Unknown or incompatible daily field")
    definition = {"type": "fixed", "symbols": symbols}
    manifest = {
        "schema": "cn-daily-build-v1", "scope": "daily_build", "data_kind": version["data_kind"],
        "version_id": version_id, "price_basis": version["price_basis"], "quality": "unassessed",
        "frequency": version["frequency"], "timezone": version["timezone"],
        "interval": interval.to_json(), "as_of": cutoff.isoformat(),
        "universe": definition, "universe_id": digest(definition),
        "membership_id": digest(symbols), "security_id": digest(securities),
        "calendar_id": digest([row for row in rows["calendar"] if start <= row["date"] <= end]),
        "fields": fields, "units": {field: version["units"][field] for field in fields},
        "formal_validation_eligible": False,
    }
    return {**manifest, "build_id": archive_build(data_root, manifest), "status": "recorded"}


def read_build_manifest(data_root: Path, build_id: str) -> dict:
    """Trusted metadata only. The Build digest is not a grant to a research process."""
    return load_build(data_root, build_id)


def _project(rows, symbols, fields, interval, cutoff):
    securities = {item["symbol"]: item for item in rows["securities"]}
    if set(securities) != set(symbols):
        raise ValueError("Daily Build security identity mismatch")
    # Calendar and static identities are implicit dimensions, never a route to
    # future listing/delisting events or the rest of the securities directory.
    result = {
        "calendar": [row for row in rows["calendar"] if interval.start <= row["date"] <= interval.end],
        "securities": [{key: item[key] for key in ("symbol", "exchange", "board", "security_type")}
                       for item in securities.values()],
    }
    for table in ("daily", "status"):
        result[table] = []
        for row in rows[table]:
            item = securities.get(row["symbol"])
            if not item or package_instant(row["available_at"], "available_at") > cutoff:
                continue
            allowed = _FIELDS[item["security_type"]]
            values = {field: row[field.removeprefix("etf_")] for field in fields
                      if field in allowed and field.removeprefix("etf_") in row}
            if values:
                result[table].append({**values, **{key: row[key] for key in ("symbol", "date", "available_at")}})
    return result


def daily_selection(manifest: dict, *, symbols=None, fields=None, start=None, end=None, as_of=None) -> dict:
    """Normalize a grant against a checked Build before opening any market partitions."""
    allowed = manifest["universe"]["symbols"]
    bounds = manifest["interval"]
    symbols = allowed if symbols is None else _names(symbols, "symbols")
    fields = manifest["fields"] if fields is None else _names(fields, "fields")
    interval = DateRange(bounds["start"] if start is None else start, bounds["end"] if end is None else end)
    ceiling = package_instant(manifest["as_of"], "as_of")
    cutoff = ceiling if as_of is None else package_instant(as_of, "as_of")
    if (not set(symbols) <= set(allowed) or not set(fields) <= set(manifest["fields"])
            or interval.start < bounds["start"] or interval.end > bounds["end"] or cutoff > ceiling):
        raise ValueError("Selection outside daily Build")
    return {"symbols": symbols, "fields": fields, **interval.to_json(), "as_of": cutoff.isoformat()}


def verify_daily_selection(data_root: Path, build_id: str, selection: dict) -> None:
    """Check pinned bytes on cache hits without decoding a protected session."""
    manifest = read_build_manifest(data_root, build_id)
    if daily_selection(manifest, **selection) != selection:
        raise ValueError("Noncanonical daily selection")
    read_market_version(
        data_root, manifest["version_id"], interval=DateRange(selection["start"], selection["end"]),
        columns={table: [] for table in _columns(selection["fields"])},
    )


def read_daily_build(data_root: Path, build_id: str, *, symbols=None, fields=None, start=None, end=None,
                     as_of=None) -> dict:
    """Verify a pinned operator selection, allowing only narrower reads."""
    manifest = read_build_manifest(data_root, build_id)
    selected = daily_selection(manifest, symbols=symbols, fields=fields, start=start, end=end, as_of=as_of)
    interval = DateRange(selected["start"], selected["end"])
    cutoff = package_instant(selected["as_of"], "as_of")
    symbols, fields = selected["symbols"], selected["fields"]
    _, rows = read_market_version(
        data_root, manifest["version_id"], interval=interval, symbols=symbols, columns=_columns(fields),
    )
    return {
        "scope": "daily_build_read", "data_kind": manifest["data_kind"], "status": "completed",
        "price_basis": manifest["price_basis"], "quality": manifest["quality"],
        "interval": interval.to_json(), "as_of": cutoff.isoformat(),
        "units": {field: manifest["units"][field] for field in fields},
        "rows": _project(rows, symbols, fields, interval, cutoff),
    }
