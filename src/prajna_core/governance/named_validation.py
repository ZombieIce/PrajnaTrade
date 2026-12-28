"""Independent named price-only Validation; personal and strict scopes never interchange."""

import base64
import fcntl
import json
import os
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import UTC, datetime
from threading import get_ident

from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.etf_events import share_events
from prajna_core.data.etf_portfolio import run_validation_portfolio
from prajna_core.registry.compute import prepare_environment
from prajna_core.registry.packages import package_from_sources
from prajna_core.registry.runner import RestrictedRunner
from prajna_core.workspace.installed_runtime import (
    personal_validation_runtime,
    validation_runtime_pin,
)

from .named_authority import (
    NamedValidationAuthority,
    begin_attempt,
    check_named_authority,
    record_attempt,
    record_failure,
)
from .named_grant_check import named_validation_profile
from .named_tracking_policy import (
    PERSONAL_TRACKING,
    check_tracking_policy,
    tracking_policy,
)
from .observed_freeze import frozen_summary


def _package(roots, bundle):
    bound = bundle["candidate"]
    runtime = bound["runtime_identity"]
    package = package_from_sources({key: base64.b64decode(value, validate=True) for key, value in bundle["sources"].items()})
    mode, _, _ = named_validation_profile(bundle)
    if mode == "personal_validation" and (runtime["environment_lock"] is not None or "requirements.txt" in package.sources):
        raise ValueError("Personal Validation requires the original strategy dependency identity")
    if runtime["environment_lock"] is not None:
        package, _ = prepare_environment(roots.root, package, environment_lock=runtime["environment_lock"])
    package.verified_library()
    if mode == "personal_validation":
        current = personal_validation_runtime(roots)
        if runtime["environment_lock"] is not None or digest(package.manifest) != runtime["manifest_digest"]:
            raise ValueError("Original personal strategy environment or manifest differs")
    else:
        current = validation_runtime_pin(roots, runtime["data_kind"])
    if (package.identity(bundle["parameters"]).to_json() != bound["strategy_code_identity"]
            or any(runtime.get(key) != value for key, value in current.items())):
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
    rules = summary["execution_rules"]
    complete = complete and trial["benchmark_members"] == rules["benchmark_members"]
    personal = rules["validation_mode"] == "personal_validation"
    if personal and (set(roles) != {"candidate", "benchmark", "buy_hold"}
                     or trial["options"] != summary["cost_rules"]
                     or any(rules.get(key) != value for key, value in trial["execution_policy"].items())):
        raise ValueError("Personal Validation changed original account or economic rules")
    return {
        **summary, "status": "completed" if complete else "blocked",
        "authorization_id": authorization_id, **usage, "history_status": "unknown",
        "assessment_kind": "personal_historical_validation" if personal else "synthetic_validation_rehearsal",
        "independence_verified": False,
        **({"formal_validation_eligible": False, "shadow_eligible": False, "historical_runtime_status": "unknown",
            "use_count": None, "known_record_count": usage["use_number"],
            "original_discovery_execution_basis": rules["discovery_execution_basis"],
            "historical_use_limitation": "Registered usage is incomplete; not a first independent blind validation."}
           if personal else {}),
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
    from prajna_core.data.etf_personal_dataset import personal_read_scope

    with personal_read_scope():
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
    cached, usage = _reserve_with_source(roots, store, authority, bundle, acknowledge_overlap=acknowledge_overlap)
    if usage.get("status") == "warning":
        return usage
    if cached:
        read = read_named_report(roots, store, cached)
        check_named_authority(roots, authority, reserved=False)
        return read
    check_named_authority(roots, authority)
    attempt = begin_attempt(roots, store, authority, bundle)
    try:
        return _replay(roots, store, authority, bundle, package, summary, usage, attempt)
    except (ArithmeticError, LookupError, OSError, RuntimeError, SyntaxError, TypeError, ValueError, sqlite3.Error):
        record_failure(store, authority, attempt)
        raise



def _reserve_with_source(roots, store, authority, bundle, *, acknowledge_overlap):
    from contextlib import closing

    from prajna_core.data.etf_personal_dataset import (
        checked_personal_validation_reference,
        open_personal_validation_reference,
    )

    from .named_grant_check import check_record

    reference = bundle["named_reference"]
    if named_validation_profile(bundle)[0] == "personal_validation":
        with closing(store.connect()) as db:
            def finalize():
                check_record(db, roots, authority, bundle, reserved=False)
                db.execute("PRAGMA busy_timeout=0")
                db.commit()

            try:
                with checked_personal_validation_reference(roots, reference, finalize=finalize):
                    db.execute("BEGIN IMMEDIATE")
                    return store.stage_reserve(db, bundle, authority.authorization_id,
                                               acknowledge_overlap=acknowledge_overlap, named_roots=roots)
            finally:
                if db.in_transaction:
                    db.rollback()
    parent = reference.get("parent")
    options = {"parent_dataset_name": parent["dataset_name"], "parent_version_id": parent["dataset_id"]} if parent else {}
    with closing(store.connect()) as db, db:
        with open_personal_validation_reference(roots, reference["dataset_name"], version_id=reference["dataset_id"],
                                               **options) as (verified, checkpoint):
            if verified != reference:
                raise ValueError("Named source and original parent no longer match")
            checkpoint()
            db.execute("BEGIN IMMEDIATE")
            result = store.stage_reserve(db, bundle, authority.authorization_id,
                                         acknowledge_overlap=acknowledge_overlap, named_roots=roots)
            # The trusted Data lease protects withdrawal through this
            # checkpoint. A failed final check or elapsed grant rolls back
            # the uncommitted reservation. Later revocation retains its use.
            checkpoint()
            check_record(db, roots, authority, bundle, reserved=False)
        return result


def _replay(roots, store, authority, bundle, package, summary, usage, attempt):
    from contextlib import ExitStack, closing

    from prajna_core.data.etf_personal_validation import read_personal_validation_projection

    from .observed_store_io import frozen_read_scope

    with frozen_read_scope(), ExitStack() as transaction:
        db = transaction.enter_context(closing(store.connect()))
        # Keep the final Data-side read-only authority check possible even if
        # a staged report spans many pages; acquire the exclusive lock only at commit.
        db.execute("PRAGMA cache_spill=OFF")
        transaction.enter_context(db)

        def finalize():
            from .named_grant_check import check_record

            check_record(db, roots, authority, bundle, reserved=False)
            db.execute("PRAGMA busy_timeout=0")
            db.commit()

        options = {"finalize": finalize} if named_validation_profile(bundle)[0] == "personal_validation" else {}
        projection, checkpoint = transaction.enter_context(read_personal_validation_projection(roots, authority, **options))
        if projection["dev_calendar"] != summary["scoring_sessions"]:
            raise ValueError("Validation projection differs from the frozen trailing calendar")
        rules = summary["execution_rules"]
        projection["share_events"] = share_events(rules["symbol_order"],
                                                   projection["warmup"] + projection["dev_calendar"],
                                                   data_kind=summary["data_kind"])
        trial = run_validation_portfolio(projection, package, summary["parameters"], options=summary["cost_rules"],
                                         score_start=summary["scoring_sessions"][0], checkpoint=checkpoint,
                                         include_cash=rules["include_cash"])
        report = _report(summary, projection, trial, authority.authorization_id, {**usage, "attempt": attempt})
        _package(roots, bundle)
        checkpoint()
        result = store.stage_publish(db, report, named_roots=roots)
        record_attempt(db, authority.authorization_id, attempt, report["status"])
        return result


_ACTIVE_NAMED_RELEASE = ContextVar("active_named_release", default=None)


def _lease_roots(roots):
    physical = roots.root.resolve(strict=True)
    info = physical.stat()
    return (physical, info.st_dev, info.st_ino, roots.to_json())


def _release_route(release, bundle):
    mode, kind, _ = named_validation_profile(bundle)
    if release.data_kind != kind:
        raise ValueError("Named release provenance differs from the candidate")
    return PERSONAL_TRACKING if kind == "real" else mode


def _current_named_lease(roots, release_id, expected_mode):
    active = _ACTIVE_NAMED_RELEASE.get()
    if active is None:
        return None
    expected_roots, thread, release, bundle, report, checkpoint = active
    if thread != get_ident() or expected_roots != _lease_roots(roots) or release.release_id != release_id:
        raise ValueError("Cannot use an active named release lease for another owner, release or thread")
    if _release_route(release, bundle) != expected_mode:
        raise ValueError("Named release lease belongs to a different Validation mode")
    checkpoint()
    return release, deepcopy(bundle), deepcopy(report)


@contextmanager
def _open_named_release_lease(roots, release_id, candidate_digest, expected_mode, *, finalize=None):
    """Hold exact active governance release and current source lease together.

    Read and existing synthetic consumers keep their original custody.
    Dedicated account writers may supply a staged transaction finalizer,
    invoked after the final source and release checks under both locks.
    The lease itself is not data-read or account-opening authorization.
    """
    from contextlib import closing

    from prajna_core.data.etf_personal_dataset import (
        checked_personal_validation_reference,
        open_personal_validation_reference,
        require_active_personal_validation_reference,
        require_no_personal_dataset_lease,
    )

    from .observed_store import ObservedStore
    from .release_lock import named_release_guard

    if finalize is not None and (expected_mode not in (PERSONAL_TRACKING, "personal_validation")
                                 or not callable(finalize)):
        raise ValueError("Only a dedicated personal named account lease can finalize a staged transaction")
    if _ACTIVE_NAMED_RELEASE.get() is not None:
        raise ValueError("A named release lease already holds the non-reentrant source locks")
    require_no_personal_dataset_lease()
    sha256_text(release_id, "release_id")
    sha256_text(candidate_digest, "candidate_digest")
    store = ObservedStore(roots.data, read_only=True)
    with named_release_guard(store.path.parent):
        release = store.release_record(release_id)
        if release.candidate_digest != candidate_digest:
            raise ValueError("Named release differs from the requested candidate")
        bundle = store.bundle(release.candidate_digest)
        report = store.report(release.validation_receipt_id)
        summary = frozen_summary(bundle)
        mode, kind, assessment = named_validation_profile(bundle)
        if (_release_route(release, bundle) != expected_mode
                or report.get("assessment_kind") != assessment
                or (mode == "personal_validation" and (report.get("independence_verified") is not False
                    or report.get("formal_validation_eligible") is not False or report.get("shadow_eligible") is not False))
                or report.get("benchmark_members") != summary["execution_rules"]["benchmark_members"]):
            raise ValueError("Release is not an approved named Validation assessment")
        if (finalize is not None and expected_mode == "personal_validation"
                and (kind != "synthetic" or report.get("data_kind") != "synthetic"
                     or bundle["named_reference"].get("data_kind") != "synthetic")):
            raise ValueError("Synthetic forward drill writer requires synthetic report and source")
        _package(roots, bundle)
        if kind == "real":
            RestrictedRunner().check_available()
            admission = release.to_json()["admission_record"]
            check_tracking_policy(bundle, admission.get("personal_tracking_policy"), admission["approved_at"], roots=roots)
        ref = bundle["named_reference"]
        parent = ref.get("parent")
        opts = {"parent_dataset_name": parent["dataset_name"], "parent_version_id": parent["dataset_id"]} if parent else {}
        live, token = False, None

        def final_account_commit():
            # The checked Data opener calls this only after its final current
            # check and while holding both source locks. Keep the release
            # token alive until this callback finishes. Do not recheck after
            # a successful account commit.
            checkpoint()
            finalize()

        @contextmanager
        def source_lease():
            if finalize is None:
                with open_personal_validation_reference(
                        roots, ref["dataset_name"], version_id=ref["dataset_id"], **opts) as (actual, current):
                    yield actual, current
                return

            def current():
                require_active_personal_validation_reference(roots, ref)

            with checked_personal_validation_reference(roots, ref, finalize=final_account_commit):
                yield ref, current
        try:
            with source_lease() as (actual, source_current):
                if actual != ref:
                    raise ValueError("The exact named source and original parent no longer match")
                live = True
                creator_thread, creator_roots = get_ident(), _lease_roots(roots)

                def checkpoint():
                    if not live:
                        raise ValueError("The named release lease is no longer active")
                    if ((kind == "real" or finalize is not None)
                            and (get_ident() != creator_thread or _lease_roots(roots) != creator_roots)):
                        raise ValueError("Named write or real release lease belongs to a different thread or owner")
                    source_current()
                    if (store.release_record(release_id) != release or store.bundle(candidate_digest) != bundle
                            or store.report(release.validation_receipt_id) != report):
                        raise ValueError("Named release evidence has changed")
                    with closing(store.connect()) as db:
                        if db.execute("SELECT 1 FROM named_release_revocations WHERE release_id=?", (release_id,)).fetchone():
                            raise ValueError("Named release has been revoked")
                    if kind == "real":
                        check_tracking_policy(bundle, admission["personal_tracking_policy"], admission["approved_at"], roots=roots)
                    if kind == "real" or finalize is not None:
                        _package(roots, bundle)
                    source_current()

                checkpoint()
                token = _ACTIVE_NAMED_RELEASE.set((_lease_roots(roots), get_ident(), release, bundle, report, checkpoint))
                try:
                    yield release, deepcopy(bundle), deepcopy(report), checkpoint
                finally:
                    if finalize is None:
                        # Preserve the original read/synthetic lease lifetime.
                        live = False
                        _ACTIVE_NAMED_RELEASE.reset(token)
                        token = None
        finally:
            # On the dedicated write route the Data finalizer has already run,
            # or failed before committing. Only cleanup belongs here.
            live = False
            if token is not None:
                _ACTIVE_NAMED_RELEASE.reset(token)


@contextmanager
def open_named_release_lease(roots, release_id, candidate_digest):
    """Strict synthetic release only, never a personal research release."""
    with _open_named_release_lease(roots, release_id, candidate_digest, "ordinary") as verified:
        yield verified


@contextmanager
def open_personal_named_release_lease(roots, release_id, candidate_digest):
    """Explicitly admitted personal synthetic rehearsal, with live source/release custody."""
    with _open_named_release_lease(roots, release_id, candidate_digest, "personal_validation") as verified:
        yield verified


@contextmanager
def open_personal_synthetic_forward_drill_write_lease(roots, release_id, candidate_digest, *, finalize):
    """Trusted synthetic forward-drill activation or opening-stage writer only.

    Hold the exact personal synthetic release and original Data custody
    through the final checked commit. This is not an approval, source grant,
    activation, order, or account authority. The consumer must independently
    check its staged synthetic account transaction and each approved source;
    keep those source locks and the account lock alive through this exit.
    Never use this lease for a real, ordinary or historical replay writer.
    """
    if not callable(finalize):
        raise ValueError("A staged synthetic forward drill transaction finalizer is required")
    with _open_named_release_lease(roots, release_id, candidate_digest, "personal_validation",
                                   finalize=finalize) as verified:
        yield verified


@contextmanager
def open_named_forward_release_lease(roots, release_id, candidate_digest):
    """Explicitly admitted real personal simulation version, never account or data permission."""
    with _open_named_release_lease(roots, release_id, candidate_digest, PERSONAL_TRACKING) as verified:
        yield verified


@contextmanager
def open_named_forward_account_lease(roots, release_id, candidate_digest, *, finalize):
    """Trusted real pending account writer; commit once after final R/Data custody.

    The consumer must independently approve and stage its own account write
    under its account lock, acquired only after this lease yields. Keep that
    lock and transaction alive through this context's successful exit.
    This finalizer is not itself account or observation authority.
    """
    if not callable(finalize):
        raise ValueError("A staged real account transaction finalizer is required")
    with _open_named_release_lease(roots, release_id, candidate_digest, PERSONAL_TRACKING,
                                   finalize=finalize) as verified:
        yield verified


@contextmanager
def open_named_forward_data_authorization_lease(roots, release_id, candidate_digest, *, finalize):
    """Trusted write for a separately approved Data grant of an already opened real account.

    Like account opening, hold exact real R/C/V and original Validation Data
    custody until the final checked commit. The consumer independently checks
    the existing account, new source/usage approval and source custody; take
    those source locks and then the account lock only after this lease yields.
    Keep both and the staged transaction alive through this context's finalizer.
    This lease does not create an account, sign Data rights or authorize a read.
    """
    if not callable(finalize):
        raise ValueError("A staged real Data authorization transaction finalizer is required")
    with _open_named_release_lease(roots, release_id, candidate_digest, PERSONAL_TRACKING,
                                   finalize=finalize) as verified:
        yield verified


@contextmanager
def open_named_forward_economic_lease(roots, release_id, candidate_digest, *, finalize):
    """Trusted real account activation/open/close writer's R/Data custody.

    This is neither an economic grant nor an approval or transaction issuer.
    The account owner must independently check its activation or phase, exact
    live account and Data grants, source rights and staged transaction. After
    this lease yields, acquire independent history/forward source custody in
    the fixed order, then the account lock. Keep them through the checked
    one-use finalizer, with no post-commit check or deferred callback.
    """
    if not callable(finalize):
        raise ValueError("A staged real economic transaction finalizer is required")
    with _open_named_release_lease(roots, release_id, candidate_digest, PERSONAL_TRACKING,
                                   finalize=finalize) as verified:
        yield verified



def named_release_validation_mode(roots, release_id):
    """Immutable routing classification only; not current release or account authority."""
    from .observed_store import ObservedStore

    store = ObservedStore(roots.data, read_only=True)
    release = store.release_record(release_id)
    return _release_route(release, store.bundle(release.candidate_digest))


def _verified_named_release(roots, release_id, expected_mode):
    """Read-only convenience; does not keep the lease alive after return."""
    from .observed_store import ObservedStore

    active = _current_named_lease(roots, release_id, expected_mode)
    if active is not None:
        return active
    from prajna_core.data.etf_personal_dataset import require_no_personal_dataset_lease

    require_no_personal_dataset_lease()
    release = ObservedStore(roots.data, read_only=True).release_record(release_id)
    with _open_named_release_lease(roots, release_id, release.candidate_digest, expected_mode) as (checked, bundle, report, _):
        return checked, bundle, report


def verified_named_release(roots, release_id):
    """Strict named synthetic rehearsal only."""
    return _verified_named_release(roots, release_id, "ordinary")


def verified_personal_named_release(roots, release_id):
    """Personal named synthetic rehearsal with separate human admission only."""
    return _verified_named_release(roots, release_id, "personal_validation")


def verified_named_forward_release(roots, release_id):
    """Real personal simulation admission only, with current effective owner/source/expiry."""
    return _verified_named_release(roots, release_id, PERSONAL_TRACKING)


def restore_named_package(roots, release_id, candidate_digest):
    """Restore exact admitted package for a separately authorized synthetic consumer.

    Caller supplies identities only; the bundle is obtained from the current
    authoritative verifier. The returned package is not a data/account grant.
    """
    release, bundle, _ = verified_named_release(roots, release_id)
    if release.candidate_digest != candidate_digest:
        raise ValueError("Requested candidate differs from the exact named release")
    return _package(roots, bundle), bundle


def restore_personal_named_package(roots, release_id, candidate_digest):
    """Restore only an explicitly admitted personal synthetic strategy, never a grant."""
    release, bundle, _ = verified_personal_named_release(roots, release_id)
    if release.candidate_digest != candidate_digest:
        raise ValueError("Requested candidate differs from the exact personal named release")
    return _package(roots, bundle), bundle


def restore_named_forward_package(roots, release_id, candidate_digest):
    """Restore exactly the admitted real personal package; not a market-data grant."""
    release, bundle, _ = verified_named_forward_release(roots, release_id)
    if release.candidate_digest != candidate_digest:
        raise ValueError("Requested candidate differs from the exact real personal release")
    return _package(roots, bundle), bundle


def admit_named(roots, store, identity, receipt, *, admission_id, approved_by, confirm, personal_validation=False,
                real_market_simulation=False, acknowledge_unknown=False, expires_at=None):
    """Sign only under current source custody and exact installed runtime."""
    from contextlib import ExitStack, closing

    from prajna_core.data.etf_personal_dataset import open_personal_validation_reference

    if not confirm:
        raise ValueError("Explicit human approval required: --confirm")
    bundle = store.bundle(identity)
    mode, kind, _ = named_validation_profile(bundle)
    if real_market_simulation:
        if not personal_validation or mode != "personal_validation" or kind != "real":
            raise ValueError("Real market simulation requires a real personal Validation candidate")
        policy = tracking_policy(roots, bundle, expires_at=expires_at, acknowledge_unknown=acknowledge_unknown)
        return _admit_personal_tracking(roots, store, identity, receipt, admission_id=admission_id,
                                        approved_by=approved_by, confirm=confirm, policy=policy)
    if acknowledge_unknown or expires_at is not None or kind != "synthetic" or (mode == "personal_validation") != personal_validation:
        raise ValueError("Named admission requires matching explicit mode and synthetic rehearsal; real release requires separate approval")
    _package(roots, bundle)
    ref = bundle["named_reference"]
    parent = ref.get("parent")
    options = {"parent_dataset_name": parent["dataset_name"], "parent_version_id": parent["dataset_id"]} if parent else {}
    with ExitStack() as transaction:
        db = transaction.enter_context(closing(store.connect()))
        db.execute("PRAGMA cache_spill=OFF")
        transaction.enter_context(db)
        actual, checkpoint = transaction.enter_context(open_personal_validation_reference(
            roots, ref["dataset_name"], version_id=ref["dataset_id"], **options))
        if actual != ref:
            raise ValueError("Named parent/source custody differs")
        release = store.stage_admit(db, identity, receipt, admission_id=admission_id, approved_by=approved_by,
                                    confirm=confirm, personal_validation=personal_validation)
        _package(roots, bundle)
        checkpoint()
        return release


def _admit_personal_tracking(roots, store, identity, receipt, *, admission_id, approved_by, confirm, policy):
    """Sole real version-admission writer; no externally callable storage stage."""
    from contextlib import closing

    from prajna_core.data.etf_personal_dataset import (
        open_personal_validation_reference_for_admission,
        require_no_personal_dataset_lease,
    )

    from .observed_store import ObservedStore
    from .release_lock import named_release_guard

    require_no_personal_dataset_lease()
    if (confirm is not True or type(store) is not ObservedStore
            or ObservedStore(roots.data, read_only=True).path != store.path):
        raise ValueError("Real personal admission requires explicit operator confirmation in this workspace")
    identity = sha256_text(identity, "exact frozen candidate for personal tracking")
    receipt = sha256_text(receipt, "exact personal Validation receipt")
    bundle = store.bundle(identity)
    policy = deepcopy(policy)
    check_tracking_policy(bundle, policy, datetime.now(UTC).isoformat(), roots=roots)
    _package(roots, bundle)
    RestrictedRunner().check_available()
    ref = bundle["named_reference"]
    parent = ref.get("parent")
    options = {"parent_dataset_name": parent["dataset_name"], "parent_version_id": parent["dataset_id"]} if parent else {}
    with named_release_guard(store.path.parent, exclusive=True), closing(store.connect()) as db:
        release, committed = None, False
        creator_thread, creator_roots = get_ident(), _lease_roots(roots)

        def finalize():
            nonlocal committed
            if (committed or release is None or not db.in_transaction
                    or get_ident() != creator_thread or _lease_roots(roots) != creator_roots):
                raise ValueError("No exact staged personal tracking transaction")
            # Data has completed its final checkpoint and still holds both
            # source locks; release revocation also remains serialized.
            _package(roots, bundle)
            check_tracking_policy(bundle, policy, release.admission_record["approved_at"], roots=roots)
            db.commit()
            committed = True

        try:
            with open_personal_validation_reference_for_admission(
                    roots, ref["dataset_name"], version_id=ref["dataset_id"], finalize=finalize, **options) as (actual, checkpoint):
                if actual != ref or store.bundle(identity) != bundle:
                    raise ValueError("Named parent/source custody or immutable candidate differs")
                checkpoint()
                approved_at = datetime.now(UTC).isoformat()
                check_tracking_policy(bundle, policy, approved_at, roots=roots)
                selection = """SELECT release_id, candidate_digest, receipt_id, admission_id, approved_by, approved_at
                               FROM releases WHERE candidate_digest=? OR admission_id=?"""
                row = db.execute(selection, (identity, admission_id)).fetchone()
                if row:
                    if row[1:5] != (identity, receipt, admission_id, approved_by):
                        raise ValueError("Candidate or admission ID is already bound to another approval")
                    release = store.release_record(row[0])
                    if release.to_json()["admission_record"].get("personal_tracking_policy") != policy:
                        raise ValueError("Personal tracking admission already bound to another policy")
                else:
                    release = store.personal_tracking_release_artifact(identity, receipt, admission_id=admission_id,
                                                                      approved_by=approved_by, approved_at=approved_at,
                                                                      policy=policy)
                # Build from immutable C/V before taking EXCLUSIVE, since the
                # evidence reader uses its own connection. In the existing
                # rollback-journal store, obtaining EXCLUSIVE here means the
                # subsequent final checkpoint/commit cannot wait for a reader.
                # If we had to wait, expiry/source are checked *after* waiting.
                if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                    raise ValueError("Real personal admission requires the existing DELETE journal mode")
                db.execute("BEGIN EXCLUSIVE")
                # An independent connection could have changed journal mode
                # between the initial check and the acquired transaction.
                if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                    raise ValueError("Real personal admission journal mode changed before the transaction")
                db.execute("PRAGMA busy_timeout=0")
                if db.execute(selection, (identity, admission_id)).fetchone() != row:
                    raise ValueError("Admission binding changed before the transaction")
                frozen = db.execute("SELECT fingerprint,bundle FROM frozen WHERE candidate_digest=?", (identity,)).fetchone()
                recorded = db.execute("""SELECT uses.candidate_digest, reports.payload FROM reports
                                         JOIN uses USING(authorization_id) WHERE receipt_id=?""", (receipt,)).fetchone()
                if (frozen != (digest(bundle), canonical_json(bundle)) or recorded is None
                        or recorded[0] != identity or digest(json.loads(recorded[1])) != receipt):
                    raise ValueError("Actual immutable candidate or Validation receipt differs in the transaction")
                if row and db.execute("SELECT 1 FROM named_release_revocations WHERE release_id=?", (row[0],)).fetchone():
                    raise ValueError("Revoked release cannot be re-admitted under the old identity")
                check_tracking_policy(bundle, policy, approved_at, roots=roots)
                checkpoint()
                if row is None:
                    db.execute("INSERT INTO releases VALUES (?, ?, ?, ?, ?, ?)",
                               (release.release_id, identity, receipt, admission_id, approved_by, approved_at))
                    db.execute("INSERT INTO personal_tracking_admissions VALUES (?,?)",
                               (release.release_id, canonical_json(policy)))
            if not committed:
                raise ValueError("Personal tracking source did not finalize the transaction")
            return release
        finally:
            if db.in_transaction:
                db.rollback()


def verify_named_report_view(roots, store, identity):
    """Check the current viewing scope of a receipt already verified by the store."""
    from prajna_core.data.etf_personal_dataset import verify_personal_validation_report

    bundle = store.bundle(identity)
    ref = bundle["named_reference"]
    if named_validation_profile(bundle)[0] == "personal_validation":
        if digest(ref) != bundle["candidate"]["split_identity"]:
            raise ValueError("Named report differs from the original frozen reference")
        verify_personal_validation_report(roots, ref)
    else:
        _check_report_source(roots, ref)


def read_named_report(roots, store, receipt):
    """A run retry still requires the full source check."""
    report = store.report(receipt)
    bundle = store.bundle(report["candidate_digest"])
    _check_report_source(roots, bundle["named_reference"])
    return report


def _check_report_source(roots, ref):
    from prajna_core.data.etf_personal_dataset import open_personal_validation_reference

    parent = ref.get("parent")
    options = {"parent_dataset_name": parent["dataset_name"], "parent_version_id": parent["dataset_id"]} if parent else {}
    with open_personal_validation_reference(roots, ref["dataset_name"], version_id=ref["dataset_id"], **options) as (actual, checkpoint):
        if actual != ref:
            raise ValueError("Named report source and original parent differ")
        checkpoint()
