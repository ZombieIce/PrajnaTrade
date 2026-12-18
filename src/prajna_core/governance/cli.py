"""Operator-only Validation for a selected observed research cycle."""

import argparse
import sqlite3
from contextlib import contextmanager
from subprocess import TimeoutExpired

from prajna_core.contracts.schema import canonical_json
from prajna_core.display import daily_report_json
from prajna_core.registry import RunnerLimits
from prajna_core.workspace import resolve_workspace

from .native_etf import (
    check_native_source,
    execute_native_etf,
    freeze_native_etf,
    is_native_etf,
    native_report_lease,
)
from .observed_freeze import selected_candidate
from .observed_store import ObservedStore
from .observed_validation import validate

_OPERATOR_ERRORS = (ArithmeticError, LookupError, OSError, RuntimeError, SyntaxError, TypeError, ValueError, sqlite3.Error)
_BATCH_ITEM_ERRORS = (*_OPERATOR_ERRORS, TimeoutExpired)
_BATCH_OUTCOMES = ("success", "failed", "not_executed")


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
    run = commands.add_parser(
        "run", description="Run one candidate or independently execute a same-data-kind native ETF batch. "
        "A batch first checks all frozen identities and approvals without reading protected inputs. "
        "Each item then rechecks its own approval; runtime failure does not roll back other items. "
        "Only an entirely completed batch exits 0.",
    )
    run.add_argument("--workspace")
    run.add_argument("--candidate", required=True, action="append", help="Frozen candidate; repeat in approval order")
    run.add_argument("--authorization-id", required=True, action="append", help="Distinct approval for each candidate")
    run.add_argument("--acknowledge-overlap", action="store_true", help="Acknowledge the reviewed overlap for these uses")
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
        return 3 if args.command == "run" and result["status"] in {"blocked", "partial", "warning"} else 0
    except _OPERATOR_ERRORS as error:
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
    selected = list(zip(candidates, authorizations, strict=True))
    if len(selected) > 1:
        return _run_native_batch(roots, store, selected, limits=limits, acknowledge_overlap=args.acknowledge_overlap)
    (key, use), = selected
    bundle = store.bundle(key)
    if not is_native_etf(bundle):
        return validate(roots, store, key, use, limits=limits, acknowledge_overlap=args.acknowledge_overlap)
    return execute_native_etf(roots, store, key, use, bundle, limits=limits,
                              acknowledge_overlap=args.acknowledge_overlap)


def _batch_summary(status, kind, rows):
    return {
        "status": status, "scope": "validation", "data_kind": kind, "candidate_count": len(rows),
        "counts": {outcome: sum(row["outcome"] == outcome for row in rows) for outcome in _BATCH_OUTCOMES},
        "results": rows,
    }


def _batch_rejected(selected, kind, message):
    # The request itself determines order and count. Rejection must not
    # disclose which frozen identities, approvals or reports were found.
    rows = [{"outcome": "not_executed"} for _ in selected]
    return {**_batch_summary("error", kind, rows), "stage": "run", "error": message}


def _run_native_batch(roots, store, selected, *, limits, acknowledge_overlap):
    # Basic preflight reads only sealed frozen records and approval bindings.
    # Source/runtime checks and every protected operation belong to an item.
    try:
        inputs = [(key, use, store.bundle(key)) for key, use in selected]
        if any(not is_native_etf(bundle) or "native_split" not in bundle for _, _, bundle in inputs):
            return _batch_rejected(selected, "unknown", "An ETF Validation batch needs native frozen candidates only")
        kinds = {bundle["candidate"]["runtime_identity"]["data_kind"] for _, _, bundle in inputs}
    except _OPERATOR_ERRORS:
        return _batch_rejected(selected, "unknown", "Verify all frozen candidate identities before trying the batch again")
    if not kinds <= {"synthetic", "real"}:
        return _batch_rejected(selected, "unknown", "Verify the frozen data kind before trying the batch again")
    if len(kinds) != 1:
        return _batch_rejected(selected, "mixed", "An ETF Validation batch cannot mix real and synthetic frozen candidates")
    kind, = kinds
    try:
        for key, use in selected:
            store.require_authorization(key, use)
    except _OPERATOR_ERRORS:
        return _batch_rejected(selected, kind, "Verify an active operator authorization for each exact frozen candidate")

    rows = []
    for key, use, bundle in inputs:
        try:
            result = execute_native_etf(roots, store, key, use, bundle, limits=limits,
                                        acknowledge_overlap=acknowledge_overlap)
            status = result["status"]
            if (status not in {"completed", "blocked", "error", "warning"} or result.get("data_kind", kind) != kind
                    or (status == "completed" and (result.get("data_kind") != kind
                                                   or not result.get("validation_receipt_id")))):
                raise ValueError("Unexpected native ETF Validation outcome")
        except _BATCH_ITEM_ERRORS:
            result = {"status": "error", "stage": "candidate_execution",
                      "error": "Candidate could not be verified or executed. Check current authority, source and runtime."}
        outcome = {"completed": "success", "warning": "not_executed"}.get(result["status"], "failed")
        rows.append({**result, "candidate_digest": key, "authorization_id": use,
                     "data_kind": kind, "outcome": outcome})
    successful = sum(row["outcome"] == "success" for row in rows)
    status = "completed" if successful == len(rows) else "partial" if successful else "blocked"
    return _batch_summary(status, kind, rows)


if __name__ == "__main__":
    raise SystemExit(main())
