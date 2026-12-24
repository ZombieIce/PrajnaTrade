"""Operator-only Validation for a selected observed research cycle."""

import argparse
import sqlite3

from prajna_core.contracts.schema import canonical_json
from prajna_core.display import daily_report_json
from prajna_core.registry import RunnerLimits
from prajna_core.workspace import resolve_workspace

from .observed_freeze import selected_candidate
from .observed_store import ObservedStore
from .observed_validation import validate


def main(argv=None):
    parser = argparse.ArgumentParser(prog="prajna-validation", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    freeze = commands.add_parser("freeze")
    freeze.add_argument("--workspace")
    source = freeze.add_mutually_exclusive_group(required=True)
    source.add_argument("--strategy")
    source.add_argument("--dataset", help="Inspect the exact named ETF Development receipt before freezing")
    freeze.add_argument("--dataset-version")
    inspect = commands.add_parser("inspect", help="Check a named ETF trial without reading held-out prices")
    inspect.add_argument("--workspace")
    inspect.add_argument("--dataset", required=True)
    inspect.add_argument("--dataset-version")
    inspect.add_argument("--run", required=True)
    freeze.add_argument("--run", required=True, help="Exact completed Discovery run")
    run = commands.add_parser("run")
    run.add_argument("--workspace")
    run.add_argument("--candidate", required=True)
    run.add_argument("--authorization-id", required=True)
    run.add_argument("--acknowledge-overlap", action="store_true")
    run.add_argument("--worker-limits", help="Strategy replay limits as a JSON object")
    history = commands.add_parser("history")
    history.add_argument("--workspace")
    history.add_argument("--candidate", required=True)
    report = commands.add_parser("report")
    report.add_argument("--workspace")
    report.add_argument("--receipt", required=True)
    admit = commands.add_parser("admit")
    admit.add_argument("--workspace")
    admit.add_argument("--candidate", required=True)
    admit.add_argument("--receipt", required=True)
    admit.add_argument("--admission-id", required=True)
    admit.add_argument("--approved-by", required=True)
    admit.add_argument("--confirm", action="store_true", help="Human approval for this exact simulated release")
    release = commands.add_parser("release")
    release.add_argument("--workspace")
    release.add_argument("--release", required=True)
    args = parser.parse_args(argv)
    try:
        roots = resolve_workspace(args.workspace)
        if args.command in {"freeze", "inspect"}:
            if args.dataset:
                from .named_etf import inspect_named_trial

                with inspect_named_trial(roots, args.dataset, args.run, version_id=args.dataset_version,
                                        freeze=args.command == "freeze") as result:
                    print(canonical_json(result))
                return 0 if result["status"] in {"ready_to_freeze", "frozen"} else 3
            if args.dataset_version is not None:
                raise ValueError("--dataset-version requires --dataset")
        store = ObservedStore(roots.data)
        if args.command == "freeze":
            result = store.freeze(selected_candidate(roots, args.strategy, args.run))
        elif args.command == "history":
            result = store.history(args.candidate)
        elif args.command == "run":
            result = validate(roots, store, args.candidate, args.authorization_id,
                              limits=RunnerLimits.parse_overrides(args.worker_limits),
                              acknowledge_overlap=args.acknowledge_overlap)
        elif args.command == "report":
            result = store.report(args.receipt)
        else:
            if args.command == "admit":
                release = store.admit(args.candidate, args.receipt, admission_id=args.admission_id,
                                      approved_by=args.approved_by, confirm=args.confirm)
            else:
                release = store.release(args.release)
            result = {"status": "approved_tracking", **release.to_json()}
        print(daily_report_json(result) if args.command == "report" else canonical_json(result))
        if result["status"] == "error":
            return 2
        return 3 if args.command == "run" and result["status"] in {"blocked", "warning"} else 0
    except (ArithmeticError, LookupError, OSError, RuntimeError, SyntaxError, TypeError, ValueError, sqlite3.Error) as error:
        print(canonical_json({"status": "error", "stage": args.command, "error": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
