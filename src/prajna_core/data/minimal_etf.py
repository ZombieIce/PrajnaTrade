"""Selected ETF coverage from one verified input; no network or quote-union calendar."""

from pathlib import Path

from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.daily_package import transient_daily_rows
from prajna_core.data.market_versions import import_daily, read_market_version, source_assurance


def _coverage(item: dict, calendar_start: str, sessions: list[str], volume: dict, suspended: list[str]) -> dict:
    listing, end = item["listing"], item["delisting"]
    expected = [day for day in sessions if listing <= day and (end is None or day < end)]
    settled = [day for day in expected if day in volume]
    return {
        "calendar_starts_after_listing": calendar_start > listing,
        "exchange": item["exchange"], "listing": listing, "delisting": end,
        "latest_settled_session": sessions[-1] if sessions else None,
        "first_quote": min(volume, default=None), "last_quote": max(volume, default=None),
        "first_settled_quote": settled[0] if settled else None,
        "last_settled_quote": settled[-1] if settled else None,
        "missing_dates": [day for day in expected if day not in volume],
        "zero_volume_dates": [day for day, value in volume.items() if value == 0],
        "suspended_dates": suspended,
    }


def minimal_etf(data_root: Path, symbols: list[str], path: Path | None,
                expected_sha256: str | None, version_id: str | None, *,
                source: str | None = None, license_reference: str | None = None,
                expected_data_kind: str | None = None) -> dict:
    """Inspect the selected ETFs on their own exchange calendars as of collection."""
    requested = frozenset(symbols)
    if not requested or len(requested) != len(symbols):
        raise ValueError("Expected distinct ETF symbols")
    if path is not None:
        if expected_sha256 is None or version_id is not None:
            raise ValueError("Provide --file with --sha256 or one --version")
        imported = import_daily(data_root, path, expected_sha256, etf_symbols=requested,
                                source=source, license_reference=license_reference, expected_data_kind=expected_data_kind)
        if imported["status"] == "error":
            return imported
        version_id = imported["version_id"]
    elif source is not None or license_reference is not None or expected_data_kind is not None:
        raise ValueError("Use --source, --license-reference and --expect-data-kind only with --file")
    elif version_id is None or expected_sha256 is not None:
        raise ValueError("Provide --file with --sha256 or one --version")
    # A short-lived CLI can hang in Arrow pool shutdown after printing its report.
    manifest, rows = read_market_version(
        data_root, version_id, symbols=symbols, use_threads=False,
        columns={"calendar": None, "securities": None, "daily": ["date", "symbol", "volume"],
                 "status": ["date", "symbol", "suspended"]},
    )
    result = summarize_etfs(symbols, manifest["interval"]["start"], manifest["collected_at"], rows)
    return {
        **{k: manifest[k] for k in ("data_kind", "source", "license", "package_sha256", "interval",
                                    "collected_at", "price_basis", "units")},
        "scope": "minimal_etf", "status": "recorded", "formal_validation_eligible": False,
        "version_id": version_id, "securities": result, "source_assurance": source_assurance(manifest),
    }


def transient_etf_gaps(candidate: dict) -> dict:
    """Display coverage only, never raw values, listing records or an archival identity."""
    report = summarize_etfs(
        candidate["securities"], min(candidate["calendar"]), candidate["collected_at"],
        transient_daily_rows(candidate),
    )
    fields = ("first_quote", "last_quote", "missing_dates", "zero_volume_dates", "suspended_dates")
    return {symbol: {k: item[k] for k in fields} for symbol, item in report.items()}


def summarize_etfs(symbols, calendar_start, collected_at, rows):
    _, bound = settlement_bound(collected_at)
    funds = {s["symbol"]: s for s in rows["securities"] if s["security_type"] == "etf"}
    if missing := set(symbols) - funds.keys():
        raise ValueError(f"ETFs not in pinned version: {', '.join(sorted(missing))}")
    volumes = {s: {} for s in symbols}
    suspended = {s: [] for s in symbols}
    for row in rows["daily"]:
        if row["symbol"] in volumes:
            volumes[row["symbol"]][row["date"]] = row["volume"]
    for row in rows["status"]:
        if row["symbol"] in suspended and row["suspended"] is True:
            suspended[row["symbol"]].append(row["date"])
    result = {}
    for symbol in symbols:
        item = funds[symbol]
        sessions = [r["date"] for r in rows["calendar"]
                    if item["exchange"] in r["open_exchanges"] and r["date"] <= bound]
        result[symbol] = _coverage(
            item, calendar_start, sessions, volumes[symbol], suspended[symbol],
        )
    return result
