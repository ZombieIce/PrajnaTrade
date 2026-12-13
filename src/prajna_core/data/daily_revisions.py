"""Operator-only lineage of settled corrections, independent of research authorization."""

from collections import defaultdict
from decimal import Decimal, localcontext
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
    revision_partitions,
)
from prajna_core.data.research_cycles import read_cycle_index
from prajna_core.market.pit import observed_signal_cutoff
from prajna_core.workspace.upgrade import safe_directory


def _update(root, receipt):
    item = read_pack_receipt(root, receipt)
    if item["scope"] != "pack_update" or item["status"] != "completed":
        raise ValueError("Expected a completed update-packs receipt")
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
            parents[item["version_id"]].add(item["base"])
        elif item.get("scope") == "daily_revision_comparison":
            results[key] = (
                item["version_id"],
                item["cycle_id"],
                {(r["symbol"], r["field"]) for r in item["comparison"]},
            )
    ancestors = set()
    pending = {update["base"]}
    while pending:
        version = pending.pop()
        ancestors.add(version)
        pending.update(parents[version] - ancestors)
    return ancestors, {k: (c, inputs) for k, (v, c, inputs) in results.items() if v in ancestors}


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


def _matches(selection, row, names):
    return (
        selection["start"] <= row["date"] <= selection["end"]
        and row["symbol"] in selection["symbols"]
        and not names.isdisjoint(selection["fields"])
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
        builds = {}
        for key in _catalog(lake, "daily_builds"):
            manifest = read_build_manifest(root, key)
            if manifest["version_id"] in ancestors:
                builds[key] = daily_selection(manifest)
        cycles = [r for r in _cycles(lake) if r["authorization"]["build_id"] in builds]
    dependencies = {r["cycle_id"]: _impact_selection(r["authorization"]) for r in cycles}
    changed_inputs = defaultdict(set)
    partitions, affected, dates = [], set(), {r["cycle_id"]: set() for r in cycles}
    for part, before, after in revision_partitions(root, update):
        partitions.append(part)
        for row, fields in _changed(part["table"], before, after, kinds):
            affected.update(k for k, grant in builds.items() if _matches(grant, row, fields))
            for cycle in cycles:
                if _matches(dependencies[cycle["cycle_id"]], row, fields):
                    dates[cycle["cycle_id"]].add(row["date"])
                    if (
                        (cycle["warmup"] or cycle["development"])[0]
                        <= row["date"]
                        <= cycle["development"][-1]
                    ):
                        changed_inputs[cycle["cycle_id"]].update((row["symbol"], f) for f in fields)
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
        "comparison_ids": sorted(
            k for k, (c, inputs) in results.items() if inputs & changed_inputs[c]
        ),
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


def _comparison(view, changes):
    # Sufficient for comparing evidence, not a price or return calculation.
    grouped = defaultdict(list)
    for entry in changes:
        grouped[entry["symbol"], entry["field"]].append(entry)
    values = {key: {} for key in grouped}
    for rows in view["rows"].values():
        for row in rows:
            for key, value in row.items():
                if (row["symbol"], key) in values:
                    values[row["symbol"], key][row["date"]] = value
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
    return result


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
    if original_version != update["base"]:
        # Resolve provenance without opening protected rows or relying on a
        # matching provider name. A no-op leaf is not a new correction.
        with legacy_v1.writer_lock(market_lake(root)):
            ancestors, _ = _lineage(root, update)
        if original_version not in ancestors:
            raise ValueError("Update does not descend from the frozen Build")
        if not any(
            fields.intersection(selection["fields"])
            for part, before, after in revision_partitions(
                root, update, dates=sessions, symbols=set(kinds)
            )
            for _, fields in _changed(part["table"], before, after, kinds)
        ):
            raise ValueError("Update does not affect this frozen Discovery grant")
    changes = []
    # Compare the authorized original directly to the named result, never latest.
    target = {**update, "base": original_version}
    for part, before, after in revision_partitions(
        root, target, dates=sessions, symbols=set(kinds)
    ):
        day = part["date"]
        decision = min(ceiling, observed_signal_cutoff(day, view["clock"]))
        for row, fields in _changed(part["table"], before, after, kinds):
            for field in sorted(fields.intersection(selection["fields"])):
                stamp, collected = field_clock(row, field.removeprefix("etf_"))
                published = package_instant(stamp, "available_at")
                arrival = package_instant(collected, "collected_at") if collected else received
                changes.append(
                    {
                        "date": day,
                        "symbol": row["symbol"],
                        "field": field,
                        "available_at": stamp,
                        "revised": row[field.removeprefix("etf_")],
                        "applied_at_decision": max(arrival, published) <= decision,
                    }
                )
    if not changes:
        raise ValueError("No affected Discovery inputs")
    report = {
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
        "comparison": _comparison(view, changes),
        "formal_validation_eligible": False,
    }
    return {**report, "result_id": archive_pack_receipt(root, report)}
