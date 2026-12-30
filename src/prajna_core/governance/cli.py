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
    freeze.add_argument("--parent-dataset")
    freeze.add_argument("--parent-version")
    freeze.add_argument("--personal-validation", action="store_true", help="Personal historical evaluation, not independent formal Validation")
    inspect = commands.add_parser("inspect", help="Check a named ETF trial without reading held-out prices")
    inspect.add_argument("--workspace")
    inspect.add_argument("--dataset", required=True)
    inspect.add_argument("--dataset-version")
    inspect.add_argument("--parent-dataset")
    inspect.add_argument("--parent-version")
    inspect.add_argument("--run", required=True)
    inspect.add_argument("--personal-validation", action="store_true")
    freeze.add_argument("--run", required=True, help="Exact completed Discovery run")
    authorize = commands.add_parser("authorize", help="Record a separate explicit named Validation use approval")
    authorize.add_argument("--workspace")
    authorize.add_argument("--candidate", required=True)
    authorize.add_argument("--authorization-id", required=True)
    authorize.add_argument("--approved-by", required=True)
    authorize.add_argument("--expires-at", required=True)
    authorize.add_argument("--confirm", action="store_true")
    authorize.add_argument("--acknowledge-unknown", action="store_true")
    authorize.add_argument("--personal-validation", action="store_true")
    revoke = commands.add_parser("revoke-authorization")
    revoke.add_argument("--workspace")
    revoke.add_argument("--authorization-id", required=True)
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
    admit.add_argument("--personal-validation", action="store_true", help="Explicit personal Validation mode")
    admit.add_argument("--real-market-simulation", action="store_true", help="Separate real personal simulation version admission; not account opening")
    admit.add_argument("--acknowledge-unknown", action="store_true", help="Acknowledge unknown historical independence and usage")
    admit.add_argument("--expires-at", help="Real personal version admission expiry with timezone")
    revoke_release = commands.add_parser("revoke-release")
    revoke_release.add_argument("--workspace")
    revoke_release.add_argument("--release", required=True)
    release = commands.add_parser("release")
    release.add_argument("--workspace")
    release.add_argument("--release", required=True)
    release.add_argument("--personal-validation", action="store_true")
    release.add_argument("--real-market-simulation", action="store_true")
    args = parser.parse_args(argv)
    try:
        roots = resolve_workspace(args.workspace)
        if args.command in {"freeze", "inspect"}:
            if args.dataset:
                from .named_etf import inspect_named_trial

                with inspect_named_trial(roots, args.dataset, args.run, version_id=args.dataset_version,
                                        freeze=args.command == "freeze", parent_dataset=args.parent_dataset,
                                        parent_version=args.parent_version, personal_validation=args.personal_validation) as result:
                    pass
                print(canonical_json(result))
                return 0 if result["status"] in {"ready_to_freeze", "frozen"} else 3
            if args.personal_validation:
                raise ValueError("Personal Validation requires a named ETF dataset")
            if args.dataset_version is not None or args.parent_dataset is not None or args.parent_version is not None:
                raise ValueError("--dataset-version requires --dataset")
        store = ObservedStore(roots.data)
        if args.command == "authorize":
            from .named_authority import grant_named

            result = grant_named(roots, store, args.candidate, args.authorization_id,
                                 approved_by=args.approved_by, expires_at=args.expires_at,
                                 confirm=args.confirm, acknowledge_unknown=args.acknowledge_unknown,
                                 personal_validation=args.personal_validation)
        elif args.command == "revoke-authorization":
            from .named_authority import revoke_named

            result = revoke_named(store, args.authorization_id)
        elif args.command == "revoke-release":
            result = store.revoke_named_release(args.release)
        elif args.command == "freeze":
            result = store.freeze(selected_candidate(roots, args.strategy, args.run))
        elif args.command == "history":
            result = store.history(args.candidate)
        elif args.command == "run":
            result = validate(roots, store, args.candidate, args.authorization_id,
                              limits=RunnerLimits.parse_overrides(args.worker_limits),
                              acknowledge_overlap=args.acknowledge_overlap)
        elif args.command == "report":
            result = store.report(args.receipt)
            if result["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1":
                from .named_validation import verify_named_report_view

                verify_named_report_view(roots, store, result["candidate_digest"])
        else:
            if args.command == "admit":
                bundle = store.bundle(args.candidate)
                if bundle["candidate"]["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1":
                    from .named_validation import admit_named

                    release = admit_named(roots, store, args.candidate, args.receipt, admission_id=args.admission_id,
                                          approved_by=args.approved_by, confirm=args.confirm, personal_validation=args.personal_validation,
                                          real_market_simulation=args.real_market_simulation, acknowledge_unknown=args.acknowledge_unknown,
                                          expires_at=args.expires_at)
                else:
                    if args.personal_validation or args.real_market_simulation or args.acknowledge_unknown or args.expires_at is not None:
                        raise ValueError("Personal Validation admission requires a named ETF candidate")
                    release = store.admit(args.candidate, args.receipt, admission_id=args.admission_id,
                                          approved_by=args.approved_by, confirm=args.confirm)
            else:
                release = store.release_record(args.release)
                bundle = store.bundle(release.candidate_digest)
                if bundle["candidate"]["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1":
                    from .named_validation import (
                        verified_named_forward_release,
                        verified_named_release,
                        verified_personal_named_release,
                    )

                    if args.real_market_simulation and not args.personal_validation:
                        raise ValueError("Real market simulation release requires explicit personal Validation mode")
                    verifier = (verified_named_forward_release if args.real_market_simulation else
                                verified_personal_named_release if args.personal_validation else verified_named_release)
                    release, _, _ = verifier(roots, args.release)
                elif args.personal_validation or args.real_market_simulation:
                    raise ValueError("Personal Validation release requires a named ETF candidate")
            result = {"status": "approved_tracking", **release.to_json()}
            if args.real_market_simulation:
                result["account_authorized"] = False
        print(daily_report_json(result) if args.command == "report" else canonical_json(result))
        if result["status"] == "error":
            return 2
        return 3 if args.command == "run" and result["status"] in {"blocked", "warning"} else 0
    except (ArithmeticError, LookupError, OSError, RuntimeError, SyntaxError, TypeError, ValueError, sqlite3.Error) as error:
        print(canonical_json({"status": "error", "stage": args.command, "error": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
