"""Independent invented forward Data, no authority issuance or real source."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from test_etf_personal_shadow import C, R, V

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_personal_shadow as data
from prajna_core.data.etf_shadow_fixture import fixture_metadata

TIMELY = "shadow-forward-drill-timely-v1"


@pytest.fixture
def roots(tmp_path, isolated_market_roots):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    data_root = tmp_path / "PrajnaData"
    data_root.mkdir(mode=0o700)
    (data_root / "trusted_store").mkdir(mode=0o700)
    return resolve_workspace(tmp_path)


@pytest.fixture
def authority(monkeypatch):
    meta = fixture_metadata("shadow-replay-timely-v1")
    identity = {"scope": "named_synthetic_forward_drill_account_v1", "data_kind": "synthetic",
                "mode": "forward_drill", "account_id": "account", "release_id": R, "candidate_digest": C,
                "validation_receipt_id": V, "clock": meta["clock"], "warmup_sessions": 6,
                "validation_mode": "personal_validation", "validation_scoring_sessions": ["2024-03-12", "2024-03-13"],
                "account_roles": {role: {"members": meta["symbols"]} for role in ("candidate", "benchmark", "buy_hold")}}
    current = {"identity": identity, "approval": {"id": "forward-account-approval", "purpose": "synthetic_forward_drill_account_only",
               "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
               "dates": (), "head": digest(identity), "grant": None, "revoked": False}

    def account(*args, **kwargs):
        if current["revoked"]:
            raise ValueError("Account authority revoked")
        return current["identity"], current["approval"], current["dates"], current["head"]

    def grant(*args, **kwargs):
        if current["revoked"] or current["grant"] is None:
            raise ValueError("No independent grant")
        return current["grant"]

    monkeypatch.setattr(data, "_forward_account_state", account)
    monkeypatch.setattr(data, "_forward_data_grant", grant)
    return current


def prepare(roots, authority, recipe=TIMELY, *, authorize=True):
    source = data.prepare_shadow_forward_drill_fixture(roots, R, C, account_id="account", recipe=recipe, confirm=True)
    assert data.inspect_shadow_forward_drill_source(roots, R, C, account_id="account",
                                                   source_digest=source["source_digest"]) == source
    if authorize:
        authority["grant"] = {k: v for k, v in source.items() if k not in ("scope", "symbols")}
        authority["grant"].update(scope="named_shadow_forward_drill_data_grant_v1", data_authorization_id="forward-grant",
                                  approved_by="fixture operator", approved_at=datetime.now(UTC).isoformat(),
                                  expires_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat())
    return source


def read(roots):
    return data.read_forward_drill_projection(roots, R, C, account_id="account", data_authorization_id="forward-grant")


def test_distinct_source_requires_independent_current_grant_before_any_packet(roots, authority, monkeypatch):
    source = prepare(roots, authority, authorize=False)
    assert source["mode"] == "forward_drill" and source["data_kind"] == "synthetic"
    assert not (roots.data / "trusted_store" / "etf-shadow-replay").exists()
    monkeypatch.setattr(data, "_read_day", lambda *_: pytest.fail("unauthorized packet open"))
    with pytest.raises(ValueError, match="No independent grant"):
        with read(roots):
            pass
    assert data.inspect_shadow_forward_drill_source(roots, R, C, account_id="account",
                                                   source_digest=source["source_digest"]) == source


def test_exact_authorized_next_prefix_invented_event_proofs_and_final_recheck(roots, authority, monkeypatch):
    source = prepare(roots, authority)
    opened = []
    original = data._read_day

    def track(fd, key):
        opened.append(key)
        return original(fd, key)

    monkeypatch.setattr(data, "_read_day", track)
    with read(roots) as (projection, checkpoint, descriptor):
        assert projection["scope"] == "native_etf_shadow_forward_drill_projection_v1"
        assert projection["purpose"] == "synthetic_forward_drill_economic_rehearsal"
        assert descriptor["status"] == "ready" and descriptor["sessions"] == ["2025-03-28"]
        assert descriptor["projection_digest"] == digest(projection) and descriptor["prior_head"] == authority["head"]
        assert descriptor["source_digest"] == source["source_digest"] and len(opened) == 7
        assert not descriptor["actual_forward"] and not projection["formal_validation_eligible"] and not projection["shadow_eligible"]
        timing = descriptor["timing"]["2025-03-28"]
        assert timing["opening_eligibility_verified"] is True and timing["data_mode"] == "synthetic_forward_drill"
        proof = next(iter(timing["classification"]["evidence_archive"].values()))
        assert proof["packet_digest"] == timing["receipt_digest"] and all(proof[k] for k in ("receipt_digest", "query_digest", "fact_digest"))
        assert "value" not in proof and timing["classification"]["actual_forward"] is False
        checkpoint.check_current()
        assert len(opened) == 7
        checkpoint()
        assert len(opened) == 14
    with pytest.raises(ValueError, match="closed"):
        checkpoint()


@pytest.mark.parametrize("change,value", [("mode", "replay"), ("data_kind", "real"), ("account_id", "other"),
                                           ("source_digest", "9" * 64), ("calendar", ["2025-03-28"]),
                                           ("owner_uid", -1), ("source_metadata_digest", "8" * 64)])
def test_wrong_grant_zero_day_opens(roots, authority, monkeypatch, change, value):
    prepare(roots, authority)
    authority["grant"][change] = value
    monkeypatch.setattr(data, "_read_day", lambda *_: pytest.fail("wrong grant opened day"))
    with pytest.raises(ValueError):
        with read(roots):
            pass


@pytest.mark.parametrize("recipe, reason", [("late-query", "queryability_not_proven_by_cutoff"),
                                             ("missing-query", "queryability_unproven"),
                                             ("late-receipt", "received_after_cutoff")])
def test_late_missing_held_with_metadata_not_economic_projection(roots, authority, recipe, reason):
    prepare(roots, authority, f"shadow-forward-drill-{recipe}-v1")
    authority["dates"] = ("2025-03-28", "2025-03-31", "2025-04-01")
    authority["head"] = "4" * 64
    with read(roots) as (projection, checkpoint, descriptor):
        assert projection is None and descriptor["projection_digest"] is None and descriptor["status"] == "missed"
        assert reason in descriptor["reasons"] and descriptor["sessions"][-1] == "2025-04-02"
        assert descriptor["timing"]["2025-04-02"]["classification"]["decision_status"] == "missed"
        checkpoint()


def test_halt_verified_not_fabricated_open_or_close(roots, authority):
    source = prepare(roots, authority, "shadow-forward-drill-halt-v1")
    authority["dates"] = ("2025-03-28", "2025-03-31", "2025-04-01")
    authority["head"] = "4" * 64
    with read(roots) as (projection, _, desc):
        bad = source["symbols"][0]
        assert desc["status"] == "ready"
        assert {r["field"] for r in projection["observations"] if (r["session"], r["symbol"]) == ("2025-04-02", bad)} == {"suspended"}
        assert {"session": "2025-04-02", "symbol": bad, "reason": "confirmed_halt"} in projection["gaps"]


def test_withdrawal_tampering_and_current_revocation_refuse(roots, authority, monkeypatch):
    source = prepare(roots, authority)
    with read(roots) as (_, checkpoint, descriptor):
        path, = roots.data.rglob(f"day-{descriptor['session_refs']['2025-03-28']}.json")
        original = path.read_bytes()
        path.write_bytes(b"{}")
        with pytest.raises(ValueError, match="digest"):
            checkpoint()
        path.write_bytes(original)
        authority["revoked"] = True
        with pytest.raises(ValueError, match="revoked"):
            checkpoint.check_current()
        authority["revoked"] = False
    data.withdraw_shadow_forward_drill_source(roots, source["source_digest"], confirm=True)
    monkeypatch.setattr(data, "_read_day", lambda *_: pytest.fail("withdrawn packet open"))
    with pytest.raises(ValueError, match="withdrawn"):
        with read(roots):
            pass


def test_real_and_old_replay_account_and_wrong_v_window_cannot_prepare(roots, authority):
    original = deepcopy(authority["identity"])
    for key, value in (("mode", "replay"), ("data_kind", "real"), ("validation_scoring_sessions", ["2025-03-20"])):
        authority["identity"] = {**original, key: value}
        with pytest.raises(ValueError):
            prepare(roots, authority)
    assert not (roots.data / "trusted_store" / "etf-shadow-forward-drill").exists()


def test_account_and_data_expiry_rechecked_at_live_checkpoint(roots, authority):
    prepare(roots, authority)
    with read(roots) as (_, checkpoint, _):
        authority["approval"]["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        with pytest.raises(ValueError, match="expired"):
            checkpoint()
    with pytest.raises(ValueError, match="expired"):
        with read(roots):
            pass


def test_wrong_original_prefix_and_old_recipe_zero_new_packets(roots, authority, monkeypatch):
    with pytest.raises(ValueError, match="recipe"):
        prepare(roots, authority, "shadow-replay-timely-v1")
    assert not (roots.data / "trusted_store" / "etf-shadow-forward-drill").exists()
    prepare(roots, authority)
    authority["dates"] = ("2025-03-31",)
    monkeypatch.setattr(data, "_read_day", lambda *_: pytest.fail("wrong account prefix opened day"))
    with pytest.raises(ValueError, match="exact next"):
        with read(roots):
            pass


def test_future_packet_is_not_opened_and_next_prefix_reuses_exact_prior_evidence(roots, authority):
    source = prepare(roots, authority)
    with read(roots) as (first, _, desc):
        first_timing = desc["timing"]
        assert len(first_timing) == 7
    source_path, = roots.data.rglob(f"source-{source['source_digest']}.json")
    import json

    refs = json.loads(source_path.read_bytes())["day_refs"]
    future_ref = refs["2025-04-02"]
    future_path, = roots.data.rglob(f"day-{future_ref}.json")
    future_path.write_bytes(b"{}")
    authority["dates"] = tuple(first["dev_calendar"])
    authority["head"] = "4" * 64
    with read(roots) as (second, checkpoint, desc):
        assert second["dev_calendar"] == ["2025-03-28", "2025-03-31"]
        assert second["observations"][:len(first["observations"])] == first["observations"]
        assert all(desc["timing"][day] == proof for day, proof in first_timing.items())
        checkpoint()
    assert future_path.read_bytes() == b"{}"


@pytest.mark.parametrize("expiry", ["expired", "outlives-account"])
def test_data_expiry_and_account_scope_rejected_before_packet(roots, authority, monkeypatch, expiry):
    prepare(roots, authority)
    authority["grant"]["expires_at"] = (datetime.now(UTC) + (timedelta(days=2) if expiry == "outlives-account"
                                                          else -timedelta(seconds=1))).isoformat()
    monkeypatch.setattr(data, "_read_day", lambda *_: pytest.fail("expired Data grant opened packet"))
    with pytest.raises(ValueError, match="expired or invalid"):
        with read(roots):
            pass


def test_cash_is_control_only_and_exact_order_required(roots, authority):
    roles = authority["identity"]["account_roles"]
    members = roles["candidate"]["members"]
    roles["benchmark"]["members"] = [*members, "CASH"]
    roles["buy_hold"]["members"] = [*members, "CASH"]
    roles["candidate"]["members"] = list(reversed(members))
    with pytest.raises(ValueError, match="admitted basket"):
        prepare(roots, authority)
    assert not (roots.data / "trusted_store" / "etf-shadow-forward-drill").exists()
    roles["candidate"]["members"] = members
    ref = prepare(roots, authority)
    assert ref["symbols"] == members
