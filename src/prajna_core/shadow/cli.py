"""Operator-only V2 simulated tracking, never broker execution."""

import argparse
import sqlite3

from prajna_core.contracts.schema import canonical_json, digest, session, sha256_text
from prajna_core.display import daily_report_json
from prajna_core.registry import IsolationUnavailable, RunnerLimits
from prajna_core.registry.worker_protocol import WorkerLimitExceeded
from prajna_core.workspace import resolve_workspace

from .account import ShadowAccount
from .update import update_account

_REAL_FORWARD_PHASES = ("activate-forward-account", "advance-forward-opening", "advance-forward-closing")


def _phase_sha256(value):
    return sha256_text(value, "phase identity")


def _phase_day(value):
    return session(value, "asserted phase day")


def _add_real_forward_phase_commands(commands):
    """Only fixed account operations; assertions do not confer authority."""
    from .pending_forward_authority import pending_account_id

    activation = commands.add_parser(_REAL_FORWARD_PHASES[0], allow_abbrev=False,
                                     help="Explicitly activate a separately approved real simulation account")
    activation.add_argument("--history-authorization-id", required=True)
    activation.add_argument("--forward-authorization-id", required=True)
    activation.add_argument("--activation-id", required=True)
    activation.add_argument("--approved-by", required=True)
    activation.add_argument("--expires-at", required=True)
    activation.add_argument("--confirm", action="store_true", required=True)
    opening = commands.add_parser(_REAL_FORWARD_PHASES[1], allow_abbrev=False,
                                  help="Execute or recover the asserted next account opening")
    head = opening.add_mutually_exclusive_group(required=True)
    head.add_argument("--expected-prior-head", type=_phase_sha256)
    head.add_argument("--expect-empty-head", action="store_true", help="Assert the first day has no complete predecessor")
    closing = commands.add_parser(_REAL_FORWARD_PHASES[2], allow_abbrev=False,
                                  help="Execute or recover the exact recorded same-day opening's close")
    closing.add_argument("--opening-record-digest", required=True, type=_phase_sha256)
    for command in (opening, closing):
        command.add_argument("--expected-day", required=True, type=_phase_day)
    for command in (activation, opening, closing):
        command.add_argument("--workspace")
        command.add_argument("--release", required=True, type=_phase_sha256)
        command.add_argument("--candidate", required=True, type=_phase_sha256)
        command.add_argument("--receipt", required=True, type=_phase_sha256)
        command.add_argument("--account-id", required=True, type=pending_account_id)


def _real_forward_phase_receipt(roots, args):
    # The owner alone derives dates, verifies current data and commits. The CLI
    # cannot receive a market body, calendar, elapsed clock or economic record.
    from .ledger import (
        activate_real_forward_account,
        advance_real_forward_closing,
        advance_real_forward_opening,
    )

    ids = (roots, args.release, args.candidate)
    named = {"receipt_id": args.receipt, "account_id": args.account_id}
    if args.command == _REAL_FORWARD_PHASES[0]:
        record = activate_real_forward_account(
            *ids, **named, history_authorization_id=args.history_authorization_id,
            forward_authorization_id=args.forward_authorization_id, activation_id=args.activation_id,
            approved_by=args.approved_by, expires_at=args.expires_at, confirm=args.confirm,
        )
        phase = {"activation_id": record["activation_id"], "first_forward_day": record["first_forward_day"],
                 "expires_at": record["expires_at"]}
    elif args.command == _REAL_FORWARD_PHASES[1]:
        record = advance_real_forward_opening(*ids, **named, expected_day=args.expected_day,
                                              expected_prior_head=args.expected_prior_head)
        phase = {"day": record["day"], "prior_complete_digest": record["prior_complete_digest"],
                 "opening_record_digest": digest(record)}
    else:
        record = advance_real_forward_closing(*ids, **named, expected_day=args.expected_day,
                                              opening_record_digest=args.opening_record_digest)
        phase = {"day": record["day"], "opening_record_digest": record["opening_digest"],
                 "next_day": record["next_day"]}
    # On acknowledgement loss the same assertion may return the same sealed
    # record. Do not claim a newly committed session or export market bodies.
    return {"scope": record["scope"], "data_kind": record["data_kind"], "status": "recorded_or_verified_replay",
            "release_id": args.release, "candidate_digest": args.candidate, "validation_receipt_id": args.receipt,
            "account_id": args.account_id, "record_digest": digest(record), "schedule_enabled": False, **phase}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="prajna-shadow", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    board = commands.add_parser("dashboard", help="Open the local strategy dashboard for isolated sample accounts")
    mode = board.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="Use only the dated example ledgers")
    mode.add_argument("--tracking", action="store_true", help="Use dated real marks for example lots only")
    board.add_argument("--price-sample", help="Private working directory for one fixed monthly comparison")
    board.add_argument("--exercise", help="Private directory for the independent, dated synthetic journals")
    board.add_argument("--follow-published", action="store_true", help="Follow later exact receipts in a dedicated ordinary ETF archive")
    board.add_argument("--workspace")
    board.add_argument("--version")
    board.add_argument("--receipt")
    board.add_argument("--dataset", help="Named in-sample personal history for the ordinary price sample only")
    board.add_argument("--archive-reference")
    board.add_argument("--port", type=int, default=0)
    board.add_argument("--open-browser", action="store_true")
    output = board.add_mutually_exclusive_group(required=True)
    output.add_argument("--export", metavar="NEW_HTML")
    output.add_argument("--serve", action="store_true", help="Serve locally in the foreground until interrupted")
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
    delayed_advance = commands.add_parser("advance-forward-daily", allow_abbrev=False, help="Advance one independently authorized delayed daily simulation")
    delayed_advance.add_argument("--mode", choices=("daily-delayed", "synthetic-daily-delayed"), default="daily-delayed")
    for command in (pending_open, pending_report, pending_revoke):
        command.add_argument("--mode", choices=("strict", "daily-delayed"), default="strict")
    for command in (pending_open, pending_report, pending_revoke, delayed_advance):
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
    _add_real_forward_phase_commands(commands)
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
    drill_reports = [commands.add_parser(name) for name in drill_actions]
    for command in (drill_open, drill_reports[0]):
        command.add_argument("--mode", choices=("strict", "daily-delayed"), default="strict")
    drill_commands = [drill_open, drill_auth, drill_revoke, *drill_reports]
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
        if args.command == "dashboard":
            from .dashboard import open_board

            return open_board(args)
        roots = resolve_workspace(args.workspace)
        if args.command == "inspect-forward-release":
            from .forward_release import inspect_forward_release
            print(canonical_json(inspect_forward_release(roots, args.release, args.candidate)))
            return 0
        if args.command == "advance-forward-daily":
            from .delayed_forward_account import advance_delayed_account
            print(canonical_json(advance_delayed_account(roots, args.release, args.candidate,
                                                        receipt_id=args.receipt, account_id=args.account_id,
                                                        synthetic=args.mode == "synthetic-daily-delayed")))
            return 0
        if args.command in ("open-forward-account", "forward-account-report", "revoke-forward-account"):
            from .pending_forward_account import (
                open_pending_forward_account,
                report_pending_forward_account,
                revoke_pending_forward_account,
            )

            if args.mode == "daily-delayed":
                from .delayed_forward_account import (
                    open_delayed_account,
                    report_delayed_account,
                    revoke_delayed_account,
                )
                open_pending_forward_account = open_delayed_account
                report_pending_forward_account = report_delayed_account
                revoke_pending_forward_account = revoke_delayed_account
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
        if args.command in _REAL_FORWARD_PHASES:
            print(canonical_json(_real_forward_phase_receipt(roots, args)))
            return 0
        if args.command == "synthetic-phase-daily-check":
            from .synthetic_forward_phase_write import check_synthetic_phase_daily
            print(canonical_json(check_synthetic_phase_daily(
                roots, args.release, args.candidate, account_id=args.account_id, enabled=args.enabled,
            )))
            return 0
        if args.command == "open-forward-drill":
            from .forward_drill import open_forward_drill
            if args.mode == "daily-delayed":
                from .delayed_forward_account import open_delayed_drill_account
                open_forward_drill = open_delayed_drill_account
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
        if args.command == "forward-drill-report" and args.mode == "daily-delayed":
            from .delayed_forward_account import report_delayed_drill_account
            print(canonical_json(report_delayed_drill_account(roots, args.release, args.candidate, account_id=args.account_id)))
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
