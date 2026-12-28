"""Operator registry; custom code runs only via an explicit restricted command."""

import argparse
import json

from prajna_core.data.calendar_preview import unique_sample_keys
from prajna_core.data.cli import SingleSourceOption
from prajna_core.factor import (
    etf_multi_board,
    etf_multi_collection,
    etf_multi_operator,
    etf_multi_study,
    etf_study,
    fixed,
    fixed_fit,
    native_fit,
    native_fixed,
)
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

_FIXED = {"authorize-fixed": fixed.authorize, "evaluate-fixed": fixed.evaluate,
          "register-open-fixture": fixed_fit.register, "authorize-fit": fixed_fit.authorize,
          "fit-fixed": fixed_fit.evaluate}
_SELECTION = ("resolve", "start", "expression", "prepare-python", "python")


def _object(raw):
    value = json.loads(raw, object_pairs_hook=unique_sample_keys)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _fixed_calculation(roots, args):
    if args.command == "authorize-fixed" and args.research_grant is not None:
        return native_fixed.authorize_native(roots, args)
    if args.command == "evaluate-fixed":
        grant = fixed.lookup(roots, "decisions", args.grant)
        if grant.get("schema") == fixed.NATIVE_GRANT_SCHEMA:
            return native_fixed.evaluate_native(roots, args, grant)
        return fixed.evaluate(roots, args, grant)
    if args.command == "authorize-fit":
        decision = fixed.lookup(roots, "decisions", args.grant)
        fixed.check_workspace(roots, decision)
        if decision.get("schema") == fixed.NATIVE_GRANT_SCHEMA:
            return native_fit.authorize_native_fit(roots, args, decision)
    if args.command == "fit-fixed":
        grant = fixed.lookup(roots, "fits", args.grant)
        if grant.get("schema") == fixed_fit.NATIVE_FIT_SCHEMA:
            return native_fit.evaluate_native_fit(roots, args, grant)
        return fixed_fit.evaluate(roots, args, grant)
    return _FIXED[args.command](roots, args)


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
    if args.command == "research-etf-multi":
        return etf_multi_operator.operate(roots, args)
    if args.command == "reuse-etf-multi":
        return etf_multi_study.reuse_in_discovery(roots, args)
    if args.command == "etf-multi-board":
        return etf_multi_board.serve(roots, args)
    if args.command == "etf-multi-collection":
        return etf_multi_collection.operate(roots, args)
    if args.command == "authorize-etf-multi-fit":
        return etf_multi_study.authorize(roots, args)
    if args.command == "study-etf-multi":
        return etf_multi_study.evaluate(roots, args)
    if args.command == "study-etf-multi-batch":
        return etf_multi_study.evaluate_batch(roots, args)
    if args.command == "read-etf-multi":
        return etf_multi_study.read(roots, args)
    if args.command == "authorize-etf-fit":
        return etf_study.authorize(roots, args)
    if args.command == "study-etf":
        return etf_study.evaluate(roots, args)
    if args.command in _FIXED:
        return _fixed_calculation(roots, args)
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
    collection = commands.add_parser("etf-multi-collection", allow_abbrev=False)
    collection.register("action", None, SingleSourceOption)
    collection.add_argument("--workspace")
    collection.add_argument("--collection-action", choices=("list", "save", "remove", "rate"), required=True)
    collection.add_argument("--receipt")
    collection.add_argument("--evaluation", choices=("pending", "observing", "candidate", "adopted", "archived"))
    collection.add_argument("--reason")
    collection.add_argument("--horizon", type=int)
    research = commands.add_parser("research-etf-multi", allow_abbrev=False)
    research.register("action", None, SingleSourceOption)
    research.add_argument("--workspace")
    research.add_argument("--factor", required=True)
    research.add_argument("--dataset", help="Choose a frozen ETF dataset or study by name")
    research.add_argument("--scope", choices=("builtin", "workspace"))
    research.add_argument("--version")
    research.add_argument("--parameters-list")
    research.add_argument("--symbols", nargs="+")
    research.add_argument("--score-start")
    research.add_argument("--score-end")
    research.add_argument("--split-threshold", type=float)
    research.add_argument("--event-spacing", type=int)
    research.add_argument("--personal-research", action="store_true")
    research.add_argument("--compare", action="store_true")
    mode = research.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--execute", action="store_true")
    reuse = commands.add_parser("reuse-etf-multi", allow_abbrev=False)
    reuse.register("action", None, SingleSourceOption)
    reuse.add_argument("--workspace")
    reuse.add_argument("--receipt", required=True)
    reuse.add_argument("--for-strategy", required=True)
    board = commands.add_parser("etf-multi-board", allow_abbrev=False)
    board.register("action", None, SingleSourceOption)
    board.add_argument("--workspace")
    board.add_argument("--receipts", nargs="+")
    board.add_argument("--port", type=int, default=0)
    board.add_argument("--open-browser", action="store_true")
    for action in ("authorize-etf-multi-fit", "study-etf-multi", "study-etf-multi-batch", "read-etf-multi"):
        multi = commands.add_parser(action, allow_abbrev=False)
        multi.register("action", None, SingleSourceOption)
        multi.add_argument("--workspace")
        if action == "read-etf-multi":
            multi.add_argument("--receipt", required=True)
            continue
        if action == "study-etf-multi-batch":
            multi.add_argument("--name", required=True)
            multi.add_argument("--cycle", required=True)
            multi.add_argument("--grants", nargs="+", required=True)
            multi.add_argument("--compare", action="store_true")
            continue
        for name in ("study", "name", "cycle"):
            multi.add_argument("--" + name, required=True)
        if action == "authorize-etf-multi-fit":
            multi.add_argument("--research-grant", required=True)
            multi.add_argument("--expires-at", required=True)
            multi.add_argument("--personal-research", action="store_true")
            multi.add_argument("--event-spacing", type=int)
            multi.add_argument("--split-threshold", type=float)
            multi.add_argument("--volume-grant")
            multi.add_argument("--symbols", nargs="+")
            multi.add_argument("--score-start")
            multi.add_argument("--score-end")
        else:
            multi.add_argument("--grant", required=True)
    for action in ("authorize-etf-fit", "study-etf"):
        etf = commands.add_parser(action, allow_abbrev=False)
        etf.register("action", None, SingleSourceOption)
        etf.add_argument("--workspace")
        for name in ("study", "name", "cycle"):
            etf.add_argument("--" + name, required=True)
        if action == "authorize-etf-fit":
            for name in ("research-grant", "symbol", "fit-session", "expires-at"):
                etf.add_argument("--" + name, required=True)
            etf.add_argument("--compare-study", help="Pinned built-in etf_trend study at the same days")
            etf.add_argument("--event-spacing", type=int, help="Minimum spacing between confirmed breakout events")
            etf.add_argument("--split-threshold", type=float, help="Predeclared volatility threshold as a daily ratio")
            etf.add_argument("--diagnostics", action="store_true",
                             help="Bind private single-ETF time-series diagnostics to this fit")
            etf.add_argument("--rolling-sessions", type=int)
            etf.add_argument("--rolling-min-pairs", type=int)
            etf.add_argument("--personal-research", action="store_true",
                             help="Only for real, private L3 price exploration")
        else:
            etf.add_argument("--grant", required=True, help="Independent ETF fit authorization")
            etf.add_argument("--verify", metavar="RECEIPT", help="Recompute and verify a private receipt")
    for action in _FIXED:
        parser_fixed = commands.add_parser(action, allow_abbrev=False)
        parser_fixed.register("action", None, SingleSourceOption)
        parser_fixed.add_argument("--workspace")
        for name in ("for-strategy", "study", "name", "cycle"):
            parser_fixed.add_argument("--" + name, required=True)
        if action == "authorize-fixed":
            lane = parser_fixed.add_mutually_exclusive_group(required=True)
            lane.add_argument("--symbol")
            lane.add_argument("--basket", action="store_true", help="All three members of an authorized native ETF cycle")
            parser_fixed.add_argument("--research-grant", action=SingleSourceOption)
            parser_fixed.add_argument("--session", required=True)
            parser_fixed.add_argument("--expires-at", required=True)
            parser_fixed.add_argument("--environment-lock")
        else:
            parser_fixed.add_argument("--grant", required=True)
        if action == "register-open-fixture":
            parser_fixed.add_argument("--fixture", required=True, metavar="JSON")
        if action == "authorize-fit":
            opening = parser_fixed.add_mutually_exclusive_group(required=True)
            opening.add_argument("--fixture-version")
            opening.add_argument("--native", action="store_true", help="Same-version fit authorization; no substitute fixture")
            parser_fixed.add_argument("--fit-session", required=True)
            parser_fixed.add_argument("--horizons", required=True, metavar="JSON")
            parser_fixed.add_argument("--benchmark")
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
