"""Operator registry; custom code runs only via an explicit restricted command."""

import argparse
import json

from prajna_core.data.calendar_preview import unique_sample_keys
from prajna_core.data.cli import SingleSourceOption
from prajna_core.factor.alignment import align_sample
from prajna_core.factor.expression import expression_preview, preview_coverage
from prajna_core.factor.labels import label_preview
from prajna_core.factor.python import prepare_python, run_python
from prajna_core.factor.registry import (
    change,
    resolve_factor,
    resolve_upstream,
    resume_study,
    start_study,
    versions,
)
from prajna_core.factor.shapes import cross_section, shape_preview
from prajna_core.workspace import resolve_workspace

_SELECTION = ("resolve", "start", "expression", "prepare-python", "python")


def _object(raw):
    value = json.loads(raw, object_pairs_hook=unique_sample_keys)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _run(args):
    if args.command == "coverage":
        return preview_coverage()
    if args.command == "align":
        aligned = align_sample(_object(args.sample), mode=args.mode, max_age_seconds=args.max_age_seconds,
                               basis="auto" if args.basis is None else args.basis,
                               purpose="decision" if args.purpose is None else args.purpose,
                               keep_empty=args.operator is not None)
        if args.operator is not None:
            if args.shape not in (None, "Asset"):
                raise ValueError("Cross-sectional operators require Asset output")
            return cross_section(aligned, args.operator)
        return shape_preview(aligned, "Asset" if args.shape is None else args.shape)
    if args.command == "labels":
        return label_preview(_object(args.request))
    roots = resolve_workspace(args.workspace)
    if args.command == "resume":
        return resume_study(roots, args.study, strategy_id=args.for_strategy)
    selection = {"strategy_id": args.for_strategy, "namespace": args.scope}
    if args.command == "versions":
        return versions(roots, args.factor, **selection)
    if args.command == "python" and not args.version:
        raise ValueError("Run only a pinned Python source: supply --version from prepare-python")
    if args.command in _SELECTION:
        selection.update(version=args.version, parameters=None if args.parameters is None else _object(args.parameters))
        if args.command == "start":
            return start_study(roots, args.factor, hypothesis=args.hypothesis, **selection)
        resolved = resolve_factor(roots, args.factor, inspect_only=args.command == "resolve", **selection)
        if args.command == "expression":
            return expression_preview(resolved, None if args.sample is None else _object(args.sample),
                                      upstream=resolve_upstream(roots, resolved))
        if args.command == "prepare-python":
            return prepare_python(roots, resolved)
        if args.command == "python":
            return run_python(roots, resolved, args.environment_lock, _object(args.sample))
        return resolved
    selection["namespace"] = args.scope or "workspace"
    if args.command in ("deprecate", "archive"):
        return change(roots, args.factor, **{args.command: args.version}, **selection)
    if args.command == "alias":
        return change(roots, args.factor, alias=args.alias, **selection)
    return change(roots, args.factor, definition=_object(args.definition),
                  previous=getattr(args, "previous", None), draft=args.command == "draft", **selection)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="prajna-factor")
    commands = parser.add_subparsers(dest="command", required=True)
    labels = commands.add_parser("labels", allow_abbrev=False)
    labels.register("action", None, SingleSourceOption)
    labels.add_argument("--workspace")
    labels.add_argument("--request", metavar="JSON", required=True)
    align = commands.add_parser("align", allow_abbrev=False)
    align.register("action", None, SingleSourceOption)
    align.add_argument("--workspace")
    align.add_argument("--sample", metavar="JSON", required=True)
    align.add_argument("--mode", required=True)
    align.add_argument("--max-age-seconds", type=int)
    align.add_argument("--basis")
    align.add_argument("--purpose")
    align.add_argument("--shape")
    align.add_argument("--operator")
    coverage = commands.add_parser("coverage", allow_abbrev=False)
    coverage.add_argument("--workspace")
    for action in (*_SELECTION, "draft", "register", "upgrade", "alias", "deprecate", "archive", "versions", "resume"):
        command = commands.add_parser(action, allow_abbrev=False)
        command.register("action", None, SingleSourceOption)
        command.add_argument("--workspace")
        command.add_argument("--for-strategy")
        if action == "resume":
            command.add_argument("--study", required=True)
            continue
        command.add_argument("--factor", required=True)
        command.add_argument("--scope", choices=("builtin", "workspace", "strategy"))
        if action in ("deprecate", "archive") or action in _SELECTION:
            command.add_argument("--version", required=action not in _SELECTION)
        if action == "python":
            command.add_argument("--environment-lock", required=True)
        if action in ("expression", "python"):
            command.add_argument("--sample", metavar="JSON", required=action == "python")
        if action == "start":
            command.add_argument("--hypothesis")
        if action in _SELECTION:
            command.add_argument("--parameters", metavar="JSON")
        elif action == "alias":
            command.add_argument("--alias", required=True)
        elif action in ("draft", "register", "upgrade"):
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
