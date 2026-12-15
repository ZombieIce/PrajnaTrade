"""Metadata-only ETF references shared by Build and operator storage checks."""

from datetime import date

from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_builds import daily_fields, daily_selection
from prajna_core.data.daily_package import daily_units, package_instant
from prajna_core.data.market_versions import (
    ETF_BUILD_SCHEMA,
    read_daily_version_header,
    source_assurance,
)


def etf_build_manifest(receipt, selection):
    symbols, fields = selection["symbols"], selection["fields"]
    interval = DateRange(selection["start"], selection["end"]).to_json()
    definition = {"type": "fixed", "symbols": symbols}
    units = daily_units({"etf"})
    identities = {}
    for shard in receipt["shards"]:
        for symbol, security in shard["securities"].items():
            if symbol in symbols:
                identities[symbol] = {key: security[key] for key in ("exchange", "listing", "delisting")}
    return {
        "schema": ETF_BUILD_SCHEMA, "scope": "daily_build", "data_kind": receipt["data_kind"],
        "version_id": receipt["etf_handoff_version"], "purpose": "review", "interval": interval,
        "universe": definition, "universe_id": digest(definition), "membership_id": digest(symbols),
        "security_id": digest(identities), "fields": fields, "units": {f: units[f] for f in fields},
        "calendar_id": digest({"calendar_sha256": receipt["calendar_sha256"], "interval": interval}),
        "as_of": selection["as_of"], "frequency": "1d", "timezone": "Asia/Shanghai",
        "price_basis": "unadjusted", "quality": "verified_observation_references_only",
        "clock_basis": "actual_receipt_only", "decision_ready": False, "formal_validation_eligible": False,
    }


def _check_etf_shard(shard, meta, symbols, received):
    bound = meta["acquisition"]
    keys = ("data_kind", "source", "license", "interval", "collected_at", "units", "price_basis", "package_sha256")
    if (any(shard[k] != meta[k] for k in keys) or shard["acquisition_plan_id"] != bound["plan_id"]
            or shard["source_assurance"] != source_assurance(meta) or shard["clock_basis"] != "actual_receipt_only"
            or sorted(shard["securities"]) != symbols or sorted(shard["etf_coverage"]) != symbols):
        raise ValueError("Inconsistent ETF shard provenance")
    # Every original BaoStock ETF observation is stamped at collection.
    # #355 allows no field-clock sidecars; its audit emits Shanghai ISO.
    fields = {f.removeprefix("etf_") for f in daily_fields("etf", meta["units"])}
    clocks = shard["last_evidence_at"]
    if not isinstance(clocks, dict) or clocks != dict.fromkeys(fields, received.isoformat()):
        raise ValueError("ETF evidence clocks must match the native receipt")
    # Validate the reported coverage independently of the selected subset.
    # The complete #355 replay still rederives the facts from the payload.
    coverage = bound["coverage"]
    if (shard["first_observation"] != coverage["first_observation"]
            or shard["last_observation"] != coverage["available_through"]
            or type(shard["dated_delisting_identities"]) is not int
            or shard["dated_delisting_identities"] != sum(bool(s["delisting"]) for s in shard["securities"].values())):
        raise ValueError("Inconsistent ETF coverage dates")
    total_quotes = total_halts = 0
    for code, counts in shard["etf_coverage"].items():
        quotes, halts = counts["settled_quotes"], counts["status_only_halts"]
        if (counts.keys() != {"settled_quotes", "status_only_halts", "in_scope_sessions"}
                or any(type(n) is not int for n in counts.values())
                or quotes <= 0 or halts < 0 or quotes + halts != counts["in_scope_sessions"]):
            raise ValueError("Expected complete ETF coverage")
        detail = shard["securities"][code]
        if (type(detail["calendar_starts_after_listing"]) is not bool
                or any(type(detail[k]) is not list for k in ("missing_dates", "zero_volume_dates", "suspended_dates"))
                or len(detail["missing_dates"]) != halts):
            raise ValueError("Inconsistent ETF coverage gaps")
        total_quotes += quotes
        total_halts += halts
    if (type(shard["status_only_halts"]) is not int or shard["status_only_halts"] != total_halts
            or total_quotes != meta["counts"]["daily"] or total_quotes + total_halts != meta["counts"]["status"]
            or any(type(shard[k]) is not int or shard[k] != len(symbols) for k in ("identities", "active_identities"))):
        raise ValueError("Inconsistent ETF coverage totals")


def check_etf_build_link(root, build_id, build, receipt):
    """Check a read list against its own pinned handoff, never an operator grant."""
    if receipt["scope"] != "etf_input_handoff_v1" or receipt["status"] != "recorded":
        raise ValueError("Missing recorded ETF handoff for Build")
    plan = receipt["plan"]
    allowed = {"universe": {"symbols": plan["etf_symbols"]}, "interval": plan["interval"],
               "fields": daily_fields("etf", build["fields"]), "as_of": build["as_of"]}
    selected = daily_selection(allowed, symbols=build["universe"]["symbols"], fields=build["fields"],
                               start=build["interval"]["start"], end=build["interval"]["end"])
    expected = etf_build_manifest({**receipt, "etf_handoff_version": build["version_id"]}, selected)
    if digest(expected) != build_id:
        raise ValueError("Inconsistent ETF Build reference")
    check_etf_shard_cutoffs(root, receipt, selected)


def etf_shard_headers(root, stored):
    """Check handoff metadata in native order; never open payloads or supply a grant."""
    plan = stored["plan"]
    if (stored["scope"] != "etf_input_handoff_v1" or stored["status"] != "recorded" or stored["gaps"] != []
            or type(stored["requests"]) is not int or stored["requests"] != 0
            or stored["historical_coverage_verified"] is not False
            or stored["data_kind"] != plan["data_kind"]
            or digest(plan) != stored["plan_id"]
            or not 1 <= len(plan["versions"]) <= 64
            or stored["decision_ready"] is not False or stored["formal_validation_eligible"] is not False
            or sorted(s["version_id"] for s in stored["shards"]) != stored["plan"]["versions"]):
        raise ValueError("Expected a recorded ETF input handoff")
    sha256_text(stored["calendar_sha256"], "calendar")
    order = []
    for shard in stored["shards"]:
        meta = read_daily_version_header(root, shard["version_id"])
        symbols = sorted(code[3:] for code in meta["acquisition"]["plan"]["codes"])
        interval = meta["interval"]
        received = package_instant(meta["collected_at"], "collected_at")
        _check_etf_shard(shard, meta, symbols, received)
        order.append((interval["start"], interval["end"], shard["version_id"]))
        yield meta, symbols, received
    if order != sorted(set(order)):
        raise ValueError("Expected ETF shards in native publication order")


def check_etf_shard_cutoffs(root, stored, selected, *, grant_as_of=None):
    """Reject late native receipts before payload access, applying a grant ceiling only on reads."""
    ceiling = None if grant_as_of is None else package_instant(grant_as_of, "grant-as-of")
    cutoff = package_instant(selected["as_of"], "as-of")
    symbols = set(selected["symbols"])
    for meta, native_symbols, received in etf_shard_headers(root, stored):
        interval = meta["interval"]
        overlaps = (interval["start"] <= selected["end"] and selected["start"] <= interval["end"]
                    and symbols.intersection(native_symbols))
        if (ceiling is not None and received > ceiling) or (overlaps and received > cutoff):
            raise ValueError("Inconsistent or late ETF evidence")


def check_etf_handoff_links(root, stored):
    """Protect the complete pinned set even when no Build yet consumes it."""
    plan = stored["plan"]
    if (plan["scope"] != stored["scope"] or plan["approval_scope"] != "verified_observation_references_only"
            or plan["data_kind"] not in ("real", "synthetic")):
        raise ValueError("Unexpected ETF handoff scope")
    # A truncated plan and a matching truncated shard list can both hash
    # correctly. Require contiguous native intervals for each fund separately.
    interval = DateRange(**plan["interval"])
    next_day = dict.fromkeys(plan["etf_symbols"], date.fromisoformat(interval.start).toordinal())
    stop = date.fromisoformat(interval.end).toordinal() + 1
    for meta, symbols, _ in etf_shard_headers(root, stored):
        native = meta["acquisition"]
        if (native["plan"]["asset"] != "etf" or native["plan"]["profile"] != "minimal"
                or meta["data_kind"] != plan["data_kind"] or meta["license"]["reference"] != plan["archive_reference"]
                or meta["source_sha256s"] != sorted([native["capture_sha256"], meta["package_sha256"]])):
            raise ValueError("Inconsistent ETF handoff references")
        window = DateRange(**meta["interval"])
        first = date.fromisoformat(window.start).toordinal()
        after = date.fromisoformat(window.end).toordinal() + 1
        for symbol in symbols:
            if next_day.get(symbol) != first:
                raise ValueError("Unexpected ETF shard interval")
            next_day[symbol] = after
    if set(next_day.values()) != {stop}:
        raise ValueError("Incomplete ETF handoff coverage")
