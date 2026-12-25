"""Account-bound real forward Data source contract; never an account writer.

Provider custody is deliberately unavailable until a lawful real adapter is
implemented. Detached shape checks or a caller-provided digest are not rights.
"""

import os
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from threading import get_ident

from prajna_core.contracts.schema import digest, session, sha256_text, text
from prajna_core.market.pit import observed_signal_clock
from prajna_core.workspace.setup import owner_workspace_reference

_PURPOSE = "personal_real_forward_data_only"
_SCOPE = "named_real_forward_data_scope_v1"
_SOURCE_SCOPE = "named_real_forward_source_reference_v1"
_GRANT_SCOPE = "named_real_forward_data_grant_v1"
# Status at the open and at closing are different facts, even if equal.
_FIELDS = ("etf_open", "opening_suspended", "etf_close", "previous_close",
           "closing_suspended", "share_event_coverage")

_WARMUP_PURPOSE = "personal_real_forward_historical_warmup_only"

REAL_FORWARD_DATA_PURPOSE = _PURPOSE
REAL_FORWARD_WARMUP_PURPOSE = _WARMUP_PURPOSE


class RealForwardSourceUnavailable(ValueError):
    """No currently lawful, independently verified real source or observations."""

def _stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Expected an aware real forward approval time")
    return stamp


def _dates(values, name):
    if not isinstance(values, list) or not values:
        raise ValueError(f"Expected exact {name} dates")
    if [session(day, name) for day in values] != sorted(set(values)):
        raise ValueError(f"Expected ordered distinct {name} dates")
    return values


def real_forward_data_scope(roots, identity, approval, release_id, candidate_id, receipt_id, account_id):
    """Derive required scope from the current account, not a client's source claims."""
    exact = {"scope": "named_real_pending_forward_account_v1", "mode": "forward", "data_kind": "real",
             "account_id": account_id, "release_id": release_id, "candidate_digest": candidate_id,
             "validation_receipt_id": receipt_id}
    for name in ("release_id", "candidate_digest", "validation_receipt_id"):
        sha256_text(exact[name], name)
    if any(identity.get(k) != v for k, v in exact.items()) or identity.get("validation_mode") != "personal_validation":
        raise ValueError("Real forward Data requires the exact current independently approved personal account")
    if approval.get("purpose") != "personal_real_forward_account_only":
        raise ValueError("Independent real forward account approval required")
    now = datetime.now(UTC)
    if not _stamp(approval["approved_at"]) <= now < _stamp(approval["expires_at"]):
        raise ValueError("Real forward account approval has expired or is not yet effective")
    text(approval["id"], "account approval id")
    text(approval["approved_by"], "account approved by")
    owner = owner_workspace_reference(roots)
    if (identity.get("owner") != owner or approval.get("owner") != owner
            or identity.get("operator_uid") != os.geteuid() or approval.get("operator_uid") != os.geteuid()
            or not _stamp(identity["admitted_at"]) <= _stamp(approval["approved_at"])
            or _stamp(approval["expires_at"]) > _stamp(identity["release_expires_at"])):
        raise ValueError("Real forward account owner or approval chronology differs")
    # The actual B1 verifier is responsible for matching the immutable release
    # and runtime to the owner; bind both its exact returned records here.
    pinned = identity["source_reference_digest"]
    sha256_text(pinned, "original named source reference")
    sha256_text(identity["validation_report_digest"], "exact Validation report")
    roles = identity["account_roles"]
    if set(roles) != {"candidate", "benchmark", "buy_hold"}:
        raise ValueError("Expected original three roles")
    members = set()
    for role in roles.values():
        values = role["members"]
        if not isinstance(values, list) or not values or len(values) != len(set(values)):
            raise ValueError("Expected the exact account members")
        members.update(text(value, "member") for value in values)
    members.discard("CASH")
    if not members:
        raise ValueError("Real forward Data requires market members")
    clock = identity["clock"]
    if clock != observed_signal_clock() or clock != observed_signal_clock(clock):
        raise ValueError("Real forward Data requires original Shanghai 15:31 signal clock")
    warmup = identity["warmup_sessions"]
    if type(warmup) is not int or warmup < 0:
        raise ValueError("Invalid original warmup count")
    return {
        "scope": _SCOPE, "purpose": _PURPOSE, "mode": "forward", "data_kind": "real",
        **{k: exact[k] for k in ("account_id", "release_id", "candidate_digest", "validation_receipt_id")},
        "account_approval_id": approval["id"], "account_identity_digest": digest(identity),
        "account_approval_digest": digest(approval), "workspace_ref": owner, "owner_uid": os.geteuid(),
        "validation_report_digest": identity["validation_report_digest"],
        "source_reference_digest": pinned, "symbols": sorted(members), "fields": list(_FIELDS),
        "clock": clock, "warmup_sessions": warmup, "admitted_at": identity["admitted_at"],
        "release_expires_at": identity["release_expires_at"],
        "validation_sessions": _dates(identity["validation_scoring_sessions"], "original Validation"),
        "validation_end": identity["validation_scoring_sessions"][-1],
    }


def check_real_forward_data_grant(scope, approval, source, grant, authorization_id):
    """Check detached source/grant metadata for exact correspondence only.

    This is not an issuer or evidence of provider authority. A future trusted
    source opener and actual ledger must supply and independently recheck
    these immutable records; no production caller accepts them as parameters.
    """
    source_fields = {"scope", "purpose", "data_kind", "account_scope_digest", "source_version",
                     "provider_permission_digest", "calendar_digest", "calendar", "permission_expires_at"}
    if (scope.get("scope") != _SCOPE or scope.get("purpose") != _PURPOSE or scope.get("data_kind") != "real"
            or not isinstance(source, dict) or set(source) != source_fields
            or source["scope"] != _SOURCE_SCOPE or source["purpose"] != _PURPOSE or source["data_kind"] != "real"
            or source["account_scope_digest"] != digest(scope)
            or digest(approval) != scope.get("account_approval_digest")):
        raise ValueError("Real forward source does not match exact account-bound Data scope")
    for name in ("source_version", "provider_permission_digest", "calendar_digest"):
        sha256_text(source[name], name)
    calendar = _dates(source["calendar"], "independent real forward calendar")
    if digest(calendar) != source["calendar_digest"] or len(calendar) <= scope["warmup_sessions"]:
        raise ValueError("Real source calendar must bind sufficient independent warmup and forward sessions")
    expected = {"scope": _GRANT_SCOPE, "data_kind": "real", "purpose": _PURPOSE,
                "data_authorization_id": text(authorization_id, "independent Data authorization id"),
                "account_scope_digest": digest(scope), "source_reference_digest": digest(source)}
    if (not isinstance(grant, dict) or set(grant) != set(expected) | {"approved_by", "approved_at", "expires_at"}
            or any(grant[k] != v for k, v in expected.items())):
        raise ValueError("Independent real forward Data grant does not match exact source and account")
    text(grant["approved_by"], "independent Data approver")
    approved, expires, now = _stamp(grant["approved_at"]), _stamp(grant["expires_at"]), datetime.now(UTC)
    if not (_stamp(approval["approved_at"]) <= approved <= now < expires
            <= min(_stamp(approval["expires_at"]), _stamp(source["permission_expires_at"]),
                   _stamp(scope["release_expires_at"]))):
        raise ValueError("Independent Data or provider permission expiry differs or has expired")



def _check_source(scope, source, purpose, source_reference_digest):
    """Check source metadata identity, not a substitute for actual provider custody."""
    expected = {
        "scope": "named_real_forward_warmup_source_reference_v1" if purpose == _WARMUP_PURPOSE else _SOURCE_SCOPE,
        "data_kind": "real", "purpose": purpose, "account_scope_digest": digest(scope),
    }
    fields = {"source_version", "provider_permission_digest", "calendar_digest", "permission_expires_at"}
    period = "sessions" if purpose == _WARMUP_PURPOSE else "calendar"
    if (scope.get("scope") != _SCOPE or scope.get("purpose") != _PURPOSE or scope.get("data_kind") != "real"
            or purpose not in (_PURPOSE, _WARMUP_PURPOSE) or not isinstance(source, dict)
            or set(source) != set(expected) | fields | {period}
            or any(source[k] != v for k, v in expected.items())
            or digest(source) != sha256_text(source_reference_digest, "real source reference digest")):
        raise ValueError("Real source does not match the independent purpose and exact account scope")
    for field in ("source_version", "provider_permission_digest", "calendar_digest"):
        sha256_text(source[field], field)
    if _stamp(source["permission_expires_at"]) <= datetime.now(UTC):
        raise ValueError("Real provider permission expired")
    dates = _dates(source[period], "independently admitted calendar/session dates")
    if purpose == _WARMUP_PURPOSE:
        if len(dates) != scope["warmup_sessions"]:
            raise ValueError("Independent historical source does not cover the exact warmup count")
    elif digest(dates) != source["calendar_digest"] or len(dates) <= scope["warmup_sessions"]:
        raise ValueError("Independent real source calendar differs or has insufficient warmup")


def check_real_forward_warmup_grant(scope, approval, source, grant, authorization_id):
    """Detached warmup grant shape; future actual D and usage checks remain separate."""
    if not isinstance(source, dict) or digest(approval) != scope.get("account_approval_digest"):
        raise ValueError("Independent historical account approval differs")
    _check_source(scope, source, _WARMUP_PURPOSE, digest(source))
    expected = {
        "scope": "named_real_forward_warmup_grant_v1", "data_kind": "real", "purpose": _WARMUP_PURPOSE,
        "account_scope_digest": digest(scope), "source_reference_digest": digest(source),
        "data_authorization_id": text(authorization_id, "historical Data authorization ID"),
    }
    if (not isinstance(grant, dict) or set(grant) != set(expected) | {"approved_by", "approved_at", "expires_at"}
            or any(grant[k] != v for k, v in expected.items())):
        raise ValueError("Separate independent historical warmup approval required")
    text(grant["approved_by"], "historical Data approver")
    approved, expires, now = _stamp(grant["approved_at"]), _stamp(grant["expires_at"]), datetime.now(UTC)
    if not (_stamp(approval["approved_at"]) <= approved <= now < expires
            <= min(_stamp(approval["expires_at"]), _stamp(source["permission_expires_at"]),
                   _stamp(scope["release_expires_at"]))):
        raise ValueError("Historical Data approval or provider permission expired or differs")


def _open_provider_source(roots, scope, *, purpose, source_reference_digest):
    """Private checked-store route; no installed lawful entitlement by default."""
    from .etf_real_forward_store import (
        ProviderStoreUnavailable,
        open_real_provider_store,
        require_real_provider_entitlement,
    )

    try:
        require_real_provider_entitlement(roots, scope, source_reference_digest)
    except ProviderStoreUnavailable as error:
        raise RealForwardSourceUnavailable(str(error)) from None

    @contextmanager
    def opened():
        try:
            with open_real_provider_store(roots, scope, purpose=purpose,
                                          source_reference_digest=source_reference_digest) as checked:
                yield checked
        except ProviderStoreUnavailable as error:
            raise RealForwardSourceUnavailable(str(error)) from None

    return opened()


def _inspect_provider_observations(roots, scope, source, day):
    """Only actual stored, verified observation metadata; no economic day."""
    rows = _inspect_provider_market_facts(roots, scope, source, (day,))
    return ({key.split("/", 1)[1]: {name: row[name] for name in (
        "source_version", "fact_digest", "receipt_digest", "query_digest", "effective_at",
        "received_at", "queryable_observed_by")} for key, row in rows.items()}, None)


def _inspect_provider_market_facts(roots, scope, source, days):
    """Exact independent day/tail records, no discovery or new acquisition."""
    return _read_store_facts(roots, scope, source, days, tuple(scope["fields"]))


def _inspect_provider_phase_facts(roots, scope, source, day, fields):
    """Trusted narrow provider read; never fall back to a full day payload."""
    return _read_store_facts(roots, scope, source, (day,), fields)


def _inspect_provider_committed_forward_facts(roots, scope, source, day, facts_digest):
    """Read immutable original evidence against the already committed digest."""
    rows = _inspect_provider_market_facts(roots, scope, source, (day,))
    if digest(rows) != facts_digest:
        raise ValueError("Committed forward archive differs from its pinned facts")
    return rows


def _read_store_facts(roots, scope, source, days, fields):
    from .etf_real_forward_store import ProviderStoreUnavailable, read_real_provider_facts

    try:
        return read_real_provider_facts(roots, scope, source, days, fields)
    except ProviderStoreUnavailable as error:
        raise RealForwardSourceUnavailable(str(error)) from None


@contextmanager
def open_verified_real_forward_source_lease(roots, identity, approval, *, purpose, source_reference_digest,
                                            finalize=None):
    """Bind a verified source under its own custody after A custody and before account locks.

    The provider adapter (not input callers) must establish lawful source,
    independent physical custody, actual permission/withdrawal and current
    immutable reference under its disjoint source locks (never re-enter the
    existing R/original Validation Data lease or account lock). It yields source and its
    authoritative checkpoint, and exits by cleanup only. A writer can register
    one finalizer; after A's final valid checkpoint it explicitly invokes
    checkpoint.finalize() while source, A and account are all still held.
    No post-commit source check or additional source admission is issued.
    """
    if purpose not in (_PURPOSE, _WARMUP_PURPOSE):
        raise ValueError("Expected distinct independent real Data purpose")
    sha256_text(source_reference_digest, "real source reference digest")
    if finalize is not None and not callable(finalize):
        raise ValueError("Expected actual account transaction finalizer")
    scope = real_forward_data_scope(roots, identity, approval, identity["release_id"], identity["candidate_digest"],
                                    identity["validation_receipt_id"], identity["account_id"])
    with _open_provider_source(roots, scope, purpose=purpose,
                               source_reference_digest=source_reference_digest) as (actual, provider_checkpoint):
        if not callable(provider_checkpoint):
            raise ValueError("Missing authoritative provider checkpoint")
        source = deepcopy(actual)
        owner_thread, active, attempted = get_ident(), True, False

        def checkpoint():
            if not active or get_ident() != owner_thread:
                raise ValueError("Real source lease is no longer active in this thread")
            if real_forward_data_scope(roots, identity, approval, identity["release_id"], identity["candidate_digest"],
                                       identity["validation_receipt_id"], identity["account_id"]) != scope:
                raise ValueError("Real source lease account scope changed")
            provider_checkpoint()
            _check_source(scope, actual, purpose, source_reference_digest)
            if actual != source:
                raise ValueError("Real source reference no longer matches its immutable snapshot")

        def commit():
            nonlocal attempted
            if finalize is None or attempted:
                raise ValueError("No unconsumed real Data transaction finalizer")
            checkpoint()
            attempted = True
            finalize()

        def day_observations(day):
            checkpoint()
            if purpose != _PURPOSE or day not in source["calendar"]:
                raise ValueError("Real forward day is outside the authorized observed calendar")
            result = _inspect_provider_observations(roots, scope, source, day)
            checkpoint()
            return result

        def market_facts(days):
            checkpoint()
            period = source["sessions"] if purpose == _WARMUP_PURPOSE else source["calendar"]
            if (not isinstance(days, tuple) or not days or tuple(sorted(set(days))) != days
                    or not set(days) <= set(period)
                    or purpose == _WARMUP_PURPOSE and days != tuple(period)
                    or purpose == _PURPOSE and len(days) != 1):
                raise ValueError("Market facts outside the exact authorized observation period")
            result = _inspect_provider_market_facts(roots, scope, source, days)
            checkpoint()
            return result

        def phase_facts(day, phase):
            from prajna_core.data.etf_forward_day_availability import phase_fields

            checkpoint()
            fields = phase_fields(phase)
            if (purpose != _PURPOSE or day not in source["calendar"]
                    or not set(fields) <= set(scope["fields"])):
                raise ValueError("Real forward phase outside the exact authorized scope")
            result = _inspect_provider_phase_facts(roots, scope, source, day, fields)
            checkpoint()
            return result

        def warmup_tail_facts(days):
            checkpoint()
            if (purpose != _WARMUP_PURPOSE or not isinstance(days, tuple) or not days
                    or days != tuple(source["sessions"][-len(days):])):
                raise ValueError("Historical warmup read must stay inside the original authorized tail")
            result = _inspect_provider_market_facts(roots, scope, source, days)
            checkpoint()
            return result

        def committed_forward_facts(day, facts_digest):
            checkpoint()
            if purpose != _PURPOSE or day not in source["calendar"]:
                raise ValueError("Committed forward archive outside original source scope")
            sha256_text(facts_digest, "immutable committed forward observation identity")
            result = _inspect_provider_committed_forward_facts(roots, scope, source, day, facts_digest)
            if digest(result) != facts_digest:
                raise ValueError("Committed forward archive differs from its pinned facts")
            checkpoint()
            return result

        checkpoint.finalize = commit
        checkpoint.day_observations = day_observations
        checkpoint.market_facts = market_facts
        checkpoint.phase_facts = phase_facts
        checkpoint.warmup_tail_facts = warmup_tail_facts
        checkpoint.committed_forward_facts = committed_forward_facts
        try:
            checkpoint()
            yield deepcopy(scope), deepcopy(source), checkpoint
        finally:
            active = False
