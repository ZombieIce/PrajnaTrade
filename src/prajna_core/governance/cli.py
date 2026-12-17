"""Operator-only Validation for a selected observed research cycle."""

import argparse
import sqlite3
from contextlib import contextmanager

from prajna_core.contracts.schema import canonical_json
from prajna_core.display import daily_report_json
from prajna_core.registry import RunnerLimits
from prajna_core.workspace import resolve_workspace

from .native_etf import (
    check_native_source,
    check_native_use,
    execute_native_etf,
    freeze_native_etf,
    is_native_etf,
    native_report_lease,
)
from .observed_freeze import selected_candidate
from .observed_store import ObservedStore
from .observed_validation import validate


def main(argv=None):
    parser = argparse.ArgumentParser(prog="prajna-validation", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    freeze = commands.add_parser("freeze")
    freeze.add_argument("--workspace")
    freeze.add_argument("--strategy", required=True)
    freeze.add_argument("--run", required=True, help="Exact completed Discovery run")
    freeze.add_argument("--etf-cycle", help="Exact native ETF cycle of the selected trial")
    freeze.add_argument("--research-grant", help="Original current operator research grant")
    freeze.add_argument("--mode", choices=("ordinary", "strict"), help="Native ETF Validation policy")
    freeze.add_argument("--compute-lock", help="Original existing compute lock, if the current one differs")
    approve = commands.add_parser("authorize")
    approve.add_argument("--workspace")
    approve.add_argument("--candidate", required=True)
    approve.add_argument("--authorization-id", required=True)
    approve.add_argument("--confirm", action="store_true", help="Operator approves this exact use and frozen candidate")
    revoke = commands.add_parser("revoke-authorization")
    revoke.add_argument("--workspace")
    revoke.add_argument("--authorization-id", required=True)
    revoke.add_argument("--confirm", action="store_true")
    run = commands.add_parser("run")
    run.add_argument("--workspace")
    run.add_argument("--candidate", required=True, action="append")
    run.add_argument("--authorization-id", required=True, action="append")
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
        store = ObservedStore(roots.data)
        if args.command == "freeze":
            if args.etf_cycle or args.research_grant or args.mode or args.compute_lock:
                if not (args.etf_cycle and args.research_grant):
                    raise ValueError("Native ETF freeze requires the exact ETF cycle and original grant")
                result = store.freeze(freeze_native_etf(roots, args.strategy, args.run, args.etf_cycle,
                                                       args.research_grant, args.mode or "ordinary",
                                                       compute_lock=args.compute_lock))
            else:
                result = store.freeze(selected_candidate(roots, args.strategy, args.run))
        elif args.command == "authorize":
            if not args.confirm:
                raise ValueError("Explicit operator authorization required: --confirm")
            bundle = store.bundle(args.candidate)
            if not is_native_etf(bundle):
                raise ValueError("Use the original operator authorization procedure for this candidate")
            check_native_source(roots, bundle)
            result = store.authorize(args.candidate, args.authorization_id, confirm=True)
        elif args.command == "revoke-authorization":
            with store.serialized_use():
                result = store.revoke_authorization(args.authorization_id, confirm=args.confirm)
        elif args.command == "history":
            result = store.history(args.candidate)
        elif args.command == "run":
            result = _run(roots, store, args)
        elif args.command == "report":
            with _report_access(roots, store, args.receipt) as checkpoint:
                result = store.report(args.receipt)
                rendered = daily_report_json(result)
                checkpoint()
                print(rendered)
            return 0
        elif args.command == "admit":
            with _report_access(roots, store, args.receipt) as checkpoint:
                release = store.admit(args.candidate, args.receipt, admission_id=args.admission_id,
                                      approved_by=args.approved_by, confirm=args.confirm, before_write=checkpoint)
            result = {"status": "approved_tracking", **release.to_json()}
        else:
            with _report_access(roots, store, store.release_reference(args.release)) as checkpoint:
                result = {"status": "approved_tracking", **store.release(args.release).to_json()}
                checkpoint()
        print(canonical_json(result))
        if result["status"] == "error":
            return 2
        return 3 if args.command == "run" and result["status"] in {"blocked", "warning"} else 0
    except (ArithmeticError, LookupError, OSError, RuntimeError, SyntaxError, TypeError, ValueError, sqlite3.Error) as error:
        print(canonical_json({"status": "error", "stage": args.command, "error": str(error)}))
        return 2


@contextmanager
def _report_access(roots, store, receipt):
    identity, authorization = store.report_reference(receipt)
    bundle = store.bundle(identity)
    if not is_native_etf(bundle):
        yield lambda: None
        return
    with store.serialized_use(), native_report_lease(roots, bundle) as source_checkpoint:
        def checkpoint():
            store.require_authorization(identity, authorization)
            source_checkpoint()

        checkpoint()
        yield checkpoint


def _run(roots, store, args):
    limits = RunnerLimits.parse_overrides(args.worker_limits)
    candidates, authorizations = args.candidate, args.authorization_id
    if len(candidates) != len(authorizations) or len(set(authorizations)) != len(authorizations):
        raise ValueError("Give one distinct authorization ID for each selected candidate")
    inputs = [(key, use, store.bundle(key)) for key, use in zip(candidates, authorizations, strict=True)]
    if len(inputs) == 1 and not is_native_etf(inputs[0][2]):
        return validate(roots, store, *inputs[0][:2], limits=limits, acknowledge_overlap=args.acknowledge_overlap)
    # Check the entire explicit selection before starting any protected attempt.
    if len(inputs) > 1:
        for key, use, bundle in inputs:
            if not is_native_etf(bundle):
                raise ValueError("An ETF Validation batch needs authorized native candidates only")
            check_native_use(roots, store, key, use, bundle)
    results = [execute_native_etf(roots, store, key, use, bundle, limits=limits,
                           acknowledge_overlap=args.acknowledge_overlap) for key, use, bundle in inputs]
    if len(results) == 1:
        return results[0]
    status = "completed" if all(row["status"] == "completed" for row in results) else "blocked"
    return {"status": status, "scope": "validation", "candidate_count": len(results), "results": results}


if __name__ == "__main__":
    raise SystemExit(main())
