"""Synthetic operator-store contracts. No market payload, report or release is fabricated."""
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from test_v2_factor_fixed import record_workspace

from prajna_core.contracts.schema import digest
from prajna_core.governance.named_authority import (
    NamedValidationAuthority,
    begin_attempt,
    grant_named,
    record_failure,
    revoke_named,
)
from prajna_core.governance.observed_store import ObservedStore
from prajna_core.workspace import resolve_workspace
from prajna_core.workspace.setup import owner_workspace_reference


@pytest.fixture
def scenario(tmp_path):
    record_workspace(tmp_path)
    for name in ("PrajnaData", "PrajnaStrategies", "PrajnaTrade", ".venv"):
        (tmp_path / name).mkdir(mode=0o700, exist_ok=True)
    roots = resolve_workspace(tmp_path)
    owner = owner_workspace_reference(roots)
    dev = ["2025-01-02", "2025-01-03"]
    hold = ["2025-01-06", "2025-01-07"]
    candidate = {
        "data_snapshot": {"trading_calendar": dev + hold, "split_descriptor": {"trailing": {"start": hold[0]}}},
        "runtime_identity": {"engine": "prajna-named-etf-validation-v1", "data_kind": "synthetic",
                             "workspace_ref": owner, "cycle_id": "synthetic", "environment_lock": None},
        "strategy_code_identity": {}, "split_identity": "synthetic",
        "execution_rules": {"validation_mode": "ordinary", "warmup_sessions": 1}, "valuation_rules": {}, "cost_rules": {},
    }
    identity = digest(candidate)
    bundle = {"candidate": {**candidate, "identity": identity}, "strategy_id": "synthetic", "variant": "A",
              "research_run": "old", "comparison_digest": "synthetic", "parameters": {},
              "named_reference": {"owner": owner, "warmup": [dev[0]], "development": dev[1:], "validation": hold,
                                  "data_kind": "synthetic"}}
    store = ObservedStore(roots.data)
    store.freeze(bundle)
    authority = NamedValidationAuthority(identity, "fixture-use")
    return roots, store, authority, bundle


def grant(roots, store, authority, expiry=None):
    return grant_named(roots, store, authority.candidate_digest, authority.authorization_id,
                       approved_by="Synthetic fixture operator", expires_at=(expiry or datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                       confirm=True, acknowledge_unknown=True)


def staged(roots, store, authority, bundle, *, fail_at_end=False):
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        result = store.stage_reserve(db, bundle, authority.authorization_id,
                                     acknowledge_overlap=True, named_roots=roots)
        if fail_at_end:
            raise ValueError("Synthetic final checkpoint refusal")
        return result


def test_exact_reserve_and_final_rollback_and_retries(scenario):
    roots, store, authority, bundle = scenario
    assert grant(roots, store, authority)["status"] == "authorized"
    forged = deepcopy(bundle)
    forged["strategy_id"] = "different"
    with pytest.raises(ValueError, match="immutable frozen"):
        staged(roots, store, authority, forged)
    forged["candidate"]["runtime_identity"]["engine"] = "prajna-observed-validation-v1"
    with pytest.raises(ValueError, match="immutable frozen"):
        store.reserve(forged, authority.authorization_id, acknowledge_overlap=True)
    with pytest.raises(ValueError, match="immutable frozen"):
        staged(roots, store, authority, forged)
    assert store.history(authority.candidate_digest)["uses"] == []
    with pytest.raises(ValueError, match="final checkpoint"):
        staged(roots, store, authority, bundle, fail_at_end=True)
    assert store.history(authority.candidate_digest)["uses"] == []
    assert staged(roots, store, authority, bundle)[1]["use_number"] == 1
    first = begin_attempt(roots, store, authority, bundle)
    record_failure(store, authority, first)
    assert staged(roots, store, authority, bundle)[1]["use_number"] == 1
    assert begin_attempt(roots, store, authority, bundle) == 2
    assert begin_attempt(roots, store, authority, bundle) == 3
    result = store.history(authority.candidate_digest)
    assert result["use_count"] is None and len(result["uses"]) == 1
    assert [(x["attempt"], x["state"]) for x in result["uses"][0]["attempt_events"]] == [
        (1, "started"), (1, "failed"), (2, "started"), (2, "interrupted"), (3, "started")]
    revoke_named(store, authority.authorization_id)
    with pytest.raises(ValueError, match="revoked"):
        staged(roots, store, authority, bundle)
    result = store.history(authority.candidate_digest)
    assert result["uses"][0]["status"] == "revoked" and len(result["uses"]) == 1


def test_revoked_or_expired_grant_never_reserves(scenario):
    roots, store, authority, bundle = scenario
    with pytest.raises(ValueError, match="future"):
        grant(roots, store, authority, datetime.now(UTC) - timedelta(seconds=1))
    grant(roots, store, authority)
    revoke_named(store, authority.authorization_id)
    with pytest.raises(ValueError, match="revoked"):
        staged(roots, store, authority, bundle)
    assert store.history(authority.candidate_digest)["uses"] == []


def test_expiry_after_grant_before_transaction_never_records_use(scenario):
    from time import sleep

    roots, store, authority, bundle = scenario
    grant(roots, store, authority, datetime.now(UTC) + timedelta(seconds=1))
    sleep(1.1)
    with pytest.raises(ValueError, match="no longer covers"):
        staged(roots, store, authority, bundle)
    assert store.history(authority.candidate_digest)["uses"] == []


def test_frozen_facts_reuse_is_exact_scoped_and_never_reuses_a_grant(scenario, monkeypatch):
    import json
    import sqlite3

    from prajna_core.governance import observed_store_io as io
    from prajna_core.governance.named_authority_reader import reserved_named_binding

    roots, store, authority, bundle = scenario
    grant(roots, store, authority)
    staged(*scenario)
    checks = []

    def count(value):
        checks.append(True)
        return digest(value)

    monkeypatch.setattr(io, "digest", count)
    with io.frozen_read_scope():
        binding = reserved_named_binding(roots, authority)
        binding["reference"]["validation"].clear()
        assert reserved_named_binding(roots, authority)["reference"] == bundle["named_reference"]
        assert len(checks) == 2
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE frozen(candidate_digest, fingerprint, bundle)")
            db.execute("INSERT INTO frozen VALUES (?,?,?)",
                       (authority.candidate_digest, digest(bundle), json.dumps({**bundle, "variant": "wrong"})))
            with pytest.raises(ValueError, match="identity"):
                io.read_frozen_bundle(db, authority.candidate_digest)
        revoke_named(store, authority.authorization_id)
        with pytest.raises(ValueError, match="revoked"):
            reserved_named_binding(roots, authority)
    checks.clear()
    with pytest.raises(ValueError, match="revoked"):
        reserved_named_binding(roots, authority)
    assert len(checks) == 2
