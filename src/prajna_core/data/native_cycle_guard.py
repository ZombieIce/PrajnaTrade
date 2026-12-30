"""Shared locked protection index for native ETF and personal dataset cycles."""

import json
import os
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest, session, sha256_text
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.research_cycles import append_cycle, read_cycle_index
from prajna_core.workspace.upgrade import safe_directory

PERSONAL_DATASET_CYCLE = "personal_etf_dataset_cycle_v1"
PERSONAL_DATASET_RECORDS = "etf-datasets"
PERSONAL_DATASET_ORIGIN = "personal_etf_dataset_intake_v1"


class CycleProtectionError(ValueError):
    """A new declaration or payload access would break the shared frozen boundary."""


def native_cycle_index(lake: Path) -> Path:
    directory = lake / "daily_cycles" / "native-etf"
    safe_directory(directory)
    return directory


def native_daily_records(lake: Path, *, before_read=None) -> list[dict]:
    """Only legacy-authorized cycle identities, never the new dataset records."""
    return [row for row in shared_native_cycle_records(lake, before_read=before_read)
            if row.get("scope") != PERSONAL_DATASET_CYCLE]


def _dataset_cut(record):
    warmup, development, validation = (record[key] for key in ("warmup", "development", "validation"))
    split = record.get("split", {})
    exploring = isinstance(split, dict) and set(split) == {"explore"} and split["explore"] is True
    if (not all(isinstance(days, list) for days in (warmup, development, validation))
            or len(development) < 2 or (not validation) != exploring
            or record.get("in_sample", False) is not exploring
            or not isinstance(split, dict) or ("explore" in split and not exploring)):
        raise CycleProtectionError("Cannot verify the personal ETF freeze record")
    dates = warmup + development + validation
    if dates != sorted({session(day, "frozen ETF session") for day in dates}):
        raise CycleProtectionError("Cannot verify the personal ETF freeze dates")


def _verify_personal_family(personal):
    """One immutable protective boundary; later basket records are slices of that same cycle."""
    if not personal:
        return
    first = personal[0]
    if "origin_cycle_id" in first:
        raise CycleProtectionError("Cannot verify the founding personal ETF cycle")
    names, sources = set(), set()
    for row in personal:
        _dataset_cut(row)
        if row["dataset_name"] in names or row["source_id"] in sources:
            raise CycleProtectionError("Conflicting personal ETF basket binding")
        names.add(row["dataset_name"])
        sources.add(row["source_id"])
        if row is not first and (
            row.get("origin_cycle_id") != first["cycle_id"]
            or row["workspace_ref"] != first["workspace_ref"] or row["data_kind"] != first["data_kind"]
            or row["development"][-1] != first["development"][-1] or row["validation"] != first["validation"]
            or len(row["warmup"]) != len(first["warmup"])
            or row["split"] != inherited_personal_split(first)
        ):
            raise CycleProtectionError("Personal ETF basket conflicts with its protected boundary")


def inherited_personal_split(first):
    """Use the original declared cutoff (even on a holiday), or its frozen effective session."""
    if first.get("in_sample"):
        return {"explore": True}
    return {"discovery_end": first["split"].get("discovery_end", first["development"][-1])}


def shared_native_cycle_records(lake: Path, *, before_read=None, confirming=None) -> list[dict]:
    """One private sequence for protection checks; do not offer these records to callers."""
    directory = native_cycle_index(lake)
    records = read_cycle_index(directory, before_read=before_read)
    if before_read is not None:
        before_read()
    origin = personal_dataset_origin_record(lake)
    commitment = origin["freeze"] if origin is not None else None
    personal = [record for record in records if record.get("scope") == PERSONAL_DATASET_CYCLE]
    if commitment is None and personal:
        raise CycleProtectionError("Cannot verify personal ETF freeze protection")
    if commitment is not None:
        if (not personal or personal[-1]["cycle_id"] != commitment["cycle_id"]
                or personal[-1]["split_confirmation"] != commitment["confirmation"]
                or (commitment["state"] == "pending" and confirming != commitment["confirmation"])):
            # The independent origin commitment survives a partial restore
            # of the market index. Never reinterpret missing data as fresh.
            raise CycleProtectionError("Cannot verify personal ETF freeze protection")
    verify_archived_personal_cycles(directory, records, before_read=before_read)
    return records


def verify_archived_personal_cycles(directory, records, *, before_read=None):
    """Check only the archive pins and cycle family. Never grant access to a restored copy."""
    pins = {}
    for path in directory.glob("personal-*.pin"):
        if before_read is not None:
            before_read()
        pin = json.loads(read_local_packet(path, "personal ETF freeze pin", limit=4096))
        if (not isinstance(pin, dict) or pin.keys() != {"cycle_id", "confirmation"}
                or path.name != f"personal-{sha256_text(pin['cycle_id'], 'ETF freeze')}.pin"):
            raise CycleProtectionError("Cannot verify personal ETF freeze protection")
        pins[pin["cycle_id"]] = sha256_text(pin["confirmation"], "ETF cut confirmation")
    personal = [record for record in records if record.get("scope") == PERSONAL_DATASET_CYCLE]
    _verify_personal_family(personal)
    for record in personal:
        if pins.pop(record["cycle_id"], None) != record["split_confirmation"]:
            raise CycleProtectionError("Cannot verify personal ETF freeze protection")
    if pins:
        raise CycleProtectionError("Cannot verify personal ETF freeze protection")


def append_personal_dataset_cycle(lake, records, body, *, before_write):
    """Caller holds the market lock. A pending pin blocks every ordinary reader."""
    if body.get("scope") != PERSONAL_DATASET_CYCLE:
        raise CycleProtectionError("Expected a personal ETF freeze record")
    _dataset_cut(body)
    directory = native_cycle_index(lake)
    cycle = digest(body)
    pin = directory / f"personal-{cycle}.pin"
    expected = {"cycle_id": cycle, "confirmation": body["split_confirmation"]}
    before_write()
    origin = personal_dataset_origin_record(lake)
    if origin is None or origin["freeze"] != {"state": "pending", **expected}:
        raise CycleProtectionError("Cannot verify personal ETF freeze confirmation")
    if pin.exists() or pin.is_symlink():
        if json.loads(read_local_packet(pin, "personal ETF freeze pin", limit=4096)) != expected:
            raise CycleProtectionError("Cannot verify personal ETF freeze confirmation")
    else:
        # Never abandon one pending pin and start a new protection record.
        if len(list(directory.glob("personal-*.pin"))) != sum(r.get("scope") == PERSONAL_DATASET_CYCLE for r in records):
            raise CycleProtectionError("Another personal ETF freeze is pending")
        legacy_v1.write_text_atomic(pin, canonical_json(expected) + "\n", mode=0o600,
                                    reject_symlink=True, require_unlinked=True)
    return append_cycle(directory, records, body, before_write=before_write)


def guard_personal_dataset_dates(lake, start, end, *, before_read=None):
    """An older generic read must not open bytes covered by a new personal freeze."""
    records = shared_native_cycle_records(lake, before_read=before_read)
    if any(start <= day <= end for row in records if row.get("scope") == PERSONAL_DATASET_CYCLE
           for day in row["validation"]):
        raise CycleProtectionError("Daily research request overlaps protected sessions")


def dedicated_personal_dataset_lake(data_root):
    """Managed dataset remnants restrict access even if the origin is missing."""
    root = data_root.absolute()
    if root.name != "PrajnaData":
        return False
    registry = root.parent / ".prajna" / PERSONAL_DATASET_RECORDS
    try:
        registry.lstat()  # Any existing reserved location is dedicated or uncertain.
    except FileNotFoundError:
        pass
    except OSError:
        return True
    else:
        return True
    try:
        directory = native_cycle_index(root / "market_data")
        with os.scandir(directory) as entries:
            return any(item.name.startswith("personal-") and item.name.endswith(".pin") for item in entries)
    except FileNotFoundError:
        return False
    except (ValueError, OSError):
        return True


def personal_dataset_origin_record(lake):
    """Read only the independent managed-workspace commitment; never issue authority."""
    if not dedicated_personal_dataset_lake(lake.parent):
        return None
    path = lake.parent.parent / ".prajna" / PERSONAL_DATASET_RECORDS / "origin.json"
    try:
        record = json.loads(read_local_packet(path, "personal ETF origin", limit=131072))
        if (not isinstance(record, dict) or record.keys() != {
                "schema", "owner", "lake", "freeze", "withdrawals", "data_kind", "fixture_recipe"}
                or record["schema"] != PERSONAL_DATASET_ORIGIN):
            raise ValueError("Invalid personal ETF origin")
        kind, recipe = record["data_kind"], record["fixture_recipe"]
        if not ((kind == "real" and recipe is None)
                or (kind == "synthetic" and isinstance(recipe, str) and 1 <= len(recipe) <= 64)):
            raise ValueError("Invalid personal ETF source kind")
        sha256_text(record["owner"], "dataset owner")
        identity = os.stat(lake, follow_symlinks=False)
        if record["lake"] != [identity.st_dev, identity.st_ino]:
            raise ValueError("Changed personal ETF lake")
        withdrawals = record["withdrawals"]
        if (not isinstance(withdrawals, list)
                or withdrawals != sorted({sha256_text(key, "withdrawal") for key in withdrawals})):
            raise ValueError("Invalid personal ETF withdrawal index")
        freeze = record["freeze"]
        if freeze is not None:
            if (not isinstance(freeze, dict) or freeze.keys() != {"cycle_id", "confirmation", "state"}
                    or freeze["state"] not in {"pending", "recorded"}):
                raise ValueError("Invalid personal ETF freeze commitment")
            sha256_text(freeze["cycle_id"], "dataset cycle")
            sha256_text(freeze["confirmation"], "dataset confirmation")
        return record
    except (ValueError, OSError, KeyError, TypeError):
        raise CycleProtectionError("Cannot verify the managed personal ETF commitment") from None
