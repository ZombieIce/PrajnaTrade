"""Independent named price-only Validation; real execution is not enabled in this rehearsal."""

import base64
import fcntl
import os
from contextlib import contextmanager

from prajna_core.contracts.schema import digest
from prajna_core.data.etf_events import share_events
from prajna_core.data.etf_portfolio import run_validation_portfolio
from prajna_core.registry.compute import prepare_environment
from prajna_core.registry.packages import package_from_sources
from prajna_core.registry.runner import RestrictedRunner
from prajna_core.workspace.installed_runtime import validation_runtime_pin

from .named_authority import NamedValidationAuthority, check_named_authority
from .observed_freeze import frozen_summary


def _package(roots, bundle):
    bound = bundle["candidate"]
    runtime = bound["runtime_identity"]
    package = package_from_sources({key: base64.b64decode(value, validate=True) for key, value in bundle["sources"].items()})
    if runtime["environment_lock"] is not None:
        package, _ = prepare_environment(roots.root, package, environment_lock=runtime["environment_lock"])
    package.verified_library()
    if (package.identity(bundle["parameters"]).to_json() != bound["strategy_code_identity"]
            or validation_runtime_pin(roots, runtime["data_kind"]) != {
                key: runtime[key] for key in ("runtime_sha256", "revision", "workspace_ref")
            }):
        raise ValueError("Frozen installed runtime or strategy changed")
    return package


def _report(summary, projection, trial, authorization_id, usage):
    sessions = summary["scoring_sessions"]
    roles = summary["execution_rules"]["account_roles"]
    complete = True
    for name, variant in roles.items():
        ledger = trial[name]
        account_complete = (ledger["settled"] and ledger["variant"] == variant["variant"]
                            and [row["date"] for row in ledger["equity_curve"]] == sessions
                            and all(row["nav"] is not None for row in ledger["equity_curve"]))
        ledger["metrics"]["complete_interval"] = account_complete
        ledger.update(scope="validation", data_kind=summary["data_kind"])
        complete = complete and account_complete
    complete = complete and trial["benchmark_members"] == summary["execution_rules"]["benchmark_members"]
    return {
        **summary, "status": "completed" if complete else "blocked",
        "authorization_id": authorization_id, **usage, "history_status": "unknown",
        "assessment_kind": "synthetic_validation_rehearsal", "independence_verified": False,
        **{name: trial[name] for name in roles}, "execution_basis": trial["execution_basis"],
        "benchmark_members": trial["benchmark_members"], "limits": trial["limits"],
        "warmup_sessions": {"bars": projection["warmup"]}, "evidence_gaps": projection["gaps"],
    }


@contextmanager
def _serialized_use(store, authorization_id):
    lock = store.path.parent / ("named-use-" + digest(authorization_id) + ".lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def execute_named_validation(roots, store, identity, authorization_id, *, acknowledge_overlap=False):
    authority = NamedValidationAuthority(identity, authorization_id)
    check_named_authority(roots, authority, reserved=False)
    with _serialized_use(store, authorization_id):
        return _execute(roots, store, identity, authorization_id, acknowledge_overlap=acknowledge_overlap)


def _execute(roots, store, identity, authorization_id, *, acknowledge_overlap=False):
    """Grant, actual reserve, isolated execution, report publication; no grant inference from the ID."""
    authority = NamedValidationAuthority(identity, authorization_id)
    bundle = check_named_authority(roots, authority, reserved=False)
    summary = frozen_summary(bundle)
    package = _package(roots, bundle)
    RestrictedRunner().check_available()
    cached, usage = store.reserve(bundle, authorization_id, acknowledge_overlap=acknowledge_overlap)
    if usage.get("status") == "warning":
        return usage
    if cached:
        check_named_authority(roots, authority, reserved=False)
        return store.report(cached)
    check_named_authority(roots, authority)
    from contextlib import ExitStack, closing

    from prajna_core.data.etf_personal_validation import read_personal_validation_projection

    with ExitStack() as transaction:
        db = transaction.enter_context(closing(store.connect()))
        # Keep the final Data-side read-only authority check possible even if
        # a staged report spans many pages; acquire the exclusive lock only at commit.
        db.execute("PRAGMA cache_spill=OFF")
        transaction.enter_context(db)
        projection, checkpoint = transaction.enter_context(read_personal_validation_projection(roots, authority))
        if projection["dev_calendar"] != summary["scoring_sessions"]:
            raise ValueError("Validation projection differs from the frozen trailing calendar")
        rules = summary["execution_rules"]
        projection["share_events"] = share_events(rules["symbol_order"],
                                                   projection["warmup"] + projection["dev_calendar"],
                                                   data_kind=summary["data_kind"])
        trial = run_validation_portfolio(projection, package, summary["parameters"], options=summary["cost_rules"],
                                         score_start=summary["scoring_sessions"][0], checkpoint=checkpoint,
                                         include_cash=rules["include_cash"])
        report = _report(summary, projection, trial, authorization_id, usage)
        _package(roots, bundle)
        checkpoint()
        return store.stage_publish(db, report)


def verified_named_release(roots, release_id):
    """Return only an exact independently completed and human-confirmed synthetic rehearsal release."""
    from contextlib import closing

    from prajna_core.data.etf_personal_dataset import open_personal_validation_reference

    from .observed_store import ObservedStore

    store = ObservedStore(roots.data, read_only=True)
    release = store.release(release_id)
    bundle = store.bundle(release.candidate_digest)
    report = store.report(release.validation_receipt_id)
    summary = frozen_summary(bundle)
    if (summary["runtime_identity"]["engine"] != "prajna-named-etf-validation-v1"
            or release.data_kind != "synthetic" or report.get("assessment_kind") != "synthetic_validation_rehearsal"
            or report.get("benchmark_members") != summary["execution_rules"]["benchmark_members"]):
        raise ValueError("Release is not an approved named Validation rehearsal")
    _package(roots, bundle)
    ref = bundle["named_reference"]
    parent = ref.get("parent")
    opts = {"parent_dataset_name": parent["dataset_name"], "parent_version_id": parent["dataset_id"]} if parent else {}
    with open_personal_validation_reference(roots, ref["dataset_name"], version_id=ref["dataset_id"], **opts) as (actual, checkpoint):
        if actual != ref:
            raise ValueError("The exact named source and original parent no longer match")
        with closing(store.connect()) as db:
            if db.execute("SELECT 1 FROM named_release_revocations WHERE release_id=?", (release_id,)).fetchone():
                raise ValueError("Named release has been revoked")
        checkpoint()
    return release, bundle, report
