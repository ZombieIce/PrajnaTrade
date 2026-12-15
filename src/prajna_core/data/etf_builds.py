"""Private operator review lists over exact authorized Minimal ETF handoffs."""

from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_builds import (
    daily_columns,
    daily_fields,
    daily_selection,
    project_daily_rows,
    read_build_manifest,
)
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_build_refs import etf_build_manifest, etf_shard_headers
from prajna_core.data.etf_handoff import read_etf_handoff
from prajna_core.data.field_catalog import FIELDS
from prajna_core.data.market_versions import (
    ETF_BUILD_SCHEMA,
    archive_build,
    read_market_version,
    read_pack_receipt,
)
from prajna_core.data.standard_selection import selected_etf_symbols


def _authority(args):
    if args.purpose != "review" or args.expect_data_kind not in ("real", "synthetic") or not args.archive_reference:
        raise ValueError("Current private review authority required")
    fields = args.grant_fields
    if (not fields or len(daily_fields("etf", fields)) != len(fields)
            or any(args.purpose not in FIELDS[field].uses for field in fields)):
        raise ValueError("Expected authorized ETF observation fields")
    return {"universe": {"symbols": selected_etf_symbols(args.grant_symbols)}, "fields": sorted(fields),
            "interval": DateRange(args.grant_start, args.grant_end).to_json(),
            "as_of": package_instant(args.grant_as_of, "grant-as-of").isoformat()}


def _read_rows(root, receipt, selected):
    interval = DateRange(selected["start"], selected["end"])
    symbols, fields = selected["symbols"], selected["fields"]
    calendar, securities = {}, {}
    rows = {"daily": [], "status": []}
    for shard in receipt["shards"]:
        overlap = sorted(set(symbols).intersection(shard["securities"]))
        if not overlap or shard["interval"]["end"] < interval.start or shard["interval"]["start"] > interval.end:
            continue
        _, records = read_market_version(
            root, shard["version_id"], interval=interval, columns=daily_columns(fields),
            symbols=overlap, with_clocks=True, use_threads=False,
        )
        calendar.update({r["date"]: r for r in records["calendar"]})
        securities.update({r["symbol"]: r for r in records["securities"]})
        for table in rows:
            rows[table].extend(records[table])
    for values in rows.values():
        values.sort(key=lambda row: (row["date"], row["symbol"]))
    rows.update(calendar=[calendar[k] for k in sorted(calendar)], securities=[securities[k] for k in symbols])
    return project_daily_rows(rows, symbols, fields, interval, package_instant(selected["as_of"], "as_of"), None)


def _check_receipts(root, stored, grant, selected, args):
    # Do not rely on a handoff's own description of its collection times.
    # Check every pinned native header before #355 opens any evidence.
    plan = stored["plan"]
    if (stored["data_kind"] != args.expect_data_kind or plan["data_kind"] != args.expect_data_kind
            or plan["archive_reference"] != args.archive_reference or plan["interval"] != grant["interval"]
            or plan["etf_symbols"] != grant["universe"]["symbols"]):
        raise ValueError("Expected a recorded ETF input handoff")
    ceiling = package_instant(grant["as_of"], "grant-as-of")
    cutoff = package_instant(selected["as_of"], "as-of")
    for meta, symbols, received in etf_shard_headers(root, stored):
        interval = meta["interval"]
        overlaps = (interval["start"] <= selected["end"] and selected["start"] <= interval["end"]
                    and set(selected["symbols"]).intersection(symbols))
        if received > ceiling or (overlaps and received > cutoff):
            raise ValueError("Inconsistent or late ETF evidence")


def operate_etf_build(roots, args, selection):
    try:
        return _operate(roots, args, selection)
    except (KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid ETF Build evidence") from exc


def _operate(roots, args, selection):
    grant = _authority(args)
    version = sha256_text(args.etf_handoff_version, "ETF handoff version")
    stored = read_pack_receipt(roots.data, version)
    create = args.command == "build-daily"
    if not create:
        build = read_build_manifest(roots.data, args.build)
        if (build["schema"] != ETF_BUILD_SCHEMA or build["version_id"] != version
                or build["purpose"] != args.purpose or build["data_kind"] != args.expect_data_kind):
            raise ValueError("Wrong ETF Build authority")
        bounds = {key: build[key] for key in ("universe", "fields", "interval", "as_of")}
        frozen = daily_selection(bounds, fields=build["fields"], symbols=build["universe"]["symbols"])
        expected = etf_build_manifest({**stored, "etf_handoff_version": version}, frozen)
        if (digest(expected) != args.build or not set(frozen["symbols"]) <= set(grant["universe"]["symbols"])
                or frozen["start"] < grant["interval"]["start"] or frozen["end"] > grant["interval"]["end"]
                or len(daily_fields("etf", frozen["fields"])) != len(frozen["fields"])):
            raise ValueError("ETF Build does not match the exact handoff")
        selection = daily_selection(bounds, **selection)
    selected = daily_selection(grant, **selection)
    _check_receipts(roots.data, stored, grant, selected, args)
    receipt = read_etf_handoff(roots, version, symbols=grant["universe"]["symbols"], **grant["interval"],
                               archive_reference=args.archive_reference, expected_data_kind=args.expect_data_kind)
    if create:
        manifest = etf_build_manifest(receipt, selected)
        return {**manifest, "build_id": archive_build(roots.data, manifest), "status": "recorded"}
    return {
        "scope": "daily_build_read", "data_kind": build["data_kind"], "status": "completed",
        "price_basis": build["price_basis"], "quality": build["quality"], "purpose": build["purpose"],
        "interval": {"start": selected["start"], "end": selected["end"]}, "as_of": selected["as_of"],
        "units": {field: build["units"][field] for field in selected["fields"]},
        "decision_ready": False, "formal_validation_eligible": False,
        "rows": _read_rows(roots.data, receipt, selected),
    }
