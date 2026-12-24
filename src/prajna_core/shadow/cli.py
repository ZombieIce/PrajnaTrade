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
    forward_inspect = commands.add_parser("inspect-forward-release", help="Read-only real release preflight; no forward activation")
    pending_open = commands.add_parser("open-forward-account", help="Approve a real named pending account; no activation")
    pending_open.add_argument("--approval-id", required=True)
    pending_open.add_argument("--approved-by", required=True)
    pending_open.add_argument("--expires-at", required=True)
    pending_open.add_argument("--confirm", action="store_true")
    pending_report = commands.add_parser("forward-account-report", help="Read a pending real account")
    pending_revoke = commands.add_parser("revoke-forward-account", help="Retire a pending real account approval")
    pending_revoke.add_argument("--revoked-by", required=True)
    pending_revoke.add_argument("--confirm", action="store_true")
    for command in (pending_open, pending_report, pending_revoke):
        command.add_argument("--workspace")
        command.add_argument("--release", required=True)
        command.add_argument("--candidate", required=True)
        command.add_argument("--receipt", required=True)
        command.add_argument("--account-id", required=True)
    real_data_open = commands.add_parser("authorize-forward-account-data", help="Explicit independent account-bound Data approval")
    real_data_open.add_argument("--source-digest", required=True)
    real_data_open.add_argument("--approved-by", required=True)
    real_data_open.add_argument("--expires-at", required=True)
    real_data_open.add_argument("--confirm", action="store_true")
    real_data_report = commands.add_parser("forward-account-data-report", help="Inspect only the stored Data grant metadata")
    real_data_revoke = commands.add_parser("revoke-forward-account-data", help="Retire an exact stored purpose-bound Data grant")
    real_data_revoke.add_argument("--revoked-by", required=True)
    real_data_revoke.add_argument("--confirm", action="store_true")
    daily_check = commands.add_parser("forward-account-daily-check", help="只读日频检查；不开启跟踪或调度")
    daily_check.add_argument("--data-authorization-id")
    for command in (real_data_open, real_data_report, real_data_revoke):
        command.add_argument("--purpose", required=True, choices=("forward", "warmup"))
        command.add_argument("--data-authorization-id", required=True)
    for command in (real_data_open, real_data_report, real_data_revoke, daily_check):
        command.add_argument("--workspace")
        command.add_argument("--release", required=True)
        command.add_argument("--candidate", required=True)
        command.add_argument("--receipt", required=True)
        command.add_argument("--account-id", required=True)
    synthetic_daily = commands.add_parser("synthetic-phase-daily-check", help="单次合成分时日检；默认关闭，无系统调度")
    synthetic_daily.add_argument("--enabled", action="store_true")
    synthetic_daily.add_argument("--workspace")
    synthetic_daily.add_argument("--release", required=True)
    synthetic_daily.add_argument("--candidate", required=True)
    synthetic_daily.add_argument("--account-id", required=True)
    drill_open = commands.add_parser("open-forward-drill", help="Open a separately approved synthetic forward drill only")
    drill_open.add_argument("--approval-id", required=True)
    drill_open.add_argument("--approved-by", required=True)
    drill_open.add_argument("--expires-at", required=True)
    drill_open.add_argument("--confirm", action="store_true")
    drill_actions = {"forward-drill-report": "report", "pause-forward-drill": "pause",
                     "resume-forward-drill": "resume", "step-forward-drill": "step"}
    drill_auth = commands.add_parser("authorize-forward-drill-data", help="Approve an independent synthetic drill source only")
    drill_auth.add_argument("--source-digest", required=True)
    drill_auth.add_argument("--data-authorization-id", required=True)
    drill_auth.add_argument("--approved-by", required=True)
    drill_auth.add_argument("--expires-at", required=True)
    drill_auth.add_argument("--confirm", action="store_true")
    drill_revoke = commands.add_parser("revoke-forward-drill-data", help="Retire independent synthetic drill Data approval")
    drill_revoke.add_argument("--data-authorization-id", required=True)
    drill_revoke.add_argument("--revoked-by", required=True)
    drill_revoke.add_argument("--confirm", action="store_true")
    drill_commands = [drill_open, drill_auth, drill_revoke, *(commands.add_parser(name) for name in drill_actions)]
    for command in (forward_inspect, *drill_commands):
        command.add_argument("--workspace")
        command.add_argument("--release", required=True)
        command.add_argument("--candidate", required=True)
    for command in drill_commands:
        command.add_argument("--account-id", required=True)
        if command.prog.endswith(" step-forward-drill"):
            command.add_argument("--data-authorization-id")
            command.add_argument("--advance-id", help="Idempotently identify one next invented observation")
    opening = commands.add_parser("open-account", help="Explicitly approve a new named synthetic replay account")
    opening.add_argument("--approval-id", required=True)
    opening.add_argument("--approved-by", required=True)
    opening.add_argument("--expires-at", required=True)
    opening.add_argument("--confirm", action="store_true")
    named_actions = {"account-report": "report", "pause-account": "pause", "resume-account": "resume",
                     "step-account": "step"}
    auth = commands.add_parser("authorize-replay-data", help="Approve only an independent published synthetic replay source")
    auth.add_argument("--source-digest", required=True)
    auth.add_argument("--data-authorization-id", required=True)
    auth.add_argument("--approved-by", required=True)
    auth.add_argument("--expires-at", required=True)
    auth.add_argument("--confirm", action="store_true")
    revoke = commands.add_parser("revoke-replay-data", help="Revoke a synthetic replay data authorization")
    revoke.add_argument("--data-authorization-id", required=True)
    revoke.add_argument("--revoked-by", required=True)
    revoke.add_argument("--confirm", action="store_true")
    account_commands = [opening, auth, revoke, *(commands.add_parser(name) for name in named_actions)]
    for command in account_commands:
        if command.prog.endswith(" step-account"):
            command.add_argument("--data-authorization-id")
            command.add_argument("--advance-id", help="Idempotently identify one next-session advance")
        command.add_argument("--candidate", required=True)
        command.add_argument("--account-id", required=True)
    step = commands.add_parser("step")
    update = commands.add_parser("update", help="Run once, catching up all outstanding observations")
    step.add_argument("--build", required=True, help="Checked observed market Build, not a new research cycle")
    source = update.add_mutually_exclusive_group(required=True)
    source.add_argument("--build", help="Use an immutable market Build offline")
    source.add_argument("--sync", action="store_true", help="Update the shared observed market archive")
    for command in (step, update):
        command.add_argument("--through", help="Historical replay only: inclusive simulated date")
        command.add_argument("--worker-limits", help="Strategy replay limits as a JSON object")
    for command in (inspect, *account_commands, step, update, commands.add_parser("report")):
        command.add_argument("--workspace")
        command.add_argument("--release", required=True)
        command.add_argument("--mode", required=True, choices=("replay", "forward"))
    args = parser.parse_args(argv)
    account = None
    provenance = {}
    try:
        roots = resolve_workspace(args.workspace)
        if args.command == "inspect-forward-release":
            from .forward_release import inspect_forward_release
            print(canonical_json(inspect_forward_release(roots, args.release, args.candidate)))
            return 0
        if args.command in ("open-forward-account", "forward-account-report", "revoke-forward-account"):
            from .pending_forward_account import (
                open_pending_forward_account,
                report_pending_forward_account,
                revoke_pending_forward_account,
            )

            options = {"receipt_id": args.receipt, "account_id": args.account_id}
            if args.command == "open-forward-account":
                result = open_pending_forward_account(
                    roots, args.release, args.candidate, **options, approval_id=args.approval_id,
                    approved_by=args.approved_by, expires_at=args.expires_at, confirm=args.confirm,
                )
            elif args.command == "revoke-forward-account":
                result = revoke_pending_forward_account(
                    roots, args.release, args.candidate, **options, revoked_by=args.revoked_by, confirm=args.confirm,
                )
            else:
                result = report_pending_forward_account(roots, args.release, args.candidate, **options)
            print(canonical_json(result))
            return 0
        if args.command in ("authorize-forward-account-data", "forward-account-data-report",
                            "revoke-forward-account-data", "forward-account-daily-check"):
            from .pending_forward_authority import FORWARD_DATA_PURPOSE, WARMUP_DATA_PURPOSE
            from .pending_forward_daily import check_pending_forward_day
            from .pending_forward_data_grants import (
                authorize_pending_forward_data_grant,
                report_pending_forward_data_grant,
                revoke_pending_forward_data_grant,
            )

            options = {"receipt_id": args.receipt, "account_id": args.account_id,
                       "data_authorization_id": args.data_authorization_id}
            if args.command == "forward-account-daily-check":
                result = check_pending_forward_day(roots, args.release, args.candidate, **options)
            else:
                options["purpose"] = FORWARD_DATA_PURPOSE if args.purpose == "forward" else WARMUP_DATA_PURPOSE
                if args.command == "authorize-forward-account-data":
                    result = authorize_pending_forward_data_grant(
                        roots, args.release, args.candidate, **options, source_reference_digest=args.source_digest,
                        approved_by=args.approved_by, expires_at=args.expires_at, confirm=args.confirm,
                    )
                elif args.command == "revoke-forward-account-data":
                    result = revoke_pending_forward_data_grant(
                        roots, args.release, args.candidate, **options, revoked_by=args.revoked_by, confirm=args.confirm,
                    )
                else:
                    result = report_pending_forward_data_grant(roots, args.release, args.candidate, **options)
            print(canonical_json(result))
            return 0
        if args.command == "synthetic-phase-daily-check":
            from .synthetic_forward_phase_write import check_synthetic_phase_daily
            print(canonical_json(check_synthetic_phase_daily(
                roots, args.release, args.candidate, account_id=args.account_id, enabled=args.enabled,
            )))
            return 0
        if args.command == "open-forward-drill":
            from .forward_drill import open_forward_drill
            print(canonical_json(open_forward_drill(
                roots, args.release, args.candidate, account_id=args.account_id, approval_id=args.approval_id,
                approved_by=args.approved_by, expires_at=args.expires_at, confirm=args.confirm,
            )))
            return 0
        if args.command in ("authorize-forward-drill-data", "revoke-forward-drill-data"):
            from .named_data_authority import (
                authorize_named_forward_drill_data,
                revoke_named_forward_drill_data,
            )
            options = {"account_id": args.account_id, "data_authorization_id": args.data_authorization_id,
                       "confirm": args.confirm}
            if args.command == "authorize-forward-drill-data":
                result = authorize_named_forward_drill_data(
                    roots, args.release, args.candidate, **options, source_digest=args.source_digest,
                    approved_by=args.approved_by, expires_at=args.expires_at,
                )
            else:
                result = revoke_named_forward_drill_data(
                    roots, args.release, args.candidate, **options, revoked_by=args.revoked_by,
                )
            print(canonical_json(result))
            return 0
        if args.command in drill_actions:
            from .forward_drill import read_forward_drill
            print(canonical_json(read_forward_drill(
                roots, args.release, args.candidate, account_id=args.account_id, action=drill_actions[args.command],
                data_authorization_id=getattr(args, "data_authorization_id", None),
                advance_id=getattr(args, "advance_id", None),
            )))
            return 0
        if args.command == "inspect-release":
            from .named_release import inspect_release
            print(canonical_json(inspect_release(roots, args.release, args.candidate, args.mode)))
            return 0
        if args.command == "open-account":
            from .named_account import open_account
            result = open_account(roots, args.release, args.candidate, args.mode, account_id=args.account_id,
                                  approval_id=args.approval_id, approved_by=args.approved_by,
                                  expires_at=args.expires_at, confirm=args.confirm)
            print(canonical_json(result))
            return 0
        if args.command in ("authorize-replay-data", "revoke-replay-data"):
            from .named_data_authority import authorize_named_shadow_data, revoke_named_shadow_data
            options = {"account_id": args.account_id, "data_authorization_id": args.data_authorization_id,
                       "confirm": args.confirm}
            if args.command == "authorize-replay-data":
                result = authorize_named_shadow_data(
                    roots, args.release, args.candidate, args.mode, **options, source_digest=args.source_digest,
                    approved_by=args.approved_by, expires_at=args.expires_at,
                )
            else:
                result = revoke_named_shadow_data(
                    roots, args.release, args.candidate, args.mode, **options, revoked_by=args.revoked_by,
                )
            print(canonical_json(result))
            return 0
        if args.command in named_actions:
            from .named_account import read_account
            result = read_account(roots, args.release, args.candidate, args.mode, account_id=args.account_id,
                                  action=named_actions[args.command],
                                  data_authorization_id=getattr(args, "data_authorization_id", None),
                                  advance_id=getattr(args, "advance_id", None))
            print(canonical_json(result))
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
