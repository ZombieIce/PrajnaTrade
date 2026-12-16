"""Operator-only lineage of settled corrections, independent of research authorization."""

from collections import defaultdict
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from itertools import pairwise
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.data.daily_builds import daily_selection, read_build_manifest
from prajna_core.data.daily_cycles import read_daily_projection
from prajna_core.data.daily_package import package_instant
from prajna_core.data.market_versions import (
    archive_pack_receipt,
    field_clock,
    load_daily_projection,
    market_lake,
    read_market_version,
    read_pack_receipt,
    read_version_manifest,
    revision_partitions,
)
from prajna_core.data.research_cycles import read_cycle_index
from prajna_core.market.pit import observed_signal_cutoff
from prajna_core.workspace.upgrade import safe_directory


def _update(root, receipt):
    item = read_pack_receipt(root, receipt)
    if item.get("scope") != "pack_update" or item.get("status") != "completed":
        raise ValueError("Expected a completed update-packs receipt")
    if item["version_id"] != item["base"]:
        version = read_version_manifest(root, item["version_id"])
        if version.get("parent_version") != item["base"]:
            raise ValueError("Invalid update lineage")
    return item


def _catalog(lake, group):
    directory = lake / group
    safe_directory(directory)
    for shard in sorted(directory.glob("*")):
        safe_directory(shard)
        for path in sorted(shard.glob("*")):
            if path.name.startswith("tmp"):
                continue
            if path.name[:2] != shard.name:
                raise ValueError("Invalid publication shard")
            yield path.name


def _cycles(lake):
    directory = lake / "daily_cycles"
    safe_directory(directory)
    return read_cycle_index(directory)


def _lineage(root, update):
    """Earlier completed updates may replace a whole version, not just a range."""
    parents = defaultdict(set)
    results = {}
    for key in _catalog(market_lake(root), "pack_receipts"):
        item = read_pack_receipt(root, key)
        if item.get("scope") == "pack_update" and item.get("status") == "completed":
            if item["version_id"] != item["base"]:
                parents[item["version_id"]].add(item["base"])
        elif item.get("scope") == "daily_revision_comparison":
            results[key] = (
                item["version_id"],
                item["cycle_id"],
                {(r["symbol"], r["field"]) for r in item["comparison"]},
            )
    ancestors = set()
    version = update["base"]
    while version:
        parent = read_version_manifest(root, version).get("parent_version")
        if version in ancestors or parents[version] != ({parent} if parent else set()):
            raise ValueError("Restore the complete update lineage before tracing dependencies")
        ancestors.add(version)
        version = parent
    comparisons = defaultdict(set)
    for key, (version, cycle, inputs) in results.items():
        if version in ancestors:
            for symbol, field in inputs:
                comparisons[cycle, symbol, field].add(key)
    return ancestors, comparisons


def _changed(table, before, after, kinds):
    for key, row in after.items():
        previous = before.get(key)
        if previous == row:
            continue
        symbol, field = key
        if table == "observations":
            yield row, {field}
            continue
        names = row.keys() - {"symbol", "date", "available_at", "_clocks"}
        if kinds[symbol] == "etf":
            names.discard("st")
            if table == "daily":
                names.discard("turnover")
                names = {"etf_" + k for k in names}
        # Pre-clock receipts inferred changes from values alone unless
        # *only* the clock changed. Preserve their original replay identity.
        changed = {name for name in names if not previous or
                   previous[name.removeprefix("etf_")] != row[name.removeprefix("etf_")]}
        if previous and "_clocks" in row:
            for name in names - changed:
                raw = name.removeprefix("etf_")
                if field_clock(previous, raw) != field_clock(row, raw):
                    changed.add(name)
        yield row, changed or names


def _matches(selection, row, field):
    return (
        selection["start"] <= row["date"] <= selection["end"]
        and row["symbol"] in selection["symbols"]
        and field in selection["fields"]
    )


def _impact_selection(grant):
    """Frozen input dependencies for operator impact only, never a research grant."""
    selection = grant["selection"]
    fields = set(selection["fields"]).union(grant.get("plan_fields", ()))
    if "cap_distribution" in grant:
        fields.add(grant["cap_distribution"]["field"])
    return {**selection, "fields": fields}


def revision_impact(root: Path, receipt: str) -> dict:
    """Trace all changed rows, not the update report's first hundred examples."""
    lake = market_lake(root)
    update = _update(root, receipt)
    kinds = {}
    if update["pack"] in ("daily", "etf"):
        _, rows = read_market_version(root, update["base"], columns={"securities": None})
        kinds = {item["symbol"]: item["security_type"] for item in rows["securities"]}
    with legacy_v1.writer_lock(lake):
        ancestors, results = _lineage(root, update)
        builds, versions = {}, {}
        for key in _catalog(lake, "daily_builds"):
            manifest = read_build_manifest(root, key)
            if manifest["version_id"] in ancestors:
                builds[key] = daily_selection(manifest)
                versions[key] = manifest["version_id"]
        cycles = [r for r in _cycles(lake) if r["authorization"]["build_id"] in builds]
    selections = {r["cycle_id"]: _impact_selection(r["authorization"]) for r in cycles}
    sessions = {r["cycle_id"]: set(r["warmup"] + r["development"] + r["validation"]) for r in cycles}
    protected = {r["cycle_id"]: set(r["validation"]) for r in cycles}
    partitions, dependencies = [], []
    affected, comparisons, dates = set(), set(), defaultdict(set)
    for part, before, after in revision_partitions(root, update):
        partitions.append(part)
        for row, fields in _changed(part["table"], before, after, kinds):
            day, symbol = row["date"], row["symbol"]
            for field in sorted(fields):
                hits = sorted(k for k, grant in builds.items() if _matches(grant, row, field))
                affected.update(hits)
                grants, snapshots, prior = [], set(), set()
                for cycle in cycles:
                    key = cycle["cycle_id"]
                    if day not in sessions[key] or not _matches(selections[key], row, field):
                        continue
                    dates[key].add(day)
                    grants.append(key)
                    if day not in protected[key]:
                        snapshots.add(cycle["dev_snapshot_id"])
                        prior.update(results.get((key, symbol, field), ()))
                comparisons.update(prior)
                dependencies.append({
                    "table": part["table"], "date": day, "symbol": symbol, "field": field,
                    "build_ids": hits, "cycle_ids": sorted(grants),
                    "result_ids": sorted(snapshots), "comparison_ids": sorted(prior),
                })
    impacts = []
    for record in cycles:
        hit = dates[record["cycle_id"]]
        if not hit:
            continue
        windows = {
            k: sorted(hit.intersection(record[k])) for k in ("warmup", "development", "validation")
        }
        identity = (
            record["dev_snapshot_id"] if windows["warmup"] or windows["development"] else None
        )
        if identity:
            load_daily_projection(lake, identity)
        impacts.append(
            {
                "name": record["name"],
                "cycle_id": record["cycle_id"],
                "build_id": record["authorization"]["build_id"],
                **windows,
                "result_id": identity,
            }
        )
    return {
        "scope": "daily_revision_impact",
        "status": "completed",
        "data_kind": update["data_kind"],
        "update_receipt": receipt,
        "base": update["base"],
        "version_id": update["version_id"],
        "schema": "daily-revision-impact-v2",
        "dependencies": dependencies,
        "build_versions": {key: versions[key] for key in sorted(affected)},
        "comparison_ids": sorted(comparisons),
        "build_ids": sorted(affected),
        "cycles": impacts,
        "partitions": partitions,
        "formal_validation_eligible": False,
    }


def _totals(values):
    valid = [Decimal(value) for value in values if value is not None]
    with localcontext() as context:
        context.prec = 50  # package maximum 30 digits plus session count
        return {"count": len(valid), "total": str(sum(valid)) if valid else None}


def _price_return(values, start, end):
    if values.get(start) is None or values.get(end) is None:
        return None  # Missing session evidence is not a zero return.
    with localcontext() as context:
        context.prec = 50
        context.rounding = ROUND_HALF_EVEN
        first, last = Decimal(values[start]), Decimal(values[end])
        return str((last - first) / first)


def _comparison(view, changes):
    """Reprice only affected adjacent closes on the frozen Development axis."""
    grouped = defaultdict(list)
    for entry in changes:
        grouped[entry["symbol"], entry["field"]].append(entry)
    values = {key: {} for key in grouped}
    for rows in view["rows"].values():
        for row in rows:
            for key, value in row.items():
                if (row["symbol"], key) in values:
                    values[row["symbol"], key][row["date"]] = value
    windows = []
    calendar = [*view["warmup"][-1:], *view["dev_calendar"]]
    result = []
    for (symbol, field), original in sorted(values.items()):
        pit = original.copy()
        review = original.copy()
        for row in grouped[symbol, field]:
            day = row["date"]
            row["original"] = original.get(day)
            review[day] = row["revised"]
            if row["applied_at_decision"]:
                pit[day] = row["revised"]
        if field in {"close", "etf_close"} and view["data_kind"] == "synthetic":
            changed = {row["date"] for row in grouped[symbol, field]}
            for start, end in pairwise(calendar):
                if start not in changed and end not in changed:
                    continue
                windows.append({
                    "symbol": symbol, "field": field, "start": start, "end": end,
                    "original": _price_return(original, start, end),
                    "point_in_time": _price_return(pit, start, end),
                    "retrospective_only": _price_return(review, start, end),
                })
        result.append(
            {
                "symbol": symbol,
                "field": field,
                "unit": view["units"][field],
                "original": _totals(original.values()),
                "point_in_time": _totals(pit.values()),
                "retrospective_only": _totals(review.values()),
            }
        )
    if view["data_kind"] != "synthetic":
        status = "unsupported_data_kind"
    elif not windows:
        status = "no_affected_window"
    elif any(None in window.values() for window in windows):
        status = "incomplete"
    else:
        status = "computed"
    return result, {
        "metric": "unadjusted_close_return_v1", "unit": "ratio",
        "status": status, "windows": windows,
    }


def recalculate_daily(root: Path, receipt: str, name: str, cycle_id: str) -> dict:
    """Explicit operator diagnostic over fixed Discovery inputs. No new research grant."""
    view = read_daily_projection(root, name, cycle_id)
    cycle = next(r for r in _cycles(market_lake(root)) if r["cycle_id"] == cycle_id)
    grant = cycle["authorization"]
    update = _update(root, receipt)
    original_version = read_build_manifest(root, grant["build_id"])["version_id"]
    selection = grant["selection"]
    ceiling = package_instant(selection["as_of"], "as_of")
    received = package_instant(update["collected_at"], "collected_at")
    kinds = {item["symbol"]: item["security_type"] for item in view["securities"]}
    sessions = set(view["warmup"] + view["dev_calendar"])
    # Verify the receipt chain even when the frozen Build pins the immediate
    # parent. Resolve provenance from metadata, not protected rows or aliases.
    with legacy_v1.writer_lock(market_lake(root)):
        ancestors, _ = _lineage(root, update)
    if original_version not in ancestors:
        raise ValueError("Update does not descend from the frozen Build")
    if original_version != update["base"]:
        # Require this leaf itself to change an authorized field.
        if not any(
            fields.intersection(selection["fields"])
            for part, before, after in revision_partitions(
                root, update, dates=sessions, symbols=set(kinds)
            )
            for _, fields in _changed(part["table"], before, after, kinds)
        ):
            raise ValueError("Update does not affect this frozen Discovery grant")
    changes, partitions = [], []
    # Compare the authorized original directly to the named result, never latest.
    target = {**update, "base": original_version}
    for part, before, after in revision_partitions(
        root, target, dates=sessions, symbols=set(kinds)
    ):
        day = part["date"]
        count = len(changes)
        decision = min(ceiling, observed_signal_cutoff(day, view["clock"]))
        for row, fields in _changed(part["table"], before, after, kinds):
            for field in sorted(fields.intersection(selection["fields"])):
                stamp, collected = field_clock(row, field.removeprefix("etf_"))
                published = package_instant(stamp, "available_at")
                arrival = package_instant(collected, "collected_at") if collected else received
                changes.append(
                    {
                        "table": part["table"],
                        "date": day,
                        "symbol": row["symbol"],
                        "field": field,
                        "available_at": stamp,
                        "collected_at": arrival.isoformat(),
                        "decision_cutoff": decision.isoformat(),
                        "revised": row[field.removeprefix("etf_")],
                        "applied_at_decision": max(arrival, published) <= decision,
                    }
                )
        if len(changes) > count:
            partitions.append(part)
    if not changes:
        raise ValueError("No affected Discovery inputs")
    comparison, recalculation = _comparison(view, changes)
    report = {
        "schema": "daily-revision-comparison-v2",
        "scope": "daily_revision_comparison",
        "data_kind": view["data_kind"],
        "status": "recorded",
        "update_receipt": receipt,
        "base": update["base"],
        "version_id": update["version_id"],
        "original_version": original_version,
        "build_id": grant["build_id"],
        "cycle_id": cycle_id,
        "original_result_id": cycle["dev_snapshot_id"],
        "collected_at": received.isoformat(),
        "changes": changes,
        "partitions": partitions,
        "comparison": comparison,
        "recalculation": recalculation,
        "formal_validation_eligible": False,
    }
    return {**report, "result_id": archive_pack_receipt(root, report)}
