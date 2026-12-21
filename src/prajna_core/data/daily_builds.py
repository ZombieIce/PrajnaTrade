"""Operator-owned, content-addressed daily read lists, not Discovery credentials."""

from argparse import Namespace
from pathlib import Path

from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.acquisition import acquire_daily, plan_archive_permission
from prajna_core.data.daily_package import check_publication_origin, daily_units, package_instant
from prajna_core.data.market_versions import (
    ETF_BUILD_SCHEMA,
    ETF_DATASET_BUILD_SCHEMA,
    ETF_RESEARCH_BUILD_SCHEMA,
    acquired_version_id,
    archive_build,
    field_clock,
    load_build,
    market_lake,
    read_daily_version_header,
    read_market_version,
    reject_etf_precision_outside_history,
)
from prajna_core.data.native_cycle_guard import (
    CycleProtectionError,
    dedicated_personal_dataset_lake,
    guard_personal_dataset_dates,
)
from prajna_core.market.pit import observed_signal_cutoff


class DailyBuildScopeError(ValueError):
    """An operation or selection falls outside the pinned Build authority."""


def _names(values, name):
    if (not isinstance(values, (list, tuple)) or not values or any(type(v) is not str for v in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"Expected distinct {name}")
    return sorted(values)


_FIELDS = {
    kind: daily_units({kind}, historical=kind == "stock").keys() - {"calendar", "security"} - ({"st"} if kind == "etf" else set())
    for kind in ("etf", "stock")
}


def daily_fields(kind: str, fields) -> set[str]:
    """Applicable field names (stock and ETF units are deliberately distinct)."""
    return _FIELDS[kind].intersection(fields)


def daily_columns(fields, *, verify_only=False):
    """Map selected daily fields to raw columns, keeping identity and calendar dimensions."""
    columns = {"calendar": None, "securities": None}
    status = {"st", "suspended", "delisting_period"}
    for table, names in (("daily", set(fields) - status), ("status", set(fields) & status)):
        if names:
            values = sorted({name.removeprefix("etf_") for name in names})
            columns[table] = [] if verify_only else ["date", "symbol", "available_at", *values]
    return columns


def _check_single_version(data_root, version_id):
    """Validate every native pin before reading it, regardless of claimed profile."""
    if dedicated_personal_dataset_lake(data_root):
        raise DailyBuildScopeError("Selection outside daily Build")
    meta = read_daily_version_header(data_root, version_id)
    try:
        guard_personal_dataset_dates(market_lake(data_root), **meta["interval"])
    except CycleProtectionError:
        raise DailyBuildScopeError("Selection outside daily Build") from None
    reject_etf_precision_outside_history(meta)
    if "acquisition" not in meta:
        return
    try:
        binding = meta["acquisition"]
        plan = binding["plan"]
        # Never branch on an unverified asset/profile to skip authorization.
        asset = "etf" if meta["units"] == daily_units({"etf"}) else "stock"
        if plan["profile"] not in ("minimal", "standard", "full"):
            raise ValueError("Unknown native acquisition profile")
        report = acquire_daily(None, Namespace(
            mode="preview", asset=asset, profile=plan["profile"], **DateRange(**meta["interval"]).to_json(),
            market=None if asset == "etf" else "cn_main_board",
            symbols=[code[3:] for code in plan["codes"]] if asset == "etf" else None,
            synthetic_sha256=plan["fixture_sha256"], synthetic_sdk=None,
            archive_reference=None, confirm_private_archive=None,
        ))
        check_publication_origin(meta, report["data_kind"])
        grant = plan_archive_permission(report, Namespace(
            mode="offline", archive_reference=meta["license"]["reference"], confirm_private_archive=binding["plan_id"],
        ))
        request = digest({"plan": report["plan"], "license": grant})
        capture = sha256_text(binding["capture_sha256"], "capture")
        package = sha256_text(meta["package_sha256"], "package")
        if (digest(meta) != version_id or digest(plan) != binding["plan_id"] or meta["license"] != grant
                or any(meta[k] != plan[k] for k in ("source", "data_kind", "price_basis", "units", "frequency", "timezone"))
                or capture == package or meta["source_sha256s"] != sorted([capture, package])
                or (meta["data_kind"] == "synthetic" and capture != plan["fixture_sha256"])
                or request != binding["request_id"] or acquired_version_id(data_root, request) != version_id):
            raise ValueError("Restore the original daily acquisition binding")
    except (KeyError, TypeError, AttributeError, IndexError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid daily acquisition") from exc


def build_daily(data_root: Path, version_id: str, *, symbols, fields, start, end, as_of) -> dict:
    """A fixed universe; no listing, common coverage or split inferred from quotes."""
    interval = DateRange(start, end)
    cutoff = package_instant(as_of, "as_of")
    symbols = _names(symbols, "symbols")
    fields = _names(fields, "fields")
    if not set(fields) <= _FIELDS["etf"] | _FIELDS["stock"]:
        raise ValueError("Unknown daily field")
    _check_single_version(data_root, version_id)
    version, rows = read_market_version(
        data_root, version_id, interval=interval, symbols=symbols, columns=daily_columns(fields, verify_only=True),
    )
    if start < version["interval"]["start"] or end > version["interval"]["end"]:
        raise ValueError("Interval outside market version")
    securities = rows["securities"]
    if len(securities) != len(symbols):
        raise ValueError("Unknown security in daily Build")
    kinds = {item["security_type"] for item in securities}
    if not set(fields) <= version["units"].keys() or not set(fields) <= set().union(*(_FIELDS[kind] for kind in kinds)):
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


def project_daily_rows(rows, symbols, fields, interval, cutoff, signal_clock):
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
            if not item:
                continue
            allowed = _FIELDS[item["security_type"]]
            limit = min(cutoff, observed_signal_cutoff(row["date"], signal_clock)) if signal_clock else cutoff
            values, stamps = {}, {}
            for field in fields:
                key = field.removeprefix("etf_")
                if field not in allowed or key not in row:
                    continue
                stamp, received = field_clock(row, key)
                when = package_instant(stamp, "available_at")
                if when > limit or (signal_clock and received and package_instant(received, "collected_at") > limit):
                    continue
                values[field] = row[key]
                stamps[field] = (when, stamp)
            if values:
                # Keep one symbol-session row. Its clock covers exactly the
                # retained fields; a narrower read recomputes that clock.
                values["available_at"] = max(stamps.values())[1]
                if len(set(stamps.values())) > 1:
                    values["field_available_at"] = {k: v[1] for k, v in stamps.items()}
                result[table].append({**values, "symbol": row["symbol"], "date": row["date"]})
    return result


def daily_selection(manifest: dict, *, symbols=None, fields=None, start=None, end=None, as_of=None) -> dict:
    """Normalize a grant against a checked Build before opening any market partitions."""
    if manifest.get("schema") in (ETF_BUILD_SCHEMA, ETF_RESEARCH_BUILD_SCHEMA, ETF_DATASET_BUILD_SCHEMA):
        raise DailyBuildScopeError("ETF handoff Builds require current operator authority")
    allowed = manifest["universe"]["symbols"]
    bounds = manifest["interval"]
    symbols = allowed if symbols is None else _names(symbols, "symbols")
    fields = manifest["fields"] if fields is None else _names(fields, "fields")
    interval = DateRange(bounds["start"] if start is None else start, bounds["end"] if end is None else end)
    ceiling = package_instant(manifest["as_of"], "as_of")
    cutoff = ceiling if as_of is None else package_instant(as_of, "as_of")
    if (not set(symbols) <= set(allowed) or not set(fields) <= set(manifest["fields"])
            or interval.start < bounds["start"] or interval.end > bounds["end"] or cutoff > ceiling):
        raise DailyBuildScopeError("Selection outside daily Build")
    return {"symbols": symbols, "fields": fields, **interval.to_json(), "as_of": cutoff.isoformat()}


def verify_daily_selection(data_root: Path, build_id: str, selection: dict) -> None:
    """Check pinned bytes on cache hits without decoding a protected session."""
    manifest = read_build_manifest(data_root, build_id)
    if daily_selection(manifest, **selection) != selection:
        raise ValueError("Noncanonical daily selection")
    _check_single_version(data_root, manifest["version_id"])
    read_market_version(
        data_root, manifest["version_id"], interval=DateRange(selection["start"], selection["end"]),
        columns={table: [] for table in daily_columns(selection["fields"])},
    )


def read_daily_build(data_root: Path, build_id: str, *, symbols=None, fields=None, start=None, end=None,
                     as_of=None, signal_clock=None, use_threads: bool = True) -> dict:
    """Verify a pinned operator selection, allowing only narrower reads."""
    manifest = read_build_manifest(data_root, build_id)
    selected = daily_selection(manifest, symbols=symbols, fields=fields, start=start, end=end, as_of=as_of)
    interval = DateRange(selected["start"], selected["end"])
    cutoff = package_instant(selected["as_of"], "as_of")
    symbols, fields = selected["symbols"], selected["fields"]
    _check_single_version(data_root, manifest["version_id"])
    _, rows = read_market_version(
        data_root, manifest["version_id"], interval=interval, symbols=symbols, columns=daily_columns(fields),
        with_clocks=True, use_threads=use_threads,
    )
    return {
        "scope": "daily_build_read", "data_kind": manifest["data_kind"], "status": "completed",
        "price_basis": manifest["price_basis"], "quality": manifest["quality"],
        "interval": interval.to_json(), "as_of": cutoff.isoformat(),
        "units": {field: manifest["units"][field] for field in fields},
        "rows": project_daily_rows(rows, symbols, fields, interval, cutoff, signal_clock),
    }
