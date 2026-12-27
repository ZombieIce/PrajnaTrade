"""Private operator grants over frozen synthetic daily cycles. No caller-supplied data windows."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_builds import daily_fields, daily_selection, read_build_manifest
from prajna_core.data.daily_cycles import daily_records
from prajna_core.data.daily_package import check_publication_origin, package_instant
from prajna_core.data.market_versions import (
    discovery_pins,
    load_daily_projection,
    market_lake,
    read_daily_version_header,
    verify_projection_pins,
)
from prajna_core.factor.expression import expression_preview
from prajna_core.factor.python import run_python, verify_python_binding
from prajna_core.factor.registry import checked_strategy_package, resume_study
from prajna_core.factor.storage import checked_file, publish, study_archive
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff
from prajna_core.workspace.setup import owner_workspace_reference
from prajna_core.workspace.storage import validate_private_directory
from prajna_core.workspace.upgrade import safe_directory

NATIVE_GRANT_SCHEMA = "native-fixed-grant-v1"

_POLICY = {
    "scope": "fixed_discovery", "data_kind": "synthetic", "grade_cap": "L3", "restriction": "仅探索 · 合成样本，不证明真实历史可得性",
    "formal_validation_eligible": False, "shadow_eligible": False, "price_basis": "unadjusted",
}


@dataclass(frozen=True)
class FixedBinding:
    grant: dict
    study: dict
    cycle: dict
    version: dict
    members: list[str]


def check_workspace(roots, grant):
    if grant.get("workspace_ref") != owner_workspace_reference(roots):
        raise ValueError("Fixed grant is not authorized for this workspace")


def _archive_group(roots, group):
    path = study_archive(roots) / group
    safe_directory(path)
    validate_private_directory(path)
    return path


def _directory(roots, group, *, create=False):
    return legacy_v1.store_root(_archive_group(roots, group), create=create)


def list_keys(roots, group):
    """Enumerate immutable receipt keys only within the checked private archive."""
    directory = _archive_group(roots, group)
    if not directory.exists():
        return []
    return [checked_file(path).name for path in sorted(directory.iterdir())
            if re.fullmatch(r"[0-9a-f]{64}", path.name)]


def record(roots, group, body, *, checkpoint=None):
    if checkpoint is not None:
        checkpoint()
    # Separate namespaces: a result digest supplied as a grant never even opens a result.
    directory = _directory(roots, group, create=True)
    checked_file(directory / ".writer.lock")
    with legacy_v1.writer_lock(directory):
        return publish(directory, body, before_archive=checkpoint)


def lookup(roots, group, key):
    directory = _directory(roots, group)
    path = checked_file(directory / sha256_text(key, group))
    return json.loads(legacy_v1.checked_bytes(path, key, group))


def live(expires_at):
    if datetime.now(UTC) >= package_instant(expires_at, "expires_at"):
        raise ValueError("Expired fixed Discovery grant")


def _cycle(data, args):
    cycle = next((r for r in daily_records(market_lake(data))
                  if r["name"] == args.name and r["cycle_id"] == args.cycle), None)
    if (not cycle or cycle["scope"] != "daily_cycle" or cycle["data_kind"] != "synthetic"
            or cycle["formal_validation_eligible"] is not False
            or cycle["authorization"].keys() != {"build_id", "selection", "warmup_sessions", "clock"}):
        raise ValueError("Expected an authorized fixed synthetic cycle")
    auth = cycle["authorization"]
    build = read_build_manifest(data, auth["build_id"])
    if (build["schema"] != "cn-daily-build-v1" or build["universe"]["type"] != "fixed"
            or build["data_kind"] != "synthetic" or build["price_basis"] != "unadjusted"
            or build["quality"] != "unassessed" or build["formal_validation_eligible"] is not False
            or daily_selection(build, **auth["selection"]) != auth["selection"]):
        raise ValueError("Unsupported fixed Build")
    version = read_daily_version_header(data, build["version_id"])
    check_publication_origin(version, "synthetic")
    if ("source_sha256s" in version or "directory_basis" in version
            or version["source"] != "prajna-synthetic-fixture" or version["license"]["reference"] != "fixture-v1"
            or "acquisition" in version or any("clock_id" in p for p in version["partitions"])):
        raise ValueError("Only independent synthetic imports with original per-row clocks")
    return cycle, build, version


def calculation_plan(roots, study, lock):
    resolved = study["resolution"]
    definition = resolved["definition"]
    if definition["output"]["shape"] != "Asset":
        raise ValueError("Expected a fixed Asset calculation")
    if definition["kind"] == "python":
        execution = verify_python_binding(roots, resolved, lock)
        return definition["inputs"], definition["history"], execution
    if lock is not None:
        raise ValueError("Unexpected Python environment")
    plan = expression_preview(resolved, upstream=study.get("upstream"))["plan"]
    history = plan["history"] if definition["history"] == "infer" else definition["history"]
    return plan.get("inputs", definition["inputs"]), history, digest(plan)


def _binding(roots, args, symbol, day, expiry, lock, workspace_ref):
    live(expiry)
    study = resume_study(roots, args.study, strategy_id=args.for_strategy)
    package = checked_strategy_package(roots, args.for_strategy).manifest
    cycle, build, version = _cycle(roots.data, args)
    auth = cycle["authorization"]
    if ({"signal_cutoff", "signal_timezone"} & package.schedule_policy.keys()
            and observed_signal_clock(package.schedule_policy) != auth["clock"]):
        raise ValueError("Explicit strategy signal clock differs from the frozen daily cycle")
    selection = auth["selection"]
    days = cycle["development"]
    if day not in days or symbol not in selection["symbols"] or package.strategy_id != args.for_strategy:
        raise ValueError("Expected a fixed Discovery member and decision session")
    allowed = [r for r in package.data_requirements if r.frequency in ("1d", "daily")
               and r.price_basis == "unadjusted" and {"bars", "status"} <= set(r.data_kinds)
               and (r.history_range == "auto" or (r.history_range.start <= (cycle["warmup"] or days)[0]
                                                  and days[-1] <= r.history_range.end))]
    members = sorted(set(selection["symbols"]) & {s for r in allowed for s in r.universe})
    kind = {"cn_etf": "etf", "cn_a_share_main_board": "stock"}.get(package.market)
    fields = selection["fields"]
    inputs, history, execution = calculation_plan(roots, study, lock)
    if (not kind or symbol not in members or set(fields) != daily_fields(kind, fields)
            or {"open", "etf_open"} & inputs.keys()
            or not (inputs.keys() | {"suspended"}) <= set(fields)
            or any(build["units"][name] != spec["unit"] for name, spec in inputs.items())
            or not 1 <= history <= 4096):
        raise ValueError("Missing fixed strategy, history or field permission")
    decisions = cycle["warmup"] + days[:days.index(day) + 1]
    pin = study["resolution"]
    sessions = decisions[-history:]
    grant = {
        **_POLICY, "schema": "fixed-grant-v1", "purpose": "discovery_decision",
        "name": args.name, "cycle_id": args.cycle, "build_id": auth["build_id"],
        "version_id": build["version_id"], "evidence_id": version["package_sha256"],
        "projection_id": cycle["dev_snapshot_id"], "source": version["source"], "license": version["license"],
        "workspace_ref": workspace_ref, "strategy_id": args.for_strategy, "study_id": args.study,
        "manifest_id": digest(package.to_json()),
        "symbol": symbol, "kind": kind, "version": pin["version"], "parameters": pin["parameters"],
        "calculation_id": pin["calculation_id"], "execution_id": execution, "environment_lock": lock,
        "partition_index_id": digest(discovery_pins(version, sessions)),
        "selection_id": digest(selection), "membership_id": build["membership_id"],
        "calendar_id": build["calendar_id"], "security_id": build["security_id"],
        "session": day, "sessions": sessions, "inputs": inputs, "history": history,
        "decision_at": observed_signal_cutoff(day, auth["clock"]).isoformat(),
        "discovery_end": observed_signal_cutoff(days[-1], auth["clock"]).isoformat(),
        "expires_at": expiry,
    }
    return FixedBinding(grant, study, cycle, version, members)


def authorize(roots, args):
    if args.symbol is None:
        raise ValueError("The independent synthetic cycle requires --symbol")
    grant = _binding(roots, args, args.symbol, args.session, args.expires_at, args.environment_lock,
                     owner_workspace_reference(roots)).grant
    return {**grant, "grant_id": record(roots, "decisions", grant), "status": "authorized"}


def permitted(roots, args, key, *, saved=None):
    grant = lookup(roots, "decisions", key) if saved is None else saved
    check_workspace(roots, grant)
    binding = _binding(roots, args, grant["symbol"], grant["session"], grant["expires_at"],
                       grant["environment_lock"], grant["workspace_ref"])
    if digest(binding.grant) != key:
        raise ValueError("Fixed authorization mismatch")
    return binding


def checked_pins(grant, cycle, version, sessions):
    pins = discovery_pins(version, sessions)
    if (cycle["cycle_id"] != grant["cycle_id"] or cycle["dev_snapshot_id"] != grant["projection_id"]
            or digest(version) != grant["version_id"] or digest(pins) != grant["partition_index_id"]
            or not set(sessions) <= set(cycle["warmup"] + cycle["development"])):
        raise ValueError("Mismatched Discovery partition index")
    return pins


def project(roots, grant, cycle, version):
    """Operator only. Narrow the already split #227 snapshot before any computation."""
    def checkpoint():
        live(grant["expires_at"])

    if grant["purpose"] != "discovery_decision":
        raise ValueError("Expected a decision projection")
    symbols = {grant["symbol"]}
    sessions = grant["sessions"]
    fields = grant["inputs"].keys() | {"suspended"}
    pins = checked_pins(grant, cycle, version, sessions)
    verify_projection_pins(roots.data, pins, checkpoint)
    checkpoint()
    view = load_daily_projection(market_lake(roots.data), cycle["dev_snapshot_id"])
    kinds = {s["symbol"]: s["security_type"] for s in view["securities"]}
    if (view["scope"] != "development" or view["data_kind"] != "synthetic"
            or view["clock"] != cycle["authorization"]["clock"] or view["price_basis"] != grant["price_basis"]
            or view["dev_calendar"] != cycle["development"] or view["warmup"] != cycle["warmup"]
            or any(kinds.get(s) != grant["kind"] for s in symbols)):
        raise ValueError("Mismatched fixed projection")
    result = {}
    for table, rows in view["rows"].items():
        for row in rows:
            day, symbol = row["date"], row["symbol"]
            if day not in sessions or symbol not in symbols:
                continue
            if pins[day][table] is None:
                raise ValueError("Unbound Discovery projection row")
            for field in fields & row.keys():
                value = row[field]
                stamp = row.get("field_available_at", {}).get(field, row["available_at"])
                if package_instant(stamp, "available_at") > observed_signal_cutoff(day, view["clock"]):
                    raise ValueError("Late daily field")
                result[symbol, day, field] = (float(value) if isinstance(value, str) else value, stamp)
    return result


def _compute(roots, grant, study, sample, statuses, before_window):
    resolved = study["resolution"]
    if len(sample["sessions"]) < grant["history"]:
        return None, "warmup"
    if resolved["definition"]["kind"] == "expression":
        result = expression_preview(resolved, dict(sample, quote_status=statuses), upstream=study.get("upstream"))
        row = result["rows"][-1]
        return row["value"], row["reason"]
    for state in statuses:
        if state != "observed":
            return None, state
    for key, column in sample["fields"].items():
        if None in column:
            return None, "missing_input:" + key
    return run_python(roots, resolved, grant["environment_lock"], sample, before_window=before_window)["value"], None


def receipt(roots, grant, result):
    live(grant["expires_at"])
    body = {**grant, **result, "schema": "fixed-receipt-v1", "grant_id": digest(grant)}
    return {**body, "receipt_id": record(roots, "receipts", body)}


def calculate_window(roots, grant, study, values, symbol, *, before_compute=None):
    days = grant["sessions"]

    def column(field):
        return [values.get((symbol, day, field), (None,))[0] for day in days]

    statuses = [{None: "missing", True: "suspended", False: "observed"}[v] for v in column("suspended")]
    sample = {"scope": "synthetic", "sessions": days, "fields": {k: column(k) for k in grant["inputs"]}}
    if before_compute is None:
        live(grant["expires_at"])
    else:
        before_compute()
    value, reason = _compute(roots, grant, study, sample, statuses, before_compute)
    return {"status": "computed" if reason is None else "missing", "value": value, "reason": reason,
            "window_digest": digest({"sample": sample, "status": statuses})}


def evaluate(roots, args, grant):
    binding = permitted(roots, args, args.grant, saved=grant)
    values = project(roots, grant, binding.cycle, binding.version)
    return receipt(roots, grant, calculate_window(roots, grant, binding.study, values, grant["symbol"]))
