"""Named parameter sweeps over a single verified Development input."""

import json
import re
from dataclasses import asdict, replace
from itertools import product
from math import fsum, prod

from prajna_core.adapters.legacy_v1 import write_text_atomic
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.research_cycles import publish_comparison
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


def run_scan(data, plan, package, checked, policy, receipt, sources, limits):
    """One independent Discovery ledger per combination; only receipts see the operator cycle."""
    runs = data / "research_runs"
    directory = runs / plan["batch"]
    for item in plan["variants"]:
        run = item["research_run"]
        for path in (runs / run, data / "research_receipts" / f"{run}.json"):
            if path.exists() or path.is_symlink():
                raise ValueError("Existing research run or receipt: select a fresh --run")
    directory.mkdir(mode=0o700)
    plan.update(environment_lock=package.environment.key, config_sources=sources, worker_limits=asdict(limits))
    _write(directory / "plan.json", plan)

    def evaluate(item, runner):
        run = item["research_run"]
        selected = replace(package, parameters=item["parameters"])
        comparison = discover_strategy(selected, checked, policy, runner=runner)
        sessions = list(checked.projection.dev_calendar)
        metrics = {
            side: _performance(comparison[side], sessions, policy.initial_cash)
            for side in ("candidate", "benchmark")
        }
        (runs / run).mkdir(mode=0o700)
        record = publish_comparison(data, comparison, {**receipt, **item, "worker": runner.stats}, plan["effective_config"],
                                    sources, selected.environment)
        return {
            **item, "status": "completed", "ledger": f"{run}/comparison.json", **metrics,
            "relative_return": metrics["candidate"]["total_return"] - metrics["benchmark"]["total_return"],
            "research_identity": record["research_identity"], "comparison_digest": record["comparison_digest"],
        }

    def execute(item):
        runner = RestrictedRunner(limits)
        try:
            result = evaluate(item, runner)
        except (ValueError, OSError, RuntimeError) as error:
            result = {**item, "status": "failed", "stage": "strategy_execution", "error": str(error)}
            if isinstance(error, WorkerLimitExceeded):
                result.update(worker_limit=error.detail)
        _write(directory / f"{item['research_run']}.json", {
            "scope": plan["scope"], "data_kind": plan["data_kind"], **result,
        })
        return result

    results = list(map(execute, plan["variants"]))
    failures = [row for row in results if row["status"] == "failed"]
    report = {
        **plan, "status": "partial" if failures else "completed", "completed": len(results) - len(failures),
        "results": results, "failures": failures,
        "sensitivity": {axis: list(_sensitivity(results, axis)) for axis in plan["axes"]},
    }
    _write(directory / "scan.json", report)
    return {**report, "cycle_id": receipt["cycle_id"]}
