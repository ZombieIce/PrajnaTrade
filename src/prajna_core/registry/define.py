"""Preview a daily ETF Strategy Package; write only after explicit confirmation."""

import argparse
import json
import re
import shutil
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from prajna_core.contracts import DataRequirement, MonthlyEqualWeightBenchmark, StrategyManifest
from prajna_core.display import daily_report_json
from prajna_core.workspace import resolve_workspace

from . import threshold
from .defaults import (
    CASH_SETTINGS,
    PLATFORM,
    STRATEGY_DEFAULTS,
    default_benchmark,
    resolve_defaults,
)
from .packages import load_package, scan_packages, strategies_root

STARTER_DECISION = '''"""Cash-only starting point; replace during Development-only Discovery."""

from prajna_core.contracts import TargetAllocationIntent


def decide(context, strategy_state, params):
    return TargetAllocationIntent(weights={"CASH": 1}), strategy_state
'''


def define_manifest(
    universe: Sequence[str],
    frequency: str,
    *,
    strategy_id: str = "etf_daily",
    benchmark: str | MonthlyEqualWeightBenchmark | None = None,
    date_axis: str = PLATFORM["date_axis"],
) -> StrategyManifest:
    """Declare automatic acquisition history, not a strategy lookback or warmup."""
    if not re.fullmatch(r"[a-z][a-z0-9_]*", strategy_id):
        raise ValueError("strategy_id must use lowercase letters, digits and underscores")
    if frequency != "1d":
        raise ValueError("Define currently supports daily ETF frequency '1d' only")
    requirement = DataRequirement(
        universe=universe,
        market="cn_etf",
        data_kinds=["bars", "status", "corporate_actions"],
        frequency=frequency,
        price_basis="unadjusted",
        history_range=PLATFORM["history_range"],
        date_axis=date_axis,
    )
    if isinstance(benchmark, str) and benchmark not in requirement.universe:
        raise ValueError("The benchmark must be declared in the ETF pool")
    return StrategyManifest(
        strategy_id=strategy_id,
        market="cn_etf",
        data_requirements=[requirement],
        warmup_sessions=0,
        history_requirements={},
        benchmark=default_benchmark(requirement.universe) if benchmark is None else benchmark,
        plugin_entrypoint="strategy.decision:decide",
        parameter_schema={"type": "object", "additionalProperties": False},
        execution_policy="actual-open-lot-v1",
        schedule_policy={},
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", help="Outer research workspace")
    parser.add_argument("--strategies-root", help="Existing external Strategy Workspace")
    parser.add_argument("--pool", nargs="+", required=True, help="Space-separated ETF symbols")
    parser.add_argument("--frequency", help="Daily ETF bars: 1d")
    parser.add_argument("--strategy-config", type=Path, help="JSON overrides for this new strategy")
    parser.add_argument("--date-axis", choices=("authority", "observed_union"))
    for key in CASH_SETTINGS:
        parser.add_argument("--" + key.replace("_", "-"), type=float)
    parser.add_argument("--strategy-id", default="etf_daily")
    parser.add_argument("--benchmark", nargs="+", help="One benchmark symbol, or multiple for monthly equal weight")
    parser.add_argument("--threshold-example", type=Path, help="Reviewed examples/threshold directory for fixed ETF Discovery")
    parser.add_argument("--brief", help="Optional editable research brief text")
    parser.add_argument("--confirm", action="store_true", help="Create the previewed package")
    args = parser.parse_args(argv)
    try:
        if args.strategies_root is not None and not args.strategies_root.strip():
            raise ValueError("--strategies-root must name an existing external directory")
        workspace = resolve_workspace(args.workspace, strategies_root=args.strategies_root)
        root = strategies_root(workspace.strategies)
        request = {key: vars(args)[key] for key in (*CASH_SETTINGS, "frequency", "date_axis")
                   if vars(args)[key] is not None}
        if args.threshold_example and args.date_axis is None:
            request["date_axis"] = "authority"
        if args.benchmark is not None:
            request["benchmark"] = args.benchmark[0] if len(args.benchmark) == 1 else args.benchmark
        strategy = json.loads(args.strategy_config.read_text(encoding="utf-8")) if args.strategy_config else {}
        config, sources = resolve_defaults(workspace.root, pool=args.pool, strategy=strategy, request=request)
        benchmark = config["benchmark"]
        if isinstance(benchmark, dict):
            benchmark = MonthlyEqualWeightBenchmark.from_json(benchmark)
        manifest = define_manifest(args.pool, config["frequency"], strategy_id=args.strategy_id,
                                   benchmark=benchmark, date_axis=config["date_axis"])
        # Keep the historical authority wire digest on contracts, not in new editable packages.
        declaration = manifest.to_json()
        declaration["data_requirements"][0]["date_axis"] = config["date_axis"]
        decision = STARTER_DECISION
        strategy_note = {"strategy": "strategy_code (cash-only starter)"}
        if example := args.threshold_example:
            decision, fields = threshold.example_files(example, manifest)
            declaration.update(fields)
            strategy_note = {"strategy": "fixed_etf_thresholds", "thresholds_pct": threshold.THRESHOLDS}
        destination = root / manifest.strategy_id
        if (
            destination.exists()
            or destination.is_symlink()
            or any(
                package.manifest.strategy_id == manifest.strategy_id
                for package in scan_packages(root)
            )
        ):
            raise ValueError(f"Strategy Package already exists: {manifest.strategy_id}")
        files = {
            "manifest.yaml": yaml.safe_dump(declaration, sort_keys=False),
            "strategy/decision.py": decision,
        }
        overrides = {key: config[key] for key in CASH_SETTINGS if sources[key] in {"request", "strategy"}}
        if overrides:
            files[STRATEGY_DEFAULTS] = json.dumps(overrides, sort_keys=True) + "\n"
        if args.brief is not None:
            files["brief.md"] = args.brief.rstrip() + "\n"
        if args.confirm:
            with TemporaryDirectory(prefix=".prajna-define-", dir=root) as temporary:
                staged = Path(temporary) / manifest.strategy_id
                (staged / "strategy").mkdir(parents=True)
                for name, content in files.items():
                    (staged / name).parent.mkdir(exist_ok=True)
                    (staged / name).write_text(content, encoding="utf-8")
                load_package(staged)
                shutil.copytree(staged, destination)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(
        daily_report_json(
            {
                "status": "created" if args.confirm else "preview",
                "manifest": declaration,
                "effective_config": config,
                "config_sources": sources,
                "files": sorted(files),
                "rebalance": {
                    **strategy_note,
                    "benchmark": ("buy_and_hold" if isinstance(manifest.benchmark, str)
                                  else manifest.benchmark.schedule_version),
                },
                "feasibility": {
                    "capability": "daily_etf",
                    "coverage": "unknown",
                    "available_history": "unknown",
                    "reason": (
                        "No market evidence was read. Use an authorized frozen native ETF cycle."
                        if args.threshold_example else
                        "No market evidence was read. Available dates and coverage require "
                        "evidence-based automatic history resolution by prajna-data."
                    ),
                },
            },
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
