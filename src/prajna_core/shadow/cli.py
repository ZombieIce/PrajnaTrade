"""Operator-only V2 simulated tracking, never broker execution."""

import argparse
import sqlite3

from prajna_core.contracts.schema import canonical_json
from prajna_core.registry import IsolationUnavailable, RunnerLimits
from prajna_core.registry.worker_protocol import WorkerLimitExceeded
from prajna_core.workspace import resolve_workspace

from .account import ShadowAccount


def main(argv=None):
    parser = argparse.ArgumentParser(prog="prajna-shadow", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    step = commands.add_parser("step")
    step.add_argument("--build", required=True, help="Checked observed market Build, not a new research cycle")
    step.add_argument("--through", help="Historical replay only: inclusive simulated date")
    step.add_argument("--worker-limits", help="Strategy replay limits as a JSON object")
    for command in (step, commands.add_parser("report")):
        command.add_argument("--workspace")
        command.add_argument("--release", required=True)
        command.add_argument("--mode", required=True, choices=("replay", "forward"))
    args = parser.parse_args(argv)
    try:
        roots = resolve_workspace(args.workspace)
        account = ShadowAccount(roots, args.release, args.mode)
        if args.command == "report":
            result = account.report()
        else:
            result = account.advance(args.build, through=args.through, limits=RunnerLimits.parse_overrides(args.worker_limits))
        print(canonical_json(result))
        return 0
    except (IsolationUnavailable, WorkerLimitExceeded) as error:
        print(canonical_json({
            "status": "error", "stage": "shadow_worker", "error": str(error),
            "next_action": ("Review --worker-limits and retry the same release." if isinstance(error, WorkerLimitExceeded)
                            else "Retry the same command on an authorized host with OS isolation enabled."),
            **({"worker_limit": error.detail} if isinstance(error, WorkerLimitExceeded) else {}),
        }))
        return 2
    except (ArithmeticError, LookupError, OSError, RuntimeError, SyntaxError, TypeError, ValueError, sqlite3.Error) as error:
        print(canonical_json({"status": "error", "stage": args.command, "error": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
