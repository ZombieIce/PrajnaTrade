"""Operator-owned, append-only bindings of observed research cycles to immutable splits."""

import json
import re
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.history_build import publish_history_build
from prajna_core.data.history_receipts import read_snapshot_receipt
from prajna_core.data.observed_development import project_observed_locked


def _directory(lake: Path, strategy_id: str) -> Path:
    if not re.fullmatch(r"[a-z][a-z0-9_]*", strategy_id):
        raise ValueError("Invalid research strategy ID.")
    directory = lake / "observed_history" / "cycles" / strategy_id
    if directory.resolve() != directory:
        raise ValueError("Research cycle directory cannot traverse symbolic links.")
    return directory


def cycle_records(lake: Path, strategy_id: str) -> list[dict]:
    """Read the strategy's ordered operator index, not its market data or Validation ledger."""
    return read_cycle_index(_directory(lake, strategy_id), strategy_id=strategy_id)


def read_cycle_index(directory: Path, *, strategy_id: str | None = None, before_read=None) -> list[dict]:
    """Check the sequence and content binding of a private cycle index."""
    records = []
    for path in sorted(directory.glob("*.json")):
        if path.is_symlink():
            raise ValueError("Unsafe research cycle link.")
        if before_read is not None:
            before_read()
        body = json.loads(path.read_bytes())
        identity = digest(body)
        if (path.name != f"{len(records) + 1:08d}-{identity}.json" or "cycle_id" in body
                or (strategy_id is not None and body["strategy_id"] != strategy_id)
                or body["previous_cycle_id"] != (records[-1]["cycle_id"] if records else None)):
            raise ValueError("Research cycle index differs from the original sequence.")
        records.append({"cycle_id": identity, **body})
    return records


def _partitions(data, record):
    receipt = read_snapshot_receipt(data, record["snapshot_receipt_id"])
    calendar = receipt["trading_calendar"]
    cut = calendar.index(receipt["split_descriptor"]["trailing"]["start"])
    return set(calendar[:cut]), set(calendar[cut:])


def _overlap(data, records, projection):
    development, validation = _partitions(data, projection)
    yield from validation_overlap(records, development, validation, lambda row: _partitions(data, row)[1])


def validation_overlap(records, development, validation, previous_dates):
    """Compare previous protected dates against both sides of the new cycle."""
    for previous in records:
        prior = previous_dates(previous)
        if prior & (validation | development):
            yield {
                "cycle_id": previous["cycle_id"], "dates": sorted(prior & validation),
                "now_in_discovery": sorted(prior & development),
            }


def publish_cycle(lake, assembled, report, *, strategy_id, clock, cycle_request_id):
    """Caller holds the same writer lock from acquisition through projection and publication."""
    records = cycle_records(lake, strategy_id)
    universe = assembled[1]["universe"]
    if records:
        latest = records[-1]
        if latest["data_kind"] != report["data_kind"]:
            raise ValueError("Cannot use synthetic and real data in the same research cycle.")
        if cycle_request_id is not None:
            for prior in records:
                if prior["cycle_request_id"] == cycle_request_id:
                    return {**prior, "cycle_action": "resumed"}
        else:
            retained = {**latest, "cycle_action": "retained", "clock_changed": latest["observed_signal_clock"] != clock}
            if retained["clock_changed"] or set(universe) != set(latest["universe"]):
                retained.update(
                    discovery_status="blocked",
                    discovery_reason="Restore the cycle's signal clock and universe or explicitly authorize sync --new-cycle.",
                )
            return retained

    build_id = publish_history_build(lake, *assembled, observed=True)
    projection = project_observed_locked(lake.parent, lake, build_id, clock)
    if projection["discovery_status"] != "ready":
        return {"build_id": build_id, **projection}
    body = {
        "scope": "observed", "data_kind": report["data_kind"], "strategy_id": strategy_id,
        "cycle_request_id": cycle_request_id,
        "created_at": report["collected_at"], "previous_cycle_id": records[-1]["cycle_id"] if records else None,
        "validation_overlap": list(_overlap(lake.parent, records, projection)),
        "build_id": build_id, "universe": universe, **projection,
    }
    return {"cycle_action": "created", **append_cycle(_directory(lake, strategy_id), records, body)}


def append_cycle(directory: Path, records: list[dict], body: dict, *, before_write=None) -> dict:
    """Publish under the caller's market writer lock."""
    identity = digest(body)
    path = directory / f"{len(records) + 1:08d}-{identity}.json"
    raw = canonical_json(body) + "\n"
    if before_write is not None:
        before_write()
    legacy_v1.write_text_atomic(path, raw, mode=0o600)
    return {"cycle_id": identity, **body}


def resolve_projection(data, strategy_id, cycle_id, dev_snapshot):
    """Operator selection only. Pass no calendar, split or Build receipt to Discovery."""
    records = cycle_records(data / "market_data", strategy_id)
    matches = [row for row in records if (cycle_id is None or row["cycle_id"] == cycle_id)
               and (dev_snapshot is None or row["dev_snapshot_id"] == dev_snapshot)]
    if len(matches) == 1:
        selected = matches[0]
        return selected["cycle_id"], selected["dev_snapshot_id"]
    if not matches and cycle_id is None and dev_snapshot is not None:
        # Pre-cycle receipts and explicit offline projections remain replayable by their exact ID.
        return None, dev_snapshot
    if not matches:
        raise ValueError("No matching research cycle for this strategy and Discovery projection.")
    raise ValueError("Ambiguous research cycle. Select --cycle from prajna-data cycles --strategy " + strategy_id)


def selection_digest(receipt):
    """Keep the run-to-cycle binding on the operator side, outside the Development report."""
    fields = ("research_run", "cycle_id", "comparison_digest")
    if "replay_of" in receipt:
        fields += ("replay_of",)
    return digest({key: receipt[key] for key in fields})


def _legacy_run(record, comparison):
    """Pre-cycle strategy receipts bind the research identity, not the entire report."""
    missing = ("variant", "cycle_id", "completed_at", "comparison_digest", "selection_digest", "environment_lock")
    shared = ("scope", "data_kind", "dev_snapshot_id", "research_identity", "date_axis", "formal_validation_eligible")
    if (record.get("scope") != "development" or record.get("data_kind") not in {"real", "synthetic"}
            or any(key in record or key in comparison for key in missing)
            or any(not re.fullmatch(r"[0-9a-f]{64}", str(record.get(key)))
                   for key in ("research_identity", "dev_snapshot_id"))
            or any(record.get(key) != comparison.get(key) for key in shared)
            or not all(key in comparison for key in ("candidate", "benchmark", "scoring_sessions", "strategy_id"))):
        raise ValueError("Legacy research comparison does not match its original receipt.")
    return {
        **record, "strategy_id": comparison["strategy_id"], "strategy_id_source": "comparison.json",
        "not_recorded": list(missing),
    }


def legacy_comparison(data: Path, strategy_id: str, run: str, projection) -> dict:
    """Match a pre-cycle operator receipt to its own report and the checked projection."""
    if not re.fullmatch(r"[a-z0-9_-]+", run):
        raise ValueError("--replay-run requires an original run name, not a path.")
    receipt = data / "research_receipts" / f"{run}.json"
    report = data / "research_runs" / run / "comparison.json"
    if any(path.resolve() != path or not path.is_file() for path in (receipt, report)):
        raise ValueError("Missing or unsafe legacy research receipt or comparison.")
    record, comparison = json.loads(receipt.read_bytes()), json.loads(report.read_bytes())
    if not isinstance(record, dict) or not isinstance(comparison, dict):
        raise ValueError("Invalid legacy research receipt or comparison.")
    quality = projection.quality_metadata
    expected = {
        "scope": "development", "status": "completed", "data_kind": quality["data_kind"],
        "dev_snapshot_id": projection.dev_snapshot_id, "research_run": run,
        "report": "comparison.json", "research_identity": comparison.get("research_identity"),
    }
    if quality.get("date_axis") == "observed_union":
        expected.update(date_axis="observed_union", formal_validation_eligible=False)
    if (canonical_json(record) != canonical_json(expected)
            or _legacy_run(record, comparison)["strategy_id"] != strategy_id
            or comparison["scoring_sessions"] != list(projection.dev_calendar)):
        raise ValueError("Original pre-cycle receipt must match the strategy and Discovery projection.")
    return comparison


def find_runs(data, strategy_id, *, variant=None, cycle_id=None, run=None):
    """Resolve display names to completed run receipts without preferring the last match."""
    receipts = data / "research_receipts"
    if receipts.resolve() != receipts:
        raise ValueError("Unsafe research receipt directory.")
    matches = []
    # Resume and cache validation issue one exact lookup per variant, not one directory scan each.
    if run is not None:
        if not re.fullmatch(r"[a-z0-9_-]+", run):
            raise ValueError("Invalid research run name.")
        selected = receipts / f"{run}.json"
        paths = [selected] if selected.is_symlink() or selected.exists() else []
    else:
        paths = sorted(receipts.glob("*.json"))
    for path in paths:
        if path.is_symlink():
            raise ValueError("Unsafe research receipt link.")
        record = json.loads(path.read_bytes())
        if (record.get("status") != "completed" or record.get("report") != "comparison.json"
                or ("strategy_id" in record and record["strategy_id"] != strategy_id)
                or (variant is not None and record.get("variant") != variant)
                or (cycle_id is not None and record.get("cycle_id") != cycle_id)):
            continue
        report = data / "research_runs" / path.stem / "comparison.json"
        if record.get("research_run") != path.stem or report.resolve() != report:
            raise ValueError("Unsafe research report path or mismatched receipt.")
        comparison = json.loads(report.read_bytes())
        if "strategy_id" not in record:
            legacy = _legacy_run(record, comparison)
            if legacy["strategy_id"] == strategy_id:
                matches.append(legacy)
            continue
        bound = ("strategy_id", "variant", "research_identity", "dev_snapshot_id", "data_kind", "scope")
        if "scan_identity" in comparison or "scan_identity" in record:
            bound += ("parameters", "scan_identity", "reused_from")
        if not all(key in record for key in (*bound, "cycle_id", "comparison_digest")):
            raise ValueError("Incomplete research receipt.")
        if "cycle_id" in comparison:  # Early cycle reports predate the separate operator binding.
            bound += ("cycle_id",)
        elif record.get("selection_digest") != selection_digest(record):
            raise ValueError("Research cycle selection does not match its original receipt.")
        if (digest(comparison) != record["comparison_digest"]
                or comparison.get("environment_lock") != record.get("environment_lock")
                or any(comparison.get(key) != record[key] for key in bound)):
            raise ValueError("Research report does not match its original receipt.")
        matches.append(record)
    return {"status": "recorded", "runs": matches, "selection_required": len(matches) > 1}


def publish_comparison(data, comparison, receipt, config, sources, environment):
    """Publish a finished Development ledger before its separate operator-side binding."""
    from datetime import UTC, datetime

    run = receipt["research_run"]
    lock = environment.key if environment else None
    comparison.update(
        effective_config=config, config_sources=sources, environment_lock=lock,
        strategy_id=receipt["strategy_id"], variant=receipt["variant"],
    )
    result = {
        **receipt, "environment_lock": lock, "comparison_digest": digest(comparison),
        "completed_at": datetime.now(UTC).isoformat(), "research_identity": comparison["research_identity"],
        "report": "comparison.json", "status": "completed", "preflight": {"strategy": "passed"},
        "environment_ready": True, "backtest_completed": True,
    }
    result["selection_digest"] = selection_digest(result)
    legacy_v1.write_text_atomic(
        data / "research_runs" / run / "comparison.json", canonical_json(comparison) + "\n", mode=0o600,
    )
    legacy_v1.write_text_atomic(
        data / "research_receipts" / f"{run}.json", canonical_json(result) + "\n", mode=0o600,
    )
    return result
