"""Trusted, append-only research grants over fixed daily reference Builds."""

import re
from collections import defaultdict
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.daily_builds import (
    daily_fields,
    daily_selection,
    read_build_manifest,
    read_daily_build,
    verify_daily_selection,
)
from prajna_core.data.development import research_cut, visible_rows
from prajna_core.data.market_versions import (
    archive_daily_projection,
    load_daily_projection,
    market_lake,
    read_daily_version_header,
)
from prajna_core.data.research_cycles import append_cycle, read_cycle_index, validation_overlap
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff
from prajna_core.workspace.upgrade import safe_directory


def _index(lake: Path) -> Path:
    directory = lake / "daily_cycles"
    safe_directory(directory)
    return directory


def daily_records(lake: Path) -> list[dict]:
    return read_cycle_index(_index(lake))


def native_cycle_index(lake: Path) -> Path:
    directory = _index(lake) / "native-etf"
    safe_directory(directory)
    return directory


def native_daily_records(lake: Path, *, before_read=None) -> list[dict]:
    return read_cycle_index(native_cycle_index(lake), before_read=before_read)


def protected_sessions(records):
    return {day for record in records for day in record["validation"]}


class CycleProtectionError(ValueError):
    """A new declaration or payload access would break the shared frozen boundary."""


def check_shared_cycle_schedule(schedule, prior):
    """Both writers call this before persisting anything under the market lock."""
    read = set(schedule["warmup"] + schedule["development"])
    protected = set(schedule["validation"])
    if any(read.intersection(row["validation"]) or protected.intersection(row["warmup"] + row["development"])
           for row in prior):
        raise CycleProtectionError("Daily cycle request overlaps protected sessions")


def guard_legacy_read(data_root, build, protected):
    """Legacy checksum verification opens the whole source, even for a narrower read."""
    if not protected:
        return
    interval = read_daily_version_header(data_root, build["version_id"])["interval"]
    if any(interval["start"] <= day <= interval["end"] for day in protected):
        raise CycleProtectionError("Daily cycle request overlaps protected sessions")


def protect_legacy_replay(data_root, records, newly_protected):
    """Do not declare protection that would invalidate an existing full-source check."""
    for build_id in sorted({row["authorization"]["build_id"] for row in records}):
        guard_legacy_read(data_root, read_build_manifest(data_root, build_id), newly_protected)


def _eligible(view, warmup, clock):
    """Require complete decision inputs only through the anchor, never filter later gaps."""
    rows = view["rows"]
    instant, bound = settlement_bound(view["as_of"])
    days = [r["date"] for r in rows["calendar"] if r["open_exchanges"] and r["date"] <= bound
            and observed_signal_cutoff(r["date"], clock) <= instant]
    required = {s["symbol"]: daily_fields(s["security_type"], view["units"]) for s in rows["securities"]}
    if not all(required.values()) or set().union(*required.values()) != view["units"].keys():
        raise ValueError("Required inputs must cover the fixed securities and match their types")
    available = defaultdict(set)
    timely = {}
    for table in ("daily", "status"):
        timely[table] = visible_rows(rows[table], days, daily=True, observed_clock=clock)
        for row in timely[table]:
            available[row["date"], row["symbol"]].update(
                key for key in required[row["symbol"]] if row.get(key) is not None
            )
    consecutive = 0
    for index, day in enumerate(days):
        if all(available.get((day, symbol)) == fields for symbol, fields in required.items()):
            consecutive += 1
            if consecutive > warmup:
                return days[index - warmup:index], days[index:], timely
        else:
            consecutive = 0
    raise ValueError("No common point-in-time inputs for fixed basket and warmup")


def freeze_daily_cycle(data_root: Path, name: str, build_id: str, *, warmup=0,
                       signal_cutoff=None, **selection) -> dict:
    """The name is an explicit idempotency key. Never silently rebind a cycle."""
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
        raise ValueError("Expected a lower-case daily cycle name")
    if type(warmup) is not int or warmup < 0:
        raise ValueError("Warmup must be a nonnegative number of sessions")
    clock = observed_signal_clock({} if signal_cutoff is None else {"signal_cutoff": signal_cutoff})
    lake = market_lake(data_root)
    with legacy_v1.writer_lock(lake):
        directory = _index(lake)
        records = read_cycle_index(directory)
        native = native_daily_records(lake)
        build = read_build_manifest(data_root, build_id)
        selected = daily_selection(build, **selection)
        guard_legacy_read(data_root, build, protected_sessions(native))
        grant = {"build_id": build_id, "selection": selected, "warmup_sessions": warmup, "clock": clock}
        same_name = next((r for r in records if r["name"] == name), None)
        if same_name and same_name["authorization"] != grant:
            raise ValueError("Daily cycle is frozen; choose a distinct name for a new cycle")
        match = same_name or next((r for r in records if r["authorization"] == grant), None)
        if match:
            _checked_projection(data_root, lake, match)
            if same_name:
                return same_name
            frozen = {key: match[key] for key in ("dev_snapshot_id", "development", "validation", "warmup", "data_kind")}
        else:
            view = read_daily_build(data_root, build_id, **selected, signal_clock=clock)
            frozen = _materialize(lake, view, warmup, clock, native)
        return publish_daily_cycle(lake, records, name, grant, frozen)


def publish_daily_cycle(lake, records, name, grant, frozen):
    """One index and overlap record for every daily grant. Caller holds the lake lock."""
    directory = _index(lake)
    overlap = validation_overlap(
        (r for r in records if r["data_kind"] == frozen["data_kind"]),
        set(frozen["warmup"] + frozen["development"]), set(frozen["validation"]),
        lambda r: set(r["validation"]),
    )
    return append_cycle(directory, records, {
        **frozen, "scope": "daily_cycle", "status": "recorded",
        "formal_validation_eligible": False, "name": name, "authorization": grant,
        "previous_cycle_id": records[-1]["cycle_id"] if records else None,
        "validation_overlap": list(overlap),
    })


def _materialize(lake, view, warmup, clock, native):
    rows = view["rows"]
    prior, calendar, timely = _eligible(view, warmup, clock)
    cut = research_cut(calendar)
    development, validation = calendar[:cut], calendar[cut:]
    check_shared_cycle_schedule({"warmup": prior, "development": development, "validation": validation}, native)
    kind = view["data_kind"]
    prior_start = (prior or development)[0]
    snapshot = archive_daily_projection(lake, {
        "scope": "development", "data_kind": kind, "status": "completed",
        "dev_calendar": development, "warmup": prior, "clock": clock,
        "price_basis": view["price_basis"], "quality": view["quality"], "units": view["units"],
        "securities": rows["securities"],
        "rows": {table: [r for r in values if prior_start <= r["date"] <= development[-1]]
                 for table, values in timely.items()},
    })
    return {"dev_snapshot_id": snapshot, "warmup": prior, "development": development,
            "validation": validation, "data_kind": kind}


def _checked_projection(data_root, lake, record):
    grant = record["authorization"]
    verify_daily_selection(data_root, grant["build_id"], grant["selection"])
    return load_daily_projection(lake, record["dev_snapshot_id"])


def read_daily_projection(data_root: Path, name: str, cycle_id: str, *, label_from=None, horizon=None) -> dict:
    """Trusted issuance only: never accept a cache ID, Build selector or path as a grant."""
    lake = market_lake(data_root)
    records = daily_records(lake)
    record = next((r for r in records if r["name"] == name and r["cycle_id"] == cycle_id), None)
    if record is None or "universe_version" in record["authorization"]:
        raise ValueError("No matching daily research cycle")
    if label_from is None and horizon is None:
        return _checked_projection(data_root, lake, record)
    days = record["development"]
    if label_from not in days or type(horizon) is not int or horizon < 1:
        raise ValueError("Expected a Discovery label origin and a positive session horizon")
    index = days.index(label_from)
    if index + horizon >= len(days):
        raise ValueError("Label window exceeds Discovery")
    window = days[index:index + horizon + 1]
    view = _checked_projection(data_root, lake, record)
    return {
        **view, "scope": "development_label_window", "label_window": window,
        "dev_calendar": window, "warmup": [],
        "rows": {table: [r for r in rows if window[0] <= r["date"] <= window[-1]]
                 for table, rows in view["rows"].items()},
    }


def run_daily_discovery(data_root: Path, name: str, cycle_id: str, source: str, *, timeout: float = 30):
    """Trusted handoff to the existing restricted research launcher. No private root is granted."""
    from tempfile import TemporaryDirectory

    from prajna_core.contracts.schema import canonical_json, digest
    from prajna_core.data.discovery_workspace import DiscoveryWorkspace, run_discovery

    projection = read_daily_projection(data_root, name, cycle_id)
    identity = digest(projection)
    kind = projection["data_kind"]
    with TemporaryDirectory(prefix="daily-discovery-") as directory:
        root = Path(directory)
        dev = root / "dev_snapshots"
        run = root / "research_runs" / "daily"
        published = root / "knowledge" / "published"
        for path in (dev / identity, run, published):
            path.mkdir(mode=0o700, parents=True)
        (dev / identity / "daily.json").write_text(canonical_json(projection), encoding="ascii")
        workspace = DiscoveryWorkspace(
            dev_snapshots=dev, research_run=run, published=published,
            scope=kind, data_kind=kind, snapshot_id=identity,
        )
        return run_discovery(source, workspace=workspace, timeout=timeout)
