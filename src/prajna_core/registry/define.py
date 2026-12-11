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
from prajna_core.workspace import resolve_workspace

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
        history_range="auto",
    )
    if isinstance(benchmark, str) and benchmark not in requirement.universe:
        raise ValueError("The benchmark must be declared in the ETF pool")
    return StrategyManifest(
        strategy_id=strategy_id,
        market="cn_etf",
        data_requirements=[requirement],
        warmup_sessions=0,
        history_requirements={},
        benchmark=requirement.universe[0] if benchmark is None else benchmark,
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
    parser.add_argument("--frequency", required=True, help="Daily ETF bars: 1d")
    parser.add_argument("--strategy-id", default="etf_daily")
    parser.add_argument("--benchmark", nargs="+", help="One benchmark symbol, or multiple for monthly equal weight")
    parser.add_argument("--brief", help="Optional editable research brief text")
    parser.add_argument("--confirm", action="store_true", help="Create the previewed package")
    args = parser.parse_args(argv)
    try:
        if args.strategies_root is not None and not args.strategies_root.strip():
            raise ValueError("--strategies-root must name an existing external directory")
        workspace = resolve_workspace(args.workspace, strategies_root=args.strategies_root)
        root = strategies_root(workspace.strategies)
        benchmark = None
        if args.benchmark is not None:
            benchmark = (args.benchmark[0] if len(args.benchmark) == 1 else
                         MonthlyEqualWeightBenchmark(constituents=args.benchmark))
        manifest = define_manifest(args.pool, args.frequency, strategy_id=args.strategy_id, benchmark=benchmark)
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
            "manifest.yaml": yaml.safe_dump(manifest.to_json(), sort_keys=False),
            "strategy/decision.py": STARTER_DECISION,
        }
        if args.brief is not None:
            files["brief.md"] = args.brief.rstrip() + "\n"
        if args.confirm:
            with TemporaryDirectory(prefix=".prajna-define-", dir=root) as temporary:
                staged = Path(temporary) / manifest.strategy_id
                (staged / "strategy").mkdir(parents=True)
                for name, content in files.items():
                    (staged / name).write_text(content, encoding="utf-8")
                load_package(staged)
                shutil.copytree(staged, destination)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(
        json.dumps(
            {
                "status": "created" if args.confirm else "preview",
                "manifest": manifest.to_json(),
                "files": sorted(files),
                "feasibility": {
                    "capability": "daily_etf",
                    "coverage": "unknown",
                    "available_history": "unknown",
                    "reason": (
                        "No market evidence was read. Available dates and coverage require "
                        "evidence-based automatic history resolution by prajna-data."
                    ),
                },
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
