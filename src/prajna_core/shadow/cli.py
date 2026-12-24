"""Operator-only V2 simulated tracking, never broker execution."""

import argparse
import sqlite3

from prajna_core.contracts.schema import canonical_json
from prajna_core.display import daily_report_json
from prajna_core.registry import IsolationUnavailable, RunnerLimits
from prajna_core.registry.worker_protocol import WorkerLimitExceeded
from prajna_core.workspace import resolve_workspace

from .account import ShadowAccount
from .update import update_account


def main(argv=None):
    parser = argparse.ArgumentParser(prog="prajna-shadow", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect-release", help="Check a named ETF release without opening a Shadow account")
    inspect.add_argument("--candidate", required=True, help="Exact approved immutable candidate digest")
    step = commands.add_parser("step")
    update = commands.add_parser("update", help="Run once, catching up all outstanding observations")
    step.add_argument("--build", required=True, help="Checked observed market Build, not a new research cycle")
    source = update.add_mutually_exclusive_group(required=True)
    source.add_argument("--build", help="Use an immutable market Build offline")
    source.add_argument("--sync", action="store_true", help="Update the shared observed market archive")
    for command in (step, update):
        command.add_argument("--through", help="Historical replay only: inclusive simulated date")
        command.add_argument("--worker-limits", help="Strategy replay limits as a JSON object")
    for command in (inspect, step, update, commands.add_parser("report")):
        command.add_argument("--workspace")
        command.add_argument("--release", required=True)
        command.add_argument("--mode", required=True, choices=("replay", "forward"))
    args = parser.parse_args(argv)
    account = None
    provenance = {}
    try:
        roots = resolve_workspace(args.workspace)
        if args.command == "inspect-release":
            from .named_release import inspect_release
            print(canonical_json(inspect_release(roots, args.release, args.candidate, args.mode)))
            return 0
        account = ShadowAccount(roots, args.release, args.mode)
        provenance = {key: account.identity[key] for key in ("scope", "data_kind", "mode", "release_id")}
        if args.command == "report":
            result = account.report()
        elif args.command == "update":
            result = update_account(account, build_id=args.build, through=args.through,
                                    limits=RunnerLimits.parse_overrides(args.worker_limits))
        else:
            result = account.advance(args.build, through=args.through, limits=RunnerLimits.parse_overrides(args.worker_limits))
        print(daily_report_json(result) if args.command == "report" else canonical_json(result))
        return 3 if result.get("update_status") == "market_incomplete" else 0
    except (IsolationUnavailable, WorkerLimitExceeded) as error:
        print(canonical_json({
            **provenance, "status": "error", "stage": "shadow_worker", "error": str(error),
            "last_committed_session": account.report(include_days=False)["as_of_session"] if account else None,
            "next_action": ("Review --worker-limits and retry the same release." if isinstance(error, WorkerLimitExceeded)
                            else "Retry the same command on an authorized host with OS isolation enabled."),
            **({"worker_limit": error.detail} if isinstance(error, WorkerLimitExceeded) else {}),
        }))
        return 2
    except (ArithmeticError, LookupError, OSError, RuntimeError, SyntaxError, TypeError, ValueError, sqlite3.Error) as error:
        print(canonical_json({**provenance, "status": "error", "stage": args.command, "error": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
