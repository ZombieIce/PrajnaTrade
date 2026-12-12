"""Resolve mutable daily research settings; never reinterpret archived contracts."""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

import yaml

from prajna_core.contracts import MonthlyEqualWeightBenchmark
from prajna_core.contracts.schema import number

from .packages import StrategyPackage

PLATFORM = {
    "frequency": "1d", "history_range": "auto", "date_axis": "observed_union",
    "provider": "a-stock-data", "execution": "next_session_open", "lot_size": 100,
    "initial_cash": 1_000_000, "transaction_cost_bps": 5, "slippage_bps": 5,
}
CASH_SETTINGS = ("initial_cash", "transaction_cost_bps", "slippage_bps")
STRATEGY_DEFAULTS = "config/defaults.json"


def default_benchmark(pool: Sequence[str]) -> str | MonthlyEqualWeightBenchmark:
    return pool[0] if len(pool) == 1 else MonthlyEqualWeightBenchmark(constituents=pool)


def workspace_defaults(root: Path) -> dict:
    path = root / ".prajna/defaults.json"
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Workspace defaults cannot be a symlink")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def resolve_defaults(
    root: Path, *, pool: Sequence[str], strategy: Mapping, request: Mapping,
) -> tuple[dict, dict]:
    """Resolve by field presence, not truthiness. Benchmark members are unordered."""
    values = dict(PLATFORM, benchmark=default_benchmark(pool))
    sources = dict.fromkeys(values, "platform")
    for origin, layer in (("workspace", workspace_defaults(root)), ("strategy", strategy), ("request", request)):
        if not isinstance(layer, Mapping) or layer.keys() - {*CASH_SETTINGS, "date_axis", "benchmark", "frequency"}:
            raise ValueError(f"Invalid {origin} defaults: expected a JSON object of supported settings")
        values.update(layer)
        sources.update(dict.fromkeys(layer, origin))
    if number(values["initial_cash"], "initial_cash") <= 0:
        raise ValueError("initial_cash must be positive")
    for field in ("transaction_cost_bps", "slippage_bps"):
        if not 0 <= number(values[field], field) < 10_000:
            raise ValueError(f"Invalid {field}")
    if values["date_axis"] not in ("authority", "observed_union"):
        raise ValueError("Unsupported date_axis")
    benchmark = values["benchmark"]
    if isinstance(benchmark, list):
        benchmark = MonthlyEqualWeightBenchmark(constituents=benchmark)
    elif isinstance(benchmark, Mapping):
        benchmark = MonthlyEqualWeightBenchmark.from_json(benchmark)
    if isinstance(benchmark, MonthlyEqualWeightBenchmark):
        if not set(benchmark.constituents) <= set(pool):
            raise ValueError("Benchmark constituents must be declared in the ETF pool")
        values["benchmark"] = benchmark.to_json()
    elif not isinstance(benchmark, str) or benchmark not in pool:
        raise ValueError("The benchmark must be declared in the ETF pool")
    return values, sources


def package_defaults(root: Path, package: StrategyPackage, request: Mapping) -> tuple[dict, dict]:
    """Resolve a new request from sealed package bytes; archive replay never calls this."""
    manifest = package.manifest
    requirements = manifest.data_requirements
    first = requirements[0]
    strategy = json.loads(package.sources.get(STRATEGY_DEFAULTS, b"{}"))
    if not isinstance(strategy, dict) or strategy.keys() - set(CASH_SETTINGS):
        raise ValueError(f"Invalid {STRATEGY_DEFAULTS}: expected strategy cash settings")
    strategy.update(benchmark=manifest.to_json()["benchmark"], frequency=first.frequency)
    # The contract intentionally canonicalizes explicit authority and legacy
    # omission identically. Only a *new request* needs to distinguish them.
    raw = yaml.safe_load(package.sources["manifest.yaml"])["data_requirements"]
    if "date_axis" in raw[0]:
        strategy["date_axis"] = first.date_axis
    values, sources = resolve_defaults(
        root, pool=[s for item in requirements for s in item.universe], strategy=strategy, request=request,
    )
    values["history_range"] = first.to_json()["history_range"]
    sources["history_range"] = "strategy"
    return values, sources
