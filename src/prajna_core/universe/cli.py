"""Operator entry point. Only a checked export crosses the research boundary."""

import argparse
import csv
import json
from pathlib import Path

import pyarrow as pa

from prajna_core.data.cli import SingleSourceOption
from prajna_core.data.daily_builds import DailyBuildScopeError
from prajna_core.data.daily_cycles import CycleProtectionError
from prajna_core.universe.analysis import analyze_universe
from prajna_core.universe.cycles import bind_universe, export_universe
from prajna_core.universe.definitions import create_definition, read_definition
from prajna_core.universe.plans import plan_universe
from prajna_core.workspace.roots import resolve_workspace


def _parse(argv):
    parser = argparse.ArgumentParser(prog="prajna-universe")
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("create", "version", "analyze", "bind", "export", "assess", "plan"):
        command = commands.add_parser(action, allow_abbrev=False)
        command.register("action", None, SingleSourceOption)
        command.add_argument("--workspace")
        command.add_argument("--data-root")
        if action in ("analyze", "bind", "export", "assess", "plan"):
            command.add_argument("--for-strategy")
        if action == "analyze":
            command.add_argument("--name", required=True)
            command.add_argument("--cycle", required=True)
            command.add_argument("--dates", nargs="+", required=True)
            command.add_argument("--symbol")
            command.add_argument("--compare-name")
            command.add_argument("--compare-cycle")
            command.add_argument("--compare-strategy")
            continue
        if action in ("bind", "export", "assess", "plan"):
            command.add_argument("--name", required=True)
        if action in ("export", "assess"):
            command.add_argument("--cycle", required=True)
            command.add_argument("--date", required=action == "assess")
            if action == "assess":
                command.add_argument("--coverage", choices=("declared", "full_market"), required=True)
            continue
        if action == "plan":
            command.add_argument("--cycle", required=True)
            command.add_argument("--date", required=True)
            command.add_argument("--held", nargs="+")
            continue
        if action == "bind":
            command.add_argument("--plan-policy", metavar="JSON")
            command.add_argument("--build", required=True)
            command.add_argument("--signal-cutoff")
            command.add_argument("--capital", type=Path)
            command.add_argument("--capital-sha256")
            command.add_argument("--industry-snapshot")
            command.add_argument("--cap-bands", nargs="+", metavar="CNY")
        command.add_argument("--universe", required=True)
        if action == "create":
            rule = command.add_mutually_exclusive_group(required=True)
            rule.add_argument("--selection", metavar="JSON")
            command.add_argument("--pipeline", metavar="JSON")
            rule.add_argument("--history", type=Path)
            command.add_argument("--sha256")
            command.add_argument("--collected-at")
            command.add_argument("--data-kind", choices=("synthetic", "real", "replay"))
            command.add_argument("--license")
            command.add_argument("--source")
            rule.add_argument("--symbols", nargs="+")
            rule.add_argument("--market", choices=("cn_main_board", "cn_main_board_filtered", "cn_etf", "cn_all"))
            command.add_argument("--description")
        else:
            command.add_argument("--version", required=True)
    return parser.parse_args(argv)


def main(argv=None):
    args = _parse(argv)
    try:
        roots = resolve_workspace(args.workspace, data_root=args.data_root)
        if args.command == "create":
            report = create_definition(roots, args.universe, symbols=args.symbols,
                                       market=args.market, selection=args.selection, pipeline=args.pipeline,
                                       description=args.description or "",
                                       history=args.history, expected=args.sha256, collected_at=args.collected_at,
                                       source=args.source, license_ref=args.license, data_kind=args.data_kind)
        elif args.command == "analyze":
            report = analyze_universe(roots, args.name, args.cycle, args.dates, symbol=args.symbol,
                                      compare_name=args.compare_name, compare_cycle=args.compare_cycle,
                                      strategy_id=args.for_strategy, compare_strategy=args.compare_strategy)
        elif args.command == "bind":
            clock = args.signal_cutoff if args.signal_cutoff is not None else "15:31"
            report = bind_universe(roots, args.universe, args.version, args.name, args.build, clock,
                                   plan_policy_json=args.plan_policy,
                                   capital=args.capital, capital_sha256=args.capital_sha256,
                                   industry_snapshot=args.industry_snapshot, cap_bands=args.cap_bands,
                                   strategy_id=args.for_strategy)
        elif args.command == "assess":
            from prajna_core.universe.assessment import assess_universe

            report = assess_universe(roots, args.name, args.cycle, args.date, args.coverage,
                                     strategy_id=args.for_strategy)
        elif args.command == "export":
            report = export_universe(roots, args.name, args.cycle, day=args.date, strategy_id=args.for_strategy)
        elif args.command == "plan":
            report = plan_universe(roots, args.name, args.cycle, args.date, args.held or [], strategy_id=args.for_strategy)
        else:
            report = read_definition(roots, args.universe, args.version)
    except (OSError, ValueError, RuntimeError, csv.Error, pa.ArrowException) as error:
        if args.command in ("export", "analyze", "assess", "plan"):
            reason = "Unavailable or unauthorized Discovery membership"
        elif args.command == "bind" and isinstance(error, (CycleProtectionError, DailyBuildScopeError)):
            # A shared protection conflict is not a distinct public bind diagnosis.
            reason = "Membership outside authorized Build"
        else:
            reason = str(error)
        print(json.dumps({"status": "blocked", "error": reason}))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0
