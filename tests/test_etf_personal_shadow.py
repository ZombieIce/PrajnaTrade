"""Private independent Data source and prefix reader contract (synthetic only).

Authority ports are substituted solely for unit-level boundary fault injection.
The installed end-to-end account test must use the actual governance authority.
"""

import os
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_personal_shadow as replay
from prajna_core.data import etf_shadow_observation_store
from prajna_core.data.etf_shadow_fixture import FIXTURE_RECIPES, fixture_metadata

R, C, V = "1" * 64, "2" * 64, "3" * 64


@pytest.fixture
def roots(tmp_path, isolated_market_roots):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    data = tmp_path / "PrajnaData"
    data.mkdir(mode=0o700)
    (data / "trusted_store").mkdir(mode=0o700)
    return resolve_workspace(tmp_path)


@pytest.fixture
def authority(roots, monkeypatch):
    meta = fixture_metadata(FIXTURE_RECIPES[0])
    identity = {
        "scope": "named_synthetic_shadow_account_v1", "data_kind": "synthetic", "mode": "replay",
        "account_id": "account", "release_id": R, "candidate_digest": C, "validation_receipt_id": V,
        "clock": meta["clock"], "warmup_sessions": 6, "validation_scoring_sessions": ["2024-03-12", "2024-03-13"],
        "account_roles": {role: {"members": meta["symbols"]} for role in ("candidate", "benchmark", "buy_hold")},
    }
    current = {"identity": identity, "approval": {"id": "approval", "purpose": "synthetic_cash_account_replay_only",
               "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
               "dates": (), "head": digest(identity), "revoked": False, "grant": None}

    def account(*args, **kwargs):
        if current["revoked"]:
            raise ValueError("Account approval revoked")
        return current["identity"], current["approval"], current["dates"], current["head"]

    def grant(*args, **kwargs):
        if current["revoked"] or current["grant"] is None:
            raise ValueError("No independent grant")
        return current["grant"]

    monkeypatch.setattr(replay, "_account_state", account)
    monkeypatch.setattr(replay, "_data_grant", grant)
    return current


def prepare(roots, authority, recipe=FIXTURE_RECIPES[0]):
    result = replay.prepare_shadow_replay_fixture(roots, R, C, account_id="account", recipe=recipe, confirm=True)
    reference = replay.inspect_shadow_replay_source(roots, R, C, account_id="account", source_digest=result["source_digest"])
    assert reference == result
    authority["grant"] = {k: value for k, value in reference.items() if k not in ("scope", "symbols")}
    authority["grant"].update(scope="named_shadow_replay_data_grant_v1", data_authorization_id="data-approval",
                              approved_by="fixture operator", approved_at=datetime.now(UTC).isoformat(),
                              expires_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat())
    return result


@contextmanager
def read(roots):
    with replay.read_personal_shadow_projection(roots, R, C, account_id="account",
                                                data_authorization_id="data-approval") as result:
        yield result


def test_prepared_source_is_not_a_grant_or_a_market_read(roots, authority, monkeypatch):
    def forbid_payload(*args):
        pytest.fail("No observed day object may open without an independent grant")

    before = set(roots.data.rglob("*"))
    with pytest.raises(ValueError, match="confirm"):
        replay.prepare_shadow_replay_fixture(roots, R, C, account_id="account", recipe=FIXTURE_RECIPES[0], confirm=False)
    assert set(roots.data.rglob("*")) == before
    source = replay.prepare_shadow_replay_fixture(roots, R, C, account_id="account", recipe=FIXTURE_RECIPES[0], confirm=True)
    monkeypatch.setattr(replay, "_read_day", forbid_payload)
    with pytest.raises(ValueError, match="No independent grant"):
        with read(roots):
            pass
    assert replay.inspect_shadow_replay_source(roots, R, C, account_id="account", source_digest=source["source_digest"]) == source
    assert not (roots.data / "market_data").exists()


def test_authorized_reader_prefix_and_lease_expiry_no_paths_or_future(roots, authority, monkeypatch):
    source = prepare(roots, authority)
    seen = []
    original = replay._read_day

    def track(fd, key):
        seen.append(key)
        return original(fd, key)

    monkeypatch.setattr(replay, "_read_day", track)
    with read(roots) as (projection, checkpoint, descriptor):
        assert projection["scope"] == "native_etf_shadow_replay_projection_v1"
        assert projection["purpose"] == "historical_shadow_replay"
        assert descriptor["projection_digest"] == digest(projection)
        assert descriptor["source_digest"] == source["source_digest"]
        assert descriptor["sessions"] == ["2025-03-28"] and len(seen) == 7
        assert set(descriptor["session_refs"]) == set(projection["warmup"] + projection["dev_calendar"])
        assert all(not t["actual_forward"] for t in descriptor["timing"].values())
        assert projection["shadow_eligible"] is False and projection["formal_validation_eligible"] is False
        checkpoint()
    with pytest.raises(ValueError, match="closed"):
        checkpoint()
    authority["dates"] = ("2025-03-28",)
    authority["head"] = "4" * 64
    seen.clear()
    with read(roots) as (second, _, desc):
        assert desc["sessions"] == ["2025-03-28", "2025-03-31"] and len(seen) == 8
        assert second["observations"][:len(projection["observations"])] == projection["observations"]


@pytest.mark.parametrize("change", ["account_id", "source_digest", "calendar", "workspace_ref", "owner_uid", "expires_at"])
def test_mismatched_data_grant_cannot_open_even_one_day(roots, authority, monkeypatch, change):
    prepare(roots, authority)
    authority["grant"][change] = {
        "account_id": "other", "source_digest": "9" * 64, "calendar": ["2025-03-28"],
        "workspace_ref": "0" * 64, "owner_uid": os.geteuid() + 1,
        "expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
    }[change]
    monkeypatch.setattr(replay, "_read_day", lambda *args: pytest.fail("unauthorized payload open"))
    with pytest.raises(ValueError):
        with read(roots):
            pass


def test_withdrawn_source_and_source_damage_refused(roots, authority):
    source = prepare(roots, authority)
    with read(roots) as (_, checkpoint, descriptor):
        key = descriptor["session_refs"][descriptor["sessions"][-1]]
        path, = roots.data.rglob(f"day-{key}.json")
        path.write_bytes(b"{}")
        with pytest.raises(ValueError, match="digest"):
            checkpoint()
    with pytest.raises(ValueError):
        with read(roots):
            pass
    replay.withdraw_shadow_replay_source(roots, source["source_digest"], confirm=True)
    with pytest.raises(ValueError, match="withdrawn"):
        with read(roots):
            pass


@pytest.mark.parametrize("recipe", ["shadow-replay-late-query-v1", "shadow-replay-missing-query-v1"])
def test_late_or_missing_next_day_refuses_new_economic_projection(roots, authority, recipe):
    prepare(roots, authority, recipe)
    authority["dates"] = ("2025-03-28", "2025-03-31", "2025-04-01")
    authority["head"] = "4" * 64
    with pytest.raises(ValueError, match="not ready"):
        with read(roots):
            pytest.fail("late or missing observations must not yield any economic projection")


def test_mid_read_revocation_checks_after_payload_and_never_opens_next_day(roots, authority, monkeypatch):
    prepare(roots, authority)
    original = replay._read_day
    opened = []

    def revoke_after_read(fd, key):
        opened.append(key)
        packet = original(fd, key)
        authority["revoked"] = True
        return packet

    monkeypatch.setattr(replay, "_read_day", revoke_after_read)
    with pytest.raises(ValueError, match="revoked"):
        with read(roots):
            pytest.fail("revoked account must not receive a projection")
    assert len(opened) == 1


def test_active_source_path_replacement_invalidates_checkpoint(roots, authority):
    prepare(roots, authority)
    with read(roots) as (_, checkpoint, _):
        path = roots.data / "trusted_store" / "etf-shadow-replay"
        path.rename(path.with_name("detached"))
        path.mkdir(mode=0o700)
        with pytest.raises(ValueError, match="workspace changed"):
            checkpoint()


def test_manual_new_manifest_digest_cannot_impersonate_fixed_fixture_source(roots, authority, monkeypatch):
    import json

    from prajna_core.contracts.schema import canonical_json

    source = prepare(roots, authority)
    original, = roots.data.rglob(f"source-{source['source_digest']}.json")
    body = json.loads(original.read_bytes())
    day = body["metadata"]["calendar"][0]
    body["day_refs"][day] = digest({"invented_by_caller": True})
    wrong_id = digest(body)
    fake = original.with_name(f"source-{wrong_id}.json")
    fake.write_text(canonical_json(body), encoding="ascii")
    fake.chmod(0o600)
    monkeypatch.setattr(replay, "_read_day", lambda *args: pytest.fail("fake fixture must not reach a day payload"))
    with pytest.raises(ValueError, match="fixed.*fixture"):
        replay.inspect_shadow_replay_source(roots, R, C, account_id="account", source_digest=wrong_id)


def test_compute_checkpoint_opens_no_day_bodies_but_publication_still_rehashes(roots, authority, monkeypatch):
    prepare(roots, authority)
    real_read = etf_shadow_observation_store.read_local_packet_at
    body_opens = []

    def probe(fd, name, label, **kwargs):
        if name.startswith("day-"):
            body_opens.append(name)
        return real_read(fd, name, label, **kwargs)

    monkeypatch.setattr(etf_shadow_observation_store, "read_local_packet_at", probe)
    with read(roots) as (_, checkpoint, descriptor):
        assert len(body_opens) == 7
        body_opens.clear()
        for _ in range(3):
            checkpoint.check_current()
        assert not body_opens
        key = descriptor["session_refs"][descriptor["sessions"][-1]]
        path, = roots.data.rglob(f"day-{key}.json")
        path.write_bytes(b"{}")
        # Calculation only needs current rights and retained object presence;
        # the mandatory final check must catch changed observation contents.
        checkpoint.check_current()
        assert not body_opens
        with pytest.raises(ValueError, match="digest"):
            checkpoint()
        assert body_opens
    with pytest.raises(ValueError, match="closed"):
        checkpoint.check_current()


def test_compute_checkpoint_rejects_missing_day_and_mid_compute_revocation(roots, authority):
    prepare(roots, authority)
    with read(roots) as (_, checkpoint, descriptor):
        key = descriptor["session_refs"][descriptor["sessions"][-1]]
        path, = roots.data.rglob(f"day-{key}.json")
        raw = path.read_bytes()
        path.unlink()
        with pytest.raises(ValueError, match="day object"):
            checkpoint.check_current()
        path.write_bytes(raw)
        path.chmod(0o600)
        authority["revoked"] = True
        with pytest.raises(ValueError, match="revoked"):
            checkpoint.check_current()


def test_compute_checkpoint_checks_current_expiry_without_changed_grant(roots, authority, monkeypatch):
    prepare(roots, authority)
    with read(roots) as (_, checkpoint, _):
        expires = datetime.fromisoformat(authority["grant"]["expires_at"])

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return expires + timedelta(seconds=1)

        monkeypatch.setattr(replay, "datetime", Later)
        with pytest.raises(ValueError, match="expired"):
            checkpoint.check_current()
