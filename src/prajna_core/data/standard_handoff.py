"""Verify a bounded Standard input handoff, not a research grant or a Build."""

from collections import Counter
from pathlib import Path

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.daily_package import daily_units, package_instant
from prajna_core.data.market_versions import (
    archive_pack_receipt,
    field_clock,
    read_market_version,
    read_pack_receipt,
)
from prajna_core.data.share_publication import read_bound_report_evidence, read_share_publication
from prajna_core.data.standard_selection import read_selected_standard

_SCOPE = "standard_input_handoff_v1"
_KINDS = {"real", "synthetic"}
_PRICE = ("open", "high", "low", "close", "previous_close", "volume", "amount")


def _stock_pins(root, stock):
    saved = read_pack_receipt(root, stock["version"])["plan"]
    if stock["scope"] == "standard_window_history_v1":
        windows = [item["standard_version"] for item in saved["windows"]]
        enclosing_digest = saved["range_directory_sha256"]
    else:
        windows = [stock["version"]]
        enclosing_digest = None
    pins = []
    for window in windows:
        bundle = read_pack_receipt(root, window)["plan"]
        collection_id = bundle["daily_collection"]
        collection = read_pack_receipt(root, collection_id)
        directory_digest = collection["range_directory_sha256"]
        for shard in bundle["shards"]:
            pins.append((collection_id, directory_digest, shard))
    return enclosing_digest or directory_digest, pins


def _latest(row, name, clocks, instants):
    availability, correction = field_clock(row, name)
    stamp = correction or availability
    if stamp not in instants:
        instants[stamp] = package_instant(stamp, name)
    actual = instants[stamp]
    if name not in clocks or actual > clocks[name]:
        clocks[name] = actual


def _audit_daily(root, version_id, kind, gaps):
    meta, rows = read_market_version(root, version_id, with_clocks=True, use_threads=False)
    return audit_daily_rows(meta, rows, version_id, kind, gaps)


def audit_daily_rows(meta, rows, version_id, kind, gaps):
    """Check the verified daily partitions with their field clocks for input handoff."""
    if meta["price_basis"] != "unadjusted" or meta["units"] != daily_units({kind}):
        raise ValueError("Unexpected daily price basis or units")
    fields = _PRICE + (("turnover",) if kind == "stock" else ())
    flags = ("suspended", "st") if kind == "stock" else ("suspended",)
    calendar = {c["date"]: c["open_exchanges"] for c in rows["calendar"]}
    actual = {(r["date"], r["symbol"]): r for r in rows["daily"]}
    statuses = {(r["date"], r["symbol"]): r for r in rows["status"]}
    active = {}
    for member in rows["securities"]:
        days = [
            day for day, markets in calendar.items() if member["exchange"] in markets and member["listing"] <= day
            and (not member["delisting"] or day < member["delisting"])
        ]
        if days:
            active[member["symbol"]] = sorted(days)
    missing, settled_quotes, status_only = Counter(), Counter(), Counter()
    observed, clocks, instants = set(), {}, {}
    _, settled_through = settlement_bound(meta["collected_at"])
    for code, days in active.items():
        for day in days:
            row = actual.get((day, code))
            status = statuses.get((day, code), {})
            for flag in flags:
                if type(status.get(flag)) is not bool:
                    missing[flag] += 1
                else:
                    _latest(status, flag, clocks, instants)
            if row is None:
                if status.get("suspended") is True:
                    status_only[code] += 1
                else:
                    missing["daily"] += 1
                continue
            if day <= settled_through:
                observed.add(day)
                settled_quotes[code] += 1
            for field in fields:
                if row.get(field) is None:
                    missing[field] += 1
                else:
                    _latest(row, field, clocks, instants)
    if missing:
        gaps.append({"code": "missing_daily_fields", "version_id": version_id, "fields": dict(missing)})
    if not observed:
        gaps.append({"code": "no_daily_observations", "version_id": version_id})
    evidence = {
        "version_id": version_id, "interval": meta["interval"], "data_kind": meta["data_kind"],
        "source": meta["source"], "license": meta["license"], "price_basis": meta["price_basis"],
        "collected_at": meta["collected_at"], "units": meta["units"],
        "clock_basis": "actual_receipt_only", "last_evidence_at": {k: v.isoformat() for k, v in clocks.items()},
        "first_observation": min(observed, default=None), "last_observation": max(observed, default=None),
        "status_only_halts": sum(status_only.values()), "identities": len(rows["securities"]),
        "active_identities": len(active),
        "dated_delisting_identities": sum(bool(member["delisting"]) for member in rows["securities"]),
    }
    if kind == "etf":
        funds = {}
        for member in rows["securities"]:
            symbol = member["symbol"]
            counts = {
                "in_scope_sessions": len(active.get(symbol, ())), "settled_quotes": settled_quotes[symbol],
                "status_only_halts": status_only[symbol],
            }
            if not counts["in_scope_sessions"]:
                gaps.append({"code": "etf_no_in_scope_sessions", "version_id": version_id, "symbol": symbol, **counts})
            elif not counts["settled_quotes"]:
                gaps.append({"code": "etf_no_settled_quote", "version_id": version_id, "symbol": symbol, **counts})
            funds[symbol] = counts
        evidence["etf_coverage"] = funds
    return evidence, calendar, active


def _shares(root: Path, shard, active, gaps):
    directory = shard["directory_version"]
    event_info, report_info = shard["events"], shard["report"]
    evidence = {"event_version": None, "report_version": None}
    if event_info is None:
        gaps.append({"code": "missing_original_share_events", "version_id": directory})
    else:
        event_version = event_info["event_version"]
        verified, packet = read_share_publication(root, event_version)
        evidence.update(event_version=event_version, event={
            k: verified[k] for k in ("source", "source_assurance", "license", "collected_at", "approval_id",
                                    "first_effective", "last_effective")
        })
        if verified["directory_version"] != directory:
            raise ValueError("Wrong original share-event directory")
        present = {
            item["symbol"] for item in packet["events"] if item["symbol"] in active and item["field"] == "total_shares"
            and item["basis"] in ("filing", "change") and item["version"] == 1 and item["value"] > 0
            and item["effective"] <= active[item["symbol"]][0]
        }
        if missing := (active.keys() - present):
            gaps.append({"code": "missing_scoped_share_events", "version_id": event_version, "identities": len(missing)})
    if report_info is None:
        gaps.append({"code": "missing_reported_share_reference", "version_id": directory})
    else:
        report_version = report_info["version_id"]
        verified, observations = read_bound_report_evidence(root, report_version)
        evidence.update(report_version=report_version, reported_reference={
            k: verified[k] for k in ("source", "source_assurance", "license", "collected_at", "approval_id",
                                    "first_observation", "available_through", "basis", "decision_input",
                                    "independence_verified")
        })
        if verified["directory_version"] != directory:
            raise ValueError("Wrong reported share-reference directory")
        if event_info is not None:
            distinct = event_info["source"].casefold() != verified["source"].casefold()
            same_grant = event_info["license"] == verified["license"]
            evidence["reported_reference"].update(declared_sources_distinct=distinct, same_declared_grant=same_grant)
            if not distinct:
                gaps.append({"code": "same_declared_share_source", "version_id": directory,
                             "event_version": event_info["event_version"], "report_version": report_version,
                             "same_declared_grant": same_grant})
        present = {
            row["symbol"] for row in observations if row["field"] == "total_shares"
            and row["date"] in active.get(row["symbol"], ()) and row["value"] > 0
        }
        if missing := (active.keys() - present):
            gaps.append({"code": "missing_scoped_report_reference", "version_id": report_version, "identities": len(missing)})
    return evidence


def _compose(roots, reference, expected_kind):
    if not isinstance(expected_kind, str) or expected_kind not in _KINDS:
        raise ValueError("Select expected real or synthetic Standard input kind")
    chosen = read_selected_standard(roots, sha256_text(reference, "Selected Standard reference"), allow_partial=True)
    if chosen["data_kind"] != expected_kind:
        raise ValueError("Selected Standard data kind does not match the requested handoff kind")
    selection = chosen["plan"]
    stock = selection["stock"]
    interval = stock["interval"]
    gaps = []
    if stock["uncovered_intervals"]:
        gaps.append({"code": "stock_uncovered_intervals", "intervals": stock["uncovered_intervals"]})
    if selection["missing_etf_symbols"]:
        gaps.append({"code": "missing_etf_versions", "symbols": selection["missing_etf_symbols"]})
    calendar, shards, prices = {}, [], []
    directory_digest, pins = _stock_pins(roots.data, stock)
    for collection, directory, shard in pins:
        evidence, days, active = _audit_daily(roots.data, shard["directory_version"], "stock", gaps)
        if any(day in calendar for day in days):
            raise ValueError("Overlapping verified Stock calendars")
        calendar.update(days)
        shards.append({**evidence, "collection_id": collection, "directory_sha256": directory,
                       **_shares(roots.data, shard, active, gaps)})
    for item in selection["etf_prices"]:
        version = item["version_id"]
        evidence, days, _ = _audit_daily(roots.data, version, "etf", gaps)
        prices.append(evidence)
        if item["uncovered_intervals"]:
            gaps.append({"code": "etf_uncovered_intervals", "version_id": version,
                         "intervals": item["uncovered_intervals"]})
        if days != {d: markets for d, markets in calendar.items() if item["interval"]["start"] <= d <= item["interval"]["end"]}:
            gaps.append({"code": "inconsistent_stock_etf_calendar", "version_id": version})

    context = {
        "scope": _SCOPE, "data_kind": expected_kind, "requests": 0, "decision_ready": False,
        "historical_coverage_verified": False, "formal_validation_eligible": False, "reliable_start": None,
        "recovery": "Restore exact input bytes or publish separately approved replacements and preview a new selection",
    }
    if gaps:
        return {**context, "status": "partial", "gaps": gaps}
    sessions = sorted(day for day, exchanges in calendar.items() if exchanges)
    plan = {
        "scope": _SCOPE, "data_kind": expected_kind, "selected_standard": reference, "interval": interval,
        "approval_scope": "verified_observation_references_only", "calendar_sha256": digest(calendar),
        "structural_coverage_start": sessions[0], "structural_coverage_end": sessions[-1],
        "open_sessions": len(sessions),
        "range_directory_sha256": directory_digest, "stock_shards": shards,
        "etf_symbols": selection["etf_symbols"], "etf_prices": prices,
    }
    return {**context, "status": "recorded", "plan": plan, "plan_id": digest(plan)}


def read_standard_handoff(roots, version, *, expected_data_kind):
    """Consumer evidence contract. Validate exact dependencies, never project research data."""
    stored = read_pack_receipt(roots.data, sha256_text(version, "Standard handoff version"))
    try:
        if stored["scope"] != _SCOPE:
            raise ValueError("Not a published Standard input handoff")
        expected = _compose(roots, stored["plan"]["selected_standard"], expected_data_kind)
        if expected["status"] != "recorded" or digest(expected) != version:
            raise ValueError("Standard handoff no longer matches the verified evidence")
        return {**expected, "standard_handoff_version": version}
    except (KeyError, AttributeError, TypeError, RecursionError) as exc:
        raise ValueError("Invalid Standard handoff receipt") from exc


def initialize_standard_handoff(roots, args, emit):
    if args.profile not in (None, "standard") or any(getattr(args, name) is not None for name in (
        "pack", "start", "end", "collector_port", "timeout", "market", "synthetic_sha256", "synthetic_sdk",
        "archive_reference", "input_source", "directory_version", "reported_version", "sha256",
        "resume_history", "share_event_versions", "share_report_versions", "etf_symbols", "etf_price_versions",
    )):
        raise ValueError("Use only the exact Selected Standard and expected evidence kind")
    kind = args.expect_data_kind
    if args.standard_handoff_version is not None:
        if not args.offline or args.confirm_private_archive is not None:
            raise ValueError("Read a published Standard handoff offline")
        return read_standard_handoff(roots, args.standard_handoff_version, expected_data_kind=kind)
    if not (args.preview or args.execute):
        raise ValueError("Preview or explicitly approve the Standard handoff")
    result = _compose(roots, args.publish_standard, kind)
    if result["status"] != "recorded":
        return result
    if args.confirm_private_archive != (None if args.preview else result["plan_id"]):
        raise ValueError("Confirm the exact verified Standard plan")
    plan = result["plan"]
    estimate = {"requests": 0, "new_market_versions": 0, "stock_shards": len(plan["stock_shards"]),
                "etf_prices": len(plan["etf_prices"])}
    if args.preview:
        return {**result, "status": "planned", "estimate": estimate}
    context = {"scope": _SCOPE, "data_kind": kind, "plan_id": result["plan_id"]}
    emit({**context, "event": "estimate", **estimate})
    version = archive_pack_receipt(roots.data, result)
    emit({**context, "event": "pack", "status": "recorded", "standard_handoff_version": version})
    return {**result, "standard_handoff_version": version}
