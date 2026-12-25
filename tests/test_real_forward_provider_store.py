"""Invented real-label custody through actual local source records, never a real provider."""
from copy import deepcopy
from datetime import UTC, datetime
from threading import Thread

import pytest
import test_pending_real_forward_data_grants as grant_fixtures
from test_named_personal_tracking_admission import counts, fixture, tracking  # noqa: F401
from test_pending_real_forward_data_grants import admitted, pending_account  # noqa: F401

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data import etf_real_forward_source as leaf
from prajna_core.data import etf_real_forward_store as store
from prajna_core.data import etf_shadow_real_forward as reads
from prajna_core.data.etf_forward_day_availability import checked_facts, phase_fields
from prajna_core.shadow import pending_forward_account as account

_DEFAULT_ENTITLEMENT = store._check_lawful_provider_entitlement
_DAY = "2025-03-24"


def save(directory, prefix, body, key=None):
    path = directory / f"{prefix}-{key or digest(body)}.json"
    path.write_text(canonical_json(body), encoding="ascii")
    path.chmod(0o600)
    return path


@pytest.fixture
def actual_store(pending_account, monkeypatch):  # noqa: F811
    scenario, args, named, expiry = pending_account
    roots = args[0]
    identity, approval = account.verified_pending_forward_account(*args, **named)
    scope = leaf.real_forward_data_scope(roots, identity, approval, args[1], args[2], named["receipt_id"], named["account_id"])
    calendar = ["2025-03-20", "2025-03-21", _DAY, "2025-03-25"]
    source = {"scope": "named_real_forward_source_reference_v1", "purpose": leaf.REAL_FORWARD_DATA_PURPOSE,
              "data_kind": "real", "account_scope_digest": digest(scope), "source_version": "a" * 64,
              "provider_permission_digest": "b" * 64, "calendar": calendar, "calendar_digest": digest(calendar),
              "permission_expires_at": expiry}
    reference = digest(source)
    directory = roots.data / "trusted_store" / "etf-real-forward-observed"
    directory.parent.mkdir(mode=0o700, exist_ok=True)
    directory.mkdir(mode=0o700)
    save(directory, "source", source)
    state = {"allowed": True, "checks": 0, "fail": None, "packet_reads": [], "bad_quality": False}

    def entitlement(actual_roots, actual_scope, key, current=None):
        assert actual_roots == roots and actual_scope == scope and key == reference
        assert scenario[-1]["locked"]
        if current is not None:
            assert current == source
        state["checks"] += 1
        if not state["allowed"] or state["checks"] == state["fail"]:
            raise ValueError("Invented provider permission withdrawn")

    def quality(actual_roots, actual_scope, current, packet, receipt, query):
        assert actual_roots == roots and actual_scope == scope and current == source and scenario[-1]["locked"]
        raw = packet["provider_evidence"]
        assert raw == {"only_fixture": True, "value": packet["fact"]["value"]}
        state["packet_reads"].append(packet["fact"]["field"])
        if state["bad_quality"]:
            raise ValueError("Invented raw quality rejected")

    monkeypatch.setattr(store, "_check_lawful_provider_entitlement", entitlement)
    monkeypatch.setattr(store, "_check_lawful_provider_packet", quality)

    def field(symbol, field, *, received=None, query_at=None, mismatch=False):
        at = _DAY + ("T15:00:00+08:00" if field in ("etf_close", "closing_suspended") else "T09:30:00+08:00")
        price = field in ("etf_open", "etf_close", "previous_close")
        event = field == "share_event_coverage"
        value = "2" if price else [] if event else False
        fact = {"session": _DAY, "symbol": symbol, "field": field, "value": value, "source_version": source["source_version"],
                "unit": "CNY/unit" if price else "share_events" if event else "flag",
                "price_basis": "unadjusted" if price else None, "effective_at": at}
        packet = {"scope": "real_forward_provider_packet_v1", "source_reference_digest": reference,
                  "fact": fact, "source_at": at, "provider_evidence": {"only_fixture": True, "value": value}}
        receipt = {"scope": "real_forward_provider_receipt_v1", "packet_digest": digest(packet),
                   "fact_digest": digest(fact), "received_at": received or at}
        readback = deepcopy(fact)
        if mismatch:
            readback["value"] = "3"
        query = {"scope": "real_forward_provider_query_v1", "packet_digest": digest(packet), "fact_digest": digest(fact),
                 "receipt_digest": digest(receipt), "queryable_observed_by": query_at or received or at,
                 "readback_fact": readback}
        key = f"{_DAY}/{symbol}/{field}"
        index = {"scope": "real_forward_fact_index_v1", "source_reference_digest": reference, "field_key": key,
                 "packet_digest": digest(packet), "receipt_digest": digest(receipt), "query_digest": digest(query)}
        paths = [save(directory, prefix, obj) for prefix, obj in (("packet", packet), ("receipt", receipt), ("query", query))]
        paths.append(save(directory, "fact-index", index, digest([reference, key])))
        return paths

    return pending_account, scope, source, directory, state, field


def lease(case):
    pending, _, _, _, _, _ = case
    _, args, named, _ = pending
    return reads._verified_data_reference(*args, named["receipt_id"], named["account_id"], "forward", leaf.REAL_FORWARD_DATA_PURPOSE)


def test_default_no_entitlement_even_if_source_file_exists(actual_store, monkeypatch):
    pending, _, source, _, state, _ = actual_store
    monkeypatch.setattr(store, "_check_lawful_provider_entitlement", _DEFAULT_ENTITLEMENT)
    with pytest.raises(ValueError, match="lawful"):
        grant_fixtures._authorize(pending, source_digest=digest(source))
    assert grant_fixtures._counts(pending) == (1, 1, 0, 0, 0) and state["packet_reads"] == []


def test_actual_narrow_source_grant_and_immutable_readback(actual_store):
    pending, expected, source, _, state, field = actual_store
    for symbol in expected["symbols"]:
        for name in expected["fields"]:
            field(symbol, name)
    grant_fixtures._authorize(pending, source_digest=digest(source))
    assert state["packet_reads"] == []  # grant never reads market body
    with lease(actual_store) as (scope, actual, _, checkpoint):
        assert scope == expected and actual == source
        raw = checkpoint.phase_facts(_DAY, "opening")
        assert len(raw) == 2 * len(phase_fields("opening"))
        assert set(state["packet_reads"]) == set(phase_fields("opening"))
        facts, missing, late = checked_facts(scope, source, (_DAY,), raw, calendar=source["calendar"],
                                             checked_at=datetime.now(UTC), use_day=_DAY, phase="opening")
        assert len(facts) == 6 and not missing and not late
        assert checkpoint.market_facts((_DAY,)) == checkpoint.committed_forward_facts(
            _DAY, digest(checkpoint.market_facts((_DAY,))))
        with pytest.raises(ValueError, match="pinned facts"):
            checkpoint.committed_forward_facts(_DAY, "e" * 64)
        with pytest.raises(ValueError, match="authorized scope"):
            checkpoint.phase_facts("2025-03-31", "opening")
    with pytest.raises(ValueError, match="no longer active"):
        checkpoint.phase_facts(_DAY, "opening")
    assert grant_fixtures._counts(pending) == (1, 1, 1, 0, 0)


def test_late_readback_and_tampered_packet_fail_closed(actual_store):
    pending, scope, source, _, _, field = actual_store
    target = scope["symbols"][0]
    for symbol in scope["symbols"]:
        for name in phase_fields("opening"):
            field(symbol, name, query_at=_DAY + "T09:30:00.001+08:00" if (symbol, name) == (target, "etf_open") else None)
    grant_fixtures._authorize(pending, source_digest=digest(source))
    with lease(actual_store) as (_, _, _, checkpoint):
        raw = checkpoint.phase_facts(_DAY, "opening")
        _, _, late = checked_facts(scope, source, (_DAY,), raw, calendar=source["calendar"],
                                   checked_at=datetime.now(UTC), use_day=_DAY, phase="opening")
        assert late == {f"{_DAY}/{target}/etf_open"}
    field(target, "etf_open", mismatch=True)
    with pytest.raises(ValueError, match="same-value readback"):
        with lease(actual_store) as (_, _, _, checkpoint):
            checkpoint.phase_facts(_DAY, "opening")
    assert grant_fixtures._counts(pending) == (1, 1, 1, 0, 0)


def test_unauthoritative_missing_and_raw_quality_are_not_market_miss(actual_store):
    pending, scope, source, _, state, field = actual_store
    grant_fixtures._authorize(pending, source_digest=digest(source))
    with pytest.raises(leaf.RealForwardSourceUnavailable, match="index unavailable"):
        with lease(actual_store) as (_, _, _, checkpoint):
            checkpoint.phase_facts(_DAY, "opening")
    for symbol in scope["symbols"]:
        for name in phase_fields("opening"):
            field(symbol, name)
    state["bad_quality"] = True
    with pytest.raises(ValueError, match="raw quality"):
        with lease(actual_store) as (_, _, _, checkpoint):
            checkpoint.phase_facts(_DAY, "opening")
    assert grant_fixtures._counts(pending) == (1, 1, 1, 0, 0)


def test_final_checkpoint_rejects_replacement_and_thread(actual_store):
    pending, scope, source, _, _, field = actual_store
    paths = [path for symbol in scope["symbols"] for name in phase_fields("opening") for path in field(symbol, name)]
    grant_fixtures._authorize(pending, source_digest=digest(source))
    with pytest.raises(ValueError, match="identity changed|object changed"):
        with lease(actual_store) as (_, _, _, checkpoint):
            checkpoint.phase_facts(_DAY, "opening")
            errors = []
            def foreign():
                try:
                    checkpoint()
                except ValueError as error:
                    errors.append(str(error))
            thread = Thread(target=foreign)
            thread.start()
            thread.join(timeout=5)
            assert not thread.is_alive() and errors
            # Replace even identical canonical bytes after verified read.
            path = paths[0]
            copy = path.with_suffix(".replacement")
            copy.write_bytes(path.read_bytes())
            copy.chmod(0o600)
            copy.replace(path)
    assert grant_fixtures._counts(pending) == (1, 1, 1, 0, 0)


def test_source_finalizer_failure_does_not_publish_new_grant(actual_store):
    pending, _, source, _, state, _ = actual_store
    grant_fixtures._authorize(pending, source_digest=digest(source))
    successful_checks = state["checks"]
    state.update(checks=0, fail=successful_checks)
    with pytest.raises(ValueError, match="permission withdrawn"):
        grant_fixtures._authorize(pending, source_digest=digest(source), authorization_id="late-failure")
    assert grant_fixtures._counts(pending) == (1, 1, 1, 0, 0)


def test_verified_packet_quality_is_rechecked_at_last_source_check(actual_store):
    pending, scope, source, _, state, field = actual_store
    for symbol in scope["symbols"]:
        for name in phase_fields("opening"):
            field(symbol, name)
    grant_fixtures._authorize(pending, source_digest=digest(source))
    with pytest.raises(ValueError, match="raw quality"):
        with lease(actual_store) as (_, _, _, checkpoint):
            checkpoint.phase_facts(_DAY, "opening")
            state["bad_quality"] = True
    assert grant_fixtures._counts(pending) == (1, 1, 1, 0, 0)
