"""Named parameter sweeps over a single verified Development input."""

import json
import re
from dataclasses import asdict, fields, replace
from itertools import product
from math import fsum, prod

from prajna_core.adapters.legacy_v1 import write_text_atomic
from prajna_core.adapters.observed_replay import OBSERVED_EXECUTION, OBSERVED_VALUATION
from prajna_core.contracts.schema import canonical_json, digest, json_value
from prajna_core.data.development import OBSERVED_AXIS
from prajna_core.data.research_cycles import find_runs, publish_comparison
from prajna_core.data.scan_schedule import batch_session, capacity, dispatch, remaining, save_batch
from prajna_core.data.strategy_discovery import discover_strategy
from prajna_core.registry import RestrictedRunner
from prajna_core.registry.worker_protocol import WorkerLimitExceeded

_MAX_VARIANTS = 10_000


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate --grid keys")
    return result


def _values(axis):
    if isinstance(axis, dict) and axis.keys() == {"start", "stop", "step"}:
        start, stop, step = (axis[k] for k in ("start", "stop", "step"))
        if (not all(type(v) is int for v in (start, stop, step)) or step <= 0 or stop < start
                or (stop - start) % step or (stop - start) // step >= _MAX_VARIANTS):
            raise ValueError("Use inclusive integer start/stop with a positive step, or an explicit list")
        axis = list(range(start, stop + 1, step))
    if not isinstance(axis, list) or not axis or len({canonical_json(v) for v in axis}) != len(axis):
        raise ValueError("Each scan axis needs a nonempty list of distinct values or an inclusive range")
    return axis


def preview_scan(package, grid, names, batch):
    """Validate all requested combinations without importing or editing the strategy."""
    dimensions = json.loads(grid, object_pairs_hook=_unique)
    if not isinstance(dimensions, dict) or not dimensions or not all(name.strip() for name in dimensions):
        raise ValueError("--grid needs a JSON object mapping parameter names to their values")
    axes = {name: _values(axis) for name, axis in dimensions.items()}
    count = prod(map(len, axes.values()))
    if count > _MAX_VARIANTS or len(batch) > 200:
        raise ValueError("Limit each scan to 10000 variants and the batch name to 200 characters")
    if names is not None and (
        len(names) != count or len(set(names)) != count
        or not all(re.fullmatch("[a-z0-9_-]+", name) for name in names)
    ):
        raise ValueError("--names needs one distinct lower-case nickname per combination")
    variants = []
    for index, values in enumerate(product(*axes.values())):
        overrides = dict(zip(axes, values, strict=True))
        params = package.normalized_parameters(overrides)
        slug = "_".join(f"{key}_{value}" for key, value in overrides.items())
        label = re.sub("[^a-z0-9_-]", "_", slug.lower())[:60]
        variants.append({
            "parameters": params, "research_run": f"{batch}_{index + 1:05d}",
            "variant": names[index] if names else f"{label}_{digest(params)[:10]}",
        })
    return {"status": "planned", "count": count, "axes": list(axes), "variants": variants}


def _performance(account, sessions, initial):
    curve, metrics = account["equity_curve"], account["metrics"]
    if not curve:
        raise ValueError("Missing Discovery ledger")
    observed = "retrospective_nav" in curve[0]
    field = "retrospective_nav" if observed else "nav"
    if (metrics["total_return"] is None or not metrics.get("complete_interval", True)
            or [point["date"] for point in curve] != sessions
            or any(point["nav"] is None or point[field] is None for point in curve)):
        raise ValueError("Incomplete interval: check decisions, valuation and adjustments")
    peak, drawdown = initial, 0.0
    for point in curve:
        peak = max(peak, point[field])
        drawdown = min(drawdown, point[field] / peak - 1)
    # The initial order is not a rebalance. A retry with the same cycle is not a new trigger.
    triggers = {
        (signal.get("purpose"), signal.get("cycle") or signal["date"])
        for signal in account["signals"] if signal.get("purpose") != "initial"
    }
    return {
        "net_value": curve[-1][field], "raw_nav": curve[-1]["nav"], "total_return": metrics["total_return"],
        "max_drawdown": drawdown if observed else metrics["max_drawdown"],
        "turnover": fsum(fill["notional"] for fill in account["fills"]) / initial,
        "trigger_count": len(triggers), "fill_count": len(account["fills"]),
    }


def _sensitivity(results, axis):
    groups = {}
    for row in results:
        value = row["parameters"][axis]
        groups.setdefault(canonical_json(value), (value, []))[1].append(row)
    for value, rows in groups.values():
        valid = [row["candidate"] for row in rows if row["status"] == "completed"]
        yield {
            "value": value, "count": len(rows), "completed": len(valid),
            **{metric: fsum(item[metric] for item in valid) / len(valid) if valid else None
               for metric in ("total_return", "max_drawdown", "turnover", "trigger_count")},
        }


def _write(path, body):
    write_text_atomic(path, canonical_json(body) + "\n", mode=0o600)


def _cache_index(data, plan):
    """Only original operator receipts are hints; an index hit is never sufficient."""
    index = {}
    for path in sorted((data / "research_receipts").glob("*.json")):
        if path.is_symlink() or not path.is_file() or not re.fullmatch("[a-z0-9_-]+", path.stem):
            continue
        try:
            record = json.loads(path.read_bytes())
        except (ValueError, OSError):
            continue
        if (isinstance(record, dict) and isinstance(record.get("scan_identity"), str)
                and record.get("research_run") == path.stem and record.get("reused_from") is None
                and record.get("backtest_completed") is True
                and all(record.get(k) == plan[k] for k in (
                    "scope", "data_kind", "dev_snapshot_id", "strategy_id", "environment_lock",
                ))):
            index.setdefault(record["scan_identity"], []).append(path.stem)
    return index


def _metrics(comparison, sessions, initial):
    if comparison["scoring_sessions"] != sessions:
        raise ValueError("Incorrect Discovery scoring interval")
    return {
        side: _performance(comparison[side], sessions, initial)
        for side in ("candidate", "benchmark")
    }


def _reuse(data, plan, item, sources, sessions, initial):
    for run in sources:
        try:
            records = find_runs(data, plan["strategy_id"], run=run)["runs"]
            if not records:
                continue
            path = data / "research_runs" / run / "comparison.json"
            comparison = json.loads(path.read_bytes())
            if (comparison.get("scan_identity") != item["scan_identity"]
                    or comparison.get("reused_from") is not None or "cycle_id" in comparison
                    or digest(comparison) != records[0]["comparison_digest"]
                    or comparison.get("parameters") != item["parameters"]
                    or comparison.get("effective_config") != plan["effective_config"]):
                continue
            _metrics(comparison, sessions, initial)
            return comparison, {"research_run": run, "comparison_digest": records[0]["comparison_digest"]}
        except (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError):
            # Stale, incomplete or damaged cache entries cannot authorize a reuse.
            continue
    return None, None


def bind_scan(plan, package, policy, limits):
    """Names do not affect execution; the sealed code, effective settings and rules do."""
    options = {
        "manifest": package.manifest.to_json(), "dev_snapshot_id": plan["dev_snapshot_id"],
        "data_kind": plan["data_kind"], "effective_config": plan["effective_config"],
        "policy": {f.name: json_value(getattr(policy, f.name)) for f in fields(policy)},
        "engine": [OBSERVED_EXECUTION, OBSERVED_VALUATION] if plan["effective_config"]["date_axis"] == OBSERVED_AXIS
        else [package.manifest.execution_policy, policy.valuation_policy_version],
        "worker_limits": asdict(limits), "random_seed": 0,
        "environment_lock": package.environment.key,
    }
    for item in plan["variants"]:
        code = package.identity(item["parameters"])
        item["scan_identity"] = digest({**options, "strategy": code.to_json()})


def run_scan(data, plan, package, checked, policy, receipt, sources, limits, *, jobs, resume, maximum):
    """One independent Discovery ledger per combination; only receipts see the operator cycle."""
    plan.update(random_seed=0, environment_lock=package.environment.key, config_sources=sources, worker_limits=asdict(limits))
    if plan["effective_config"]["date_axis"] == OBSERVED_AXIS:
        plan.update(limits=list(checked.projection.quality_metadata["limits"]), opening_eligibility="unverified",
                    return_basis="retrospective_backward_adjusted_holding_endpoint_difference")
    bind_scan(plan, package, policy, limits)
    schedule = capacity(plan["count"], jobs, limits)
    with batch_session(data, plan, receipt["cycle_id"], resume) as (state, path):
        return _run(data, plan, package, checked, policy, {**receipt, "batch_id": state["batch_id"]},
                    sources, limits, state, path, schedule, maximum)


def _run(data, plan, package, checked, policy, receipt, sources, limits, state, path, schedule, maximum):
    runs = data / "research_runs"
    directory = runs / plan["batch"]
    cache = _cache_index(data, plan)
    sessions = list(checked.projection.dev_calendar)

    def evaluate(item, runner, checkpoint):
        run = item["research_run"]
        selected = replace(package, parameters=item["parameters"])
        comparison, reused = _reuse(
            data, plan, item, cache.get(item["scan_identity"], ()), sessions, policy.initial_cash,
        )
        if comparison is None:
            comparison = discover_strategy(selected, checked, policy, runner=runner)
        checkpoint()
        comparison.update(scan_identity=item["scan_identity"], parameters=item["parameters"], reused_from=reused)
        (runs / run).mkdir(mode=0o700)
        try:
            metrics = _metrics(comparison, sessions, policy.initial_cash)
        except ValueError as error:
            # Keep unranked evidence, but never publish a completion receipt for this variant.
            _write(runs / run / "incomplete.json", {**comparison, "status": "incomplete", "variant": item["variant"]})
            return {**item, "status": "failed", "stage": "incomplete_interval", "error": str(error),
                    "ledger": f"{run}/incomplete.json"}
        record = publish_comparison(
            data, comparison, {**receipt, **item, "worker": runner.stats if not reused else {"starts": 0},
                               "reused_from": reused},
            plan["effective_config"], sources, selected.environment,
        )
        return completed(item, record, metrics)

    def completed(item, record, metrics):
        run = item["research_run"]
        return {
            **item, "status": "completed", "ledger": f"{run}/comparison.json", **metrics, "reused_from": record["reused_from"],
            "relative_return": metrics["candidate"]["total_return"] - metrics["benchmark"]["total_return"],
            "research_identity": record["research_identity"], "comparison_digest": record["comparison_digest"],
        }

    def recover(item):
        run = item["research_run"]
        records = find_runs(data, plan["strategy_id"], run=run)["runs"]
        expected = {**item, "batch_id": state["batch_id"], "cycle_id": receipt["cycle_id"],
                    "backtest_completed": True, "environment_lock": plan["environment_lock"],
                    "dev_snapshot_id": plan["dev_snapshot_id"], "scope": plan["scope"], "data_kind": plan["data_kind"]}
        if len(records) != 1 or any(records[0].get(k) != v for k, v in expected.items()):
            raise ValueError("Discovery receipt does not match the original batch plan")
        comparison = json.loads((runs / run / "comparison.json").read_bytes())
        if digest(comparison) != records[0]["comparison_digest"] or "cycle_id" in comparison:
            raise ValueError("Discovery comparison changed during recovery")
        return completed(item, records[0], _metrics(comparison, sessions, policy.initial_cash))

    def execute(item, checkpoint):
        runner = RestrictedRunner(limits, on_decision=checkpoint)
        try:
            result = evaluate(item, runner, checkpoint)
        except (ValueError, OSError, RuntimeError) as error:
            result = {**item, "status": "failed", "stage": "strategy_execution", "error": str(error)}
            if isinstance(error, WorkerLimitExceeded):
                result.update(worker_limit=error.detail)
        _write(directory / f"{item['research_run']}.json", {
            "scope": plan["scope"], "data_kind": plan["data_kind"], **result,
        })
        return result

    done, waiting = remaining(data, plan, state, recover)
    selected = waiting[:maximum]
    state.update(attempt=state["attempt"] + 1, state="running", schedule=schedule, completed=len(done))
    state.update(session_count=len(sessions), last_decision_date=None)
    attempts, cancelled = dispatch(selected, state, path, execute)
    for row in attempts:
        done[row["research_run"]] = row
    for item in waiting:
        done.setdefault(item["research_run"], {**item, "status": "queued"})
    results = [done[run] for run in state["runs"]]
    count = sum(row["status"] == "completed" for row in results)
    failures = [row for row in results if row["status"] == "failed"]
    status = "paused" if len(selected) < len(waiting) else "partial" if failures else "completed"
    if cancelled and count + len(failures) < plan["count"]:
        status = "cancelled"
    report = {
        **plan, "schedule": schedule, "status": status, "completed": count,
        "results": results, "failures": failures, "reused": sum(bool(r.get("reused_from")) for r in results),
        "sensitivity": {axis: list(_sensitivity(results, axis)) for axis in plan["axes"]},
    }
    _write(directory / "scan.json", report)
    state.update(state=status, completed=count)
    save_batch(path, state)
    return {**report, "cycle_id": receipt["cycle_id"]}
