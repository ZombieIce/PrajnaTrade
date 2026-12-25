"""Invented provider facade and actual CLI parsing; never contact a provider."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_delayed_raw_daily as raw
from prajna_core.data import etf_delayed_raw_provider as provider
from prajna_core.data.cli import main
from prajna_core.workspace.roots import resolve_workspace


def _roots(tmp_path):
    from test_v2_factor_fixed import record_workspace

    record_workspace(tmp_path)
    root = tmp_path / "PrajnaData"
    root.mkdir(mode=0o700)
    (root / "trusted_store").mkdir(mode=0o700)
    return resolve_workspace(tmp_path)


def test_real_raw_cli_preview_and_default_hold_without_body(tmp_path, isolated_market_roots, capsys, monkeypatch):
    roots = _roots(tmp_path)
    args = ["--workspace", str(roots.root), "--day", "2025-03-21", "--symbols", *provider.MEMBERS]

    def forbidden(*args, **kwargs):
        raise AssertionError("No provider call is authorized")

    monkeypatch.setattr(provider, "collect_sdk", forbidden)
    assert main(["etf-raw-daily", "preview", *args]) == 0
    import json

    preview = json.loads(capsys.readouterr().out)
    assert preview["estimate"]["queries"] == 25 and preview["estimate"]["attempt_limit"] == 1
    assert preview["data_kind"] == "real" and preview["permission_verified"] is preview["actual_forward"] is False
    expiry = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert main(["etf-raw-daily", "authorize", *args, "--authorization-id", "fixture-only", "--approved-by", "invented",
                 "--expires-at", expiry, "--confirm-plan-id", preview["plan_id"]]) == 3
    assert main(["etf-raw-daily", "execute", *args, "--authorization-id", "fixture-only"]) == 3
    assert main(["etf-raw-daily", "readback", *args, "--authorization-id", "fixture-only"]) == 3
    assert not (roots.data / "trusted_store" / "etf-delayed-raw-daily-v1").exists()
    assert not (roots.data / "trusted_store" / "etf-delayed-raw-provider-proofs-v1").exists()
    for forbidden_arg in ("--raw-file", "--clock", "--data-root", "--license-reference", "--synthetic-sdk"):
        with pytest.raises(SystemExit, match="2"):
            main(["etf-raw-daily", "preview", *args, forbidden_arg, "no"])
    with pytest.raises(SystemExit, match="2"):
        main(["etf-raw-daily", "preview", *args], discovery_only=True)


def test_only_live_independently_verified_one_transfer_can_generate_proof(tmp_path, isolated_market_roots, monkeypatch):
    roots = _roots(tmp_path)
    report = raw.preview_delayed_raw_daily(roots, day="2025-03-21", symbols=provider.MEMBERS)
    scope, plan = report["raw_scope"], report["plan"]
    with pytest.raises(provider.RealRawProviderUnavailable):
        with provider.open_real_raw_entitlement(roots, scope, plan):
            pytest.fail("No independent provider rights verifier installed")
    with pytest.raises(provider.RealRawProviderUnavailable):
        provider.collect_real_raw(roots, report)
    now = datetime.now(UTC)
    rights = {"scope": "reviewed_baostock_raw_provider_right_v1", "data_kind": "real", "raw_scope_digest": digest(scope),
              "owner": scope["owner"], "operator_uid": scope["operator_uid"], "provider": plan["source"],
              "adapter": plan["adapter"], "endpoint": plan["endpoint"], "plan_id": scope["plan_id"], "day": scope["session"],
              "symbols": list(provider.MEMBERS), "purpose": scope["purpose"],
              "rights": {"programmatic_daily": True, "private_original_retention": True, "private_normalized_reuse": True,
                         "no_redistribution": True, "personal_only": True},
              "authority_reference": "invented reviewer fixture only", "evidence_digest": digest("invented verified evidence"),
              "reviewed_by": "invented independent reviewer", "reviewed_at": (now - timedelta(seconds=1)).isoformat(),
              "expires_at": (now + timedelta(hours=1)).isoformat()}
    state = {"active": True, "calls": 0}

    def current():
        if not state["active"]:
            raise provider.RealRawProviderUnavailable("invented permission withdrawn")

    @contextmanager
    def reviewed(actual_roots, actual_scope, actual_plan):
        assert actual_roots is roots and actual_scope == scope and actual_plan == plan
        # Explicitly invented external verification boundary, not a usable right.
        yield rights, current

    monkeypatch.setattr(provider, "_open_independently_reviewed_right", reviewed)
    from test_etf_delayed_raw_daily import invented_capture

    invented = invented_capture()

    def transferred(actual_roots, actual_report):
        assert actual_roots is roots and actual_report["plan"] == plan
        state["calls"] += 1
        actual_report.update(attempts=1, requests=25, source_progress=[{"attempt": 1, "outcome": "transferred"}])
        return invented, 25, frozenset({12})

    monkeypatch.setattr(provider, "collect_sdk", transferred)
    # Even with an invented independently reviewed provider right, and both
    # live adapter contexts, no caller can skip the raw user grant/attempt.
    with provider.open_real_raw_entitlement(roots, scope, plan) as (permission, _):
        with provider.open_real_raw_provenance(roots, scope, plan, permission) as (verify, _, check):
            with pytest.raises(ValueError, match="attempt"):
                provider.collect_real_raw(roots, report)
            with pytest.raises(ValueError, match="sole original collector"):
                verify(plan, invented, 25, now.isoformat(), now.isoformat())
    with pytest.raises(provider.RealRawProviderUnavailable):
        check()
    assert state["calls"] == 0

    # Exercise the actual public raw owner against invented upstream only.
    # The independent raw grant and durable attempt are product records in
    # this disposable fixture workspace, not genuine provider permission.
    expiry = (now + timedelta(minutes=30)).isoformat()
    options = {"day": scope["session"], "symbols": list(provider.MEMBERS), "authorization_id": "invented-raw-once"}
    with pytest.raises(ValueError):
        raw.update_delayed_raw_daily(roots, **options)
    assert state["calls"] == 0
    grant = raw.authorize_delayed_raw_daily(roots, **options, approved_by="invented raw approver",
        expires_at=expiry, confirm_plan_id=scope["plan_id"])
    receipt = raw.update_delayed_raw_daily(roots, **options)
    assert receipt["raw_status"] == "raw_ready" and receipt["new_upstream_requests"] == 25
    assert receipt["grant_digest"] == digest(grant) and len(receipt["transfer_provenance_pin"]) == 8
    assert state["calls"] == 1
    repeat = raw.update_delayed_raw_daily(roots, **options, read_only=True)
    assert repeat["transfer_provenance_digest"] == receipt["transfer_provenance_digest"]
    assert repeat["transfer_provenance_pin"] == receipt["transfer_provenance_pin"]
    assert repeat["new_upstream_requests"] == 0 and repeat["receipt_digest"] == receipt["receipt_digest"]
    # Reentering provider contexts cannot produce a second transfer.
    with provider.open_real_raw_entitlement(roots, scope, plan) as (permission, _):
        with provider.open_real_raw_provenance(roots, scope, plan, permission):
            with pytest.raises(ValueError, match="attempt"):
                provider.collect_real_raw(roots, report)
    assert state["calls"] == 1

    # Missing durable consumed marker cannot borrow the valid original proof.
    marker = roots.data / "trusted_store" / raw._NAMESPACE / raw._name(scope, "attempt-consumed")
    backup = marker.with_name("invented-marker-backup")
    marker.rename(backup)
    with monkeypatch.context() as forbid:
        def body_forbidden(*args, **kwargs):
            pytest.fail("Missing attempt consumption marker must reject before provider proof and raw body")
        forbid.setattr(raw, "_read_bytes", body_forbidden)
        forbid.setattr(provider, "_verify_retained_proof", body_forbidden)
        with pytest.raises(ValueError, match="consumption marker missing"):
            raw.update_delayed_raw_daily(roots, **options, read_only=True)
    backup.rename(marker)
    assert state["calls"] == 1

    # A same-content proof replacement is stopped before original raw bytes.
    proof = roots.data / "trusted_store" / provider._PROOF_NAMESPACE / provider._proof_name(receipt["transfer_provenance_digest"])
    replacement = proof.with_name("invented-replacement")
    replacement.write_bytes(proof.read_bytes())
    replacement.chmod(0o600)
    replacement.replace(proof)

    def raw_body_forbidden(*args, **kwargs):
        raise AssertionError("No raw body may be opened after proof pin differs")

    monkeypatch.setattr(raw, "_read_bytes", raw_body_forbidden)
    with pytest.raises(ValueError, match="pin differs before body"):
        raw.update_delayed_raw_daily(roots, **options, read_only=True)
    state["active"] = False
    with pytest.raises(provider.RealRawProviderUnavailable, match="withdrawn"):
        raw.update_delayed_raw_daily(roots, **options, read_only=True)
    assert state["calls"] == 1
