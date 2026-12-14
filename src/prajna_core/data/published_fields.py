"""Project verified, pinned operator versions into field diagnostics. Never acquire or publish."""

from pathlib import Path

from prajna_core.contracts.data import DateRange
from prajna_core.data.daily_builds import daily_columns, daily_fields
from prajna_core.data.daily_package import check_source_license
from prajna_core.data.field_catalog import catalog
from prajna_core.data.field_diagnostics import assess_fields
from prajna_core.data.market_versions import (
    field_clock,
    read_field_version,
    read_market_version,
    read_version_manifest,
    source_assurance,
)


def _daily(rows, securities):
    for table in ("daily", "status"):
        for row in rows[table]:
            for key, evidence in securities[row["symbol"]]["fields"].items():
                raw = key.removeprefix("etf_")
                value = row.get(raw)
                if value is None:
                    continue
                stamp, received = field_clock(row, raw)
                evidence["observations"][row["date"]] = {
                    # Sign check only. No rounding of source evidence or market values in reports.
                    "value": float(value) if isinstance(value, str) else value,
                    "available_at": stamp, "correction_received_at": received,
                }


def _reported(rows, securities):
    for row in rows["observations"]:
        field = securities[row["symbol"]]["fields"].get(row["field"])
        if field is None:
            continue
        value = row["value"]
        if field["unit"] in {"CNY", "CNY/share", "CNY/unit", "ratio"}:
            value = float(value)
        field["observations"][row["date"]] = {"value": value, "available_at": row["available_at"]}


def diagnose_published(root: Path, version: str, names, package, symbols, purpose, start, end) -> dict:
    if not symbols or len(symbols) != len(set(symbols)):
        raise ValueError("Select distinct --symbols in the pinned version")
    report = catalog(names, package)
    interval = None if start is None and end is None else DateRange(start, end)
    manifest = read_version_manifest(root, version)
    check_source_license(manifest)
    selected = report["fields"].keys() & manifest["units"].keys()
    daily = manifest["schema"] == "cn-daily-v1"
    if daily:
        columns = daily_columns(selected - {"calendar", "security"})
        _, rows = read_market_version(
            root, version, interval=interval, symbols=symbols, columns=columns, with_clocks=True, use_threads=False,
        )
    else:
        _, rows = read_field_version(root, version, interval=interval, symbols=symbols, dimensions_only=not selected)

    publication = {key: manifest[key] for key in (
        "schema", "package_sha256", "source", "license", "price_basis", "collected_at",
        "units", "pack", "convention", "source_sha256s", "parent_version",
    ) if key in manifest}
    publication["source_assurance"] = source_assurance(manifest)
    report.update(status="completed", version_id=version, publication=publication, quality_scope="field_evidence_only")
    securities = {item["symbol"]: {**item, "fields": {}} for item in rows["securities"]}
    for item in securities.values():
        applicable = daily_fields(item["security_type"], selected) if daily else selected
        for key in applicable | (selected & {"calendar", "security"}):
            item["fields"][key] = {
                "unit": manifest["units"][key], "source": manifest["source"], "observations": {},
            }
        # No per-day clock accompanies these dimensions. The snapshot only
        # establishes their availability at collection, never at an earlier open.
        for key in selected & {"calendar", "security"}:
            value = True if key == "calendar" else item["symbol"]
            item["fields"][key]["observations"] = {
                r["date"]: {"value": value, "available_at": manifest["collected_at"]}
                for r in rows["calendar"] if item["exchange"] in r["open_exchanges"]
                and (not interval or interval.start <= r["date"] <= interval.end)
            }
    if daily:
        _daily(rows, securities)
    else:
        _reported(rows, securities)
    data = {
        "data_kind": manifest["data_kind"], "as_of": manifest["collected_at"],
        "calendar": {row["date"]: row["open_exchanges"] for row in rows["calendar"]},
        "securities": securities,
    }
    return assess_fields(data, report, symbols, purpose, interval)


def diagnose_events(root, version, names, package, symbols, purpose, start, end):
    """Presence on the literal effective session only; no as-of joins or revision selection."""
    from prajna_core.data.share_publication import read_share_publication

    if not symbols or len(symbols) != len(set(symbols)):
        raise ValueError("Select distinct --symbols in the pinned directory")
    pin, packet = read_share_publication(root, version)
    interval = None if start is None and end is None else DateRange(start, end)
    report = catalog(names, package or "universe")
    _, rows = read_market_version(
        root, pin["directory_version"], symbols=symbols, columns={"calendar": None, "securities": None},
        use_threads=False,
    )
    selected = report["fields"].keys() & pin["units"].keys()
    securities = {
        r["symbol"]: {
            **r, "fields": {
                k: {"unit": pin["units"][k], "observations": {}, "source": pin["source"]} for k in selected
            },
        } for r in rows["securities"] if r["security_type"] == "stock" and r["board"] == "main"
    }
    for event in packet["events"]:
        if event["version"] != 1 or event["symbol"] not in securities or event["field"] not in selected:
            continue
        observations = securities[event["symbol"]]["fields"][event["field"]]["observations"]
        observations[event["effective"]] = {"value": event["value"], "available_at": pin["collected_at"]}
    data = {
        "data_kind": pin["data_kind"], "as_of": pin["collected_at"], "securities": securities,
        "calendar": {r["date"]: r["open_exchanges"] for r in rows["calendar"]},
    }
    report.update(
        status="completed", event_version=version, quality_scope="original_event_evidence_only",
        decision_ready=False, publication={**pin, "price_basis": "original_share_event"},
    )
    return assess_fields(data, report, symbols, purpose, interval)
