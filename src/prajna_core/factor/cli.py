"""Operator-only factor registry; registration never runs submitted code."""

import argparse
import json

from prajna_core.data.calendar_preview import unique_sample_keys
from prajna_core.data.cli import SingleSourceOption
from prajna_core.factor.expression import expression_preview
from prajna_core.factor.registry import change, resolve_factor, resume_study, start_study, versions
from prajna_core.workspace import resolve_workspace


def _object(raw):
    value = json.loads(raw, object_pairs_hook=unique_sample_keys)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _run(args):
    roots = resolve_workspace(args.workspace)
    if args.command == "resume":
        return resume_study(roots, args.study, strategy_id=args.for_strategy)
    selection = {"strategy_id": args.for_strategy, "namespace": args.scope}
    if args.command == "versions":
        return versions(roots, args.factor, **selection)
    if args.command in ("resolve", "start", "expression"):
        selection.update(version=args.version, parameters=None if args.parameters is None else _object(args.parameters))
        if args.command == "start":
            return start_study(roots, args.factor, hypothesis=args.hypothesis, **selection)
        resolution = resolve_factor(roots, args.factor, **selection)
        if args.command == "expression":
            return expression_preview(resolution, None if args.sample is None else _object(args.sample))
        return resolution
    selection["namespace"] = args.scope or "workspace"
    if args.command == "deprecate":
        return change(roots, args.factor, deprecate=args.version, **selection)
    if args.command == "alias":
        return change(roots, args.factor, alias=args.alias, **selection)
    return change(roots, args.factor, definition=_object(args.definition),
                  previous=getattr(args, "previous", None), **selection)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="prajna-factor")
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("resolve", "register", "upgrade", "alias", "deprecate", "versions", "start", "resume", "expression"):
        command = commands.add_parser(action, allow_abbrev=False)
        command.register("action", None, SingleSourceOption)
        command.add_argument("--workspace")
        command.add_argument("--for-strategy")
        if action == "resume":
            command.add_argument("--study", required=True)
            continue
        command.add_argument("--factor", required=True)
        command.add_argument("--scope", choices=("builtin", "workspace", "strategy"))
        if action in ("deprecate", "resolve", "start", "expression"):
            command.add_argument("--version", required=action == "deprecate")
        if action == "expression":
            command.add_argument("--sample", metavar="JSON")
        if action == "start":
            command.add_argument("--hypothesis")
        if action in ("resolve", "start", "expression"):
            command.add_argument("--parameters", metavar="JSON")
        elif action == "alias":
            command.add_argument("--alias", required=True)
        elif action in ("register", "upgrade"):
            if action == "upgrade":
                command.add_argument("--previous", required=True)
            command.add_argument("--definition", required=True, metavar="JSON")
    args = parser.parse_args(argv)
    try:
        report = _run(args)
    except (ValueError, OSError, RuntimeError, OverflowError, SyntaxError) as error:
        print(json.dumps({"status": "blocked", "error": str(error)}))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0
