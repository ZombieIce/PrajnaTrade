"""Personal-mode unit gates; invented receipt/store only, no actual market or worker run."""
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_v2_factor_fixed import record_workspace

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_personal_dataset
from prajna_core.governance import named_etf, named_validation
from prajna_core.governance.named_authority import (
    NamedValidationAuthority,
    grant_named,
    revoke_named,
)
from prajna_core.governance.named_grant_check import named_validation_profile
from prajna_core.governance.observed_freeze import frozen_summary
from prajna_core.governance.observed_store import ObservedStore
from prajna_core.market.pit import observed_signal_clock
from prajna_core.registry.portfolio import PORTFOLIO_DEFAULTS, create_portfolio_package
from prajna_core.workspace import resolve_workspace
from prajna_core.workspace.roots import read_workspace_state
from prajna_core.workspace.setup import owner_workspace_reference


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    record_workspace(tmp_path)
    for name in ("PrajnaData", "PrajnaStrategies", "PrajnaTrade", ".venv"):
        (tmp_path / name).mkdir(mode=0o700, exist_ok=True)
    roots = resolve_workspace(tmp_path)
    owner = owner_workspace_reference(roots)
    package = create_portfolio_package(roots.strategies, "allocation", ["511260", "518880"], template="fixed")
    params = package.normalized_parameters()
    warmup, days, reserved = ["2024-01-01"], ["2024-01-02", "2024-01-03"], ["2024-01-04", "2024-01-05"]
    runtime = {"revision": read_workspace_state(roots.root)["revision"], "workspace_ref": owner, "managed_dependency_lock": "a" * 64,
               "managed_project": "b" * 64, "managed_package_versions": "c" * 64,
               "execution_provenance": "current_managed_installation_only", "historical_runtime_status": "unknown"}
    # Unit fixture substitutes only the current normal installation check;
    # an actual installed and independently audited short test is separate.
    monkeypatch.setattr(named_etf, "personal_validation_runtime", lambda roots: runtime)
    monkeypatch.setattr(named_validation, "personal_validation_runtime", lambda roots: runtime)
    trial = {"status": "completed", "data_kind": "synthetic", "strategy_id": "allocation", "label": "allocation",
             "run_name": "original", "research_identity": "d" * 64, "package": package.identity(params).to_json(),
             "parameters": params, "symbols": ["511260", "518880"], "warmup": warmup, "development": days,
             "score_start": days[0], "options": PORTFOLIO_DEFAULTS, "benchmark_name": "monthly_equal_weight",
             "benchmark_includes_cash": False, "benchmark_members": ["511260", "518880"], "share_events": [],
             "execution_basis": "observed_open_proxy", "decision": "Asia/Shanghai 15:31", "execution": "next_unadjusted_open_proxy",
             "execution_policy": {"clock": observed_signal_clock(), "fill": "next_session_raw_open_proxy", "lot_size": 100,
                                  "minimum_commission": 0, "stamp_duty_bps": 0, "cash_interest_rate": 0,
                                  "volatility_sessions_per_year": 252, "return_basis": "unadjusted_price_only", "retry_limit": 3,
                                  "share_conversion": "announced_terms_on_registered_units", "cash_dividends": "excluded"},
             "valuation_policy": {"confirmed_halt": "reference_only_no_fill", "missing_open": "no_fill", "missing_quote": "no_mark",
                                  "missing_previous_close": "no_mark", "missing_event_evidence": "unresolved_conversion",
                                  "anomalous_price_jump": "checked_at_run"}}
    for account, variant in (("candidate", "allocation"), ("benchmark", "monthly_equal_weight"), ("buy_hold", "buy_and_hold")):
        trial[account] = {"settled": True, "variant": variant, "equity_curve": [{"date": day, "nav": 1000.0} for day in days], "metrics": {}}
    reference = {"owner": owner, "data_kind": "synthetic", "symbols": trial["symbols"], "warmup": warmup,
                 "development": days, "validation": reserved, "cycle_id": "e" * 64, "build_id": "f" * 64,
                 "frozen_id": "1" * 64, "dev_snapshot_id": "2" * 64,
                 "scope": "personal_etf_validation_reference_v1", "dataset_name": "invented",
                 "dataset_id": "2" * 64, "origin_cycle_id": "e" * 64}
    # Substitute only the lower inventor source view. Keep the actual Data
    # opener, exact reference verification, active scope and checkpoints real.
    install_invented_reference(monkeypatch, roots, reference)
    proof = {"strategy_identity": trial["package"], "environment_lock": None, "runtime": runtime}
    bundle = named_etf._frozen_bundle(trial, package, reference, proof, personal_validation=True)
    return roots, package, trial, bundle


def install_invented_reference(monkeypatch, roots, reference):
    @contextmanager
    def checked_views(actual_roots, versions):
        assert actual_roots == roots and versions == {reference["dataset_name"]: reference["dataset_id"]}
        yield {reference["dataset_name"]: SimpleNamespace(checkpoint=lambda: None)}

    monkeypatch.setattr(etf_personal_dataset, "_personal_views", checked_views)
    monkeypatch.setattr(etf_personal_dataset, "_validation_reference", lambda view: deepcopy(reference))


def data_scope(roots, bundle):
    return etf_personal_dataset.checked_personal_validation_reference(roots, bundle["named_reference"])


def test_old_receipt_eligible_personally_never_back_signed(fixture):
    roots, package, trial, bundle = fixture
    assert named_etf._disposition(roots, trial) == ("requires_discovery_rerun", "missing_contemporaneous_execution_proof")
    assert named_etf._disposition(roots, trial, personal_validation=True)[0] == "requires_boundary_verification"
    assert "validation_execution_proof" not in trial
    assert "runtime_sha256" not in bundle["candidate"]["runtime_identity"]
    assert bundle["candidate"]["runtime_identity"]["historical_runtime_status"] == "unknown"
    assert bundle["candidate"]["execution_rules"]["discovery_account_digests"] == {key: digest(trial[key]) for key in ("candidate", "benchmark", "buy_hold")}
    assert named_validation._package(roots, bundle).identity(trial["parameters"]) == package.identity(trial["parameters"])
    for damaged in ("cost", "policy", "benchmark", "account", "package", "valuation"):
        changed = deepcopy(trial)
        if damaged == "cost":
            changed["options"]["initial_cash"] = -1
        elif damaged == "policy":
            changed["execution_policy"]["fill"] = "other"
        elif damaged == "benchmark":
            changed["benchmark_members"] = ["511260"]
        elif damaged == "account":
            changed["buy_hold"]["equity_curve"].pop()
        elif damaged == "package":
            changed["package"]["dependencies_hash"] = "0" * 64
        else:
            changed["valuation_policy"]["confirmed_halt"] = "invent"
        assert named_etf._disposition(roots, changed, personal_validation=True)[0] == "unavailable"


def test_personal_grant_and_use_cannot_be_strict_or_counted_twice(fixture):
    roots, _, trial, bundle = fixture
    store = ObservedStore(roots.data)
    identity = bundle["candidate"]["identity"]
    store.freeze(bundle)
    options = {"approved_by": "Invented synthetic operator", "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
               "confirm": True, "acknowledge_unknown": True}
    with pytest.raises(ValueError, match="mode"):
        grant_named(roots, store, identity, "personal-use", **options)
    with pytest.raises(ValueError, match="acknowledgement"):
        grant_named(roots, store, identity, "personal-use", **{**options, "acknowledge_unknown": False}, personal_validation=True)
    grant = grant_named(roots, store, identity, "personal-use", **options, personal_validation=True)
    assert grant["purpose"] == "personal_historical_validation" and grant["validation_mode"] == "personal_validation"
    assert store.history(identity)["use_count"] is None and store.history(identity)["uses"] == []
    for _ in range(2):
        with data_scope(roots, bundle), closing(store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            _, usage = store.stage_reserve(db, bundle, "personal-use", acknowledge_overlap=True, named_roots=roots)
            assert usage["use_number"] == 1
    assert store.history(identity)["use_history"] == {"status": "unknown", "known_record_count": 1}
    assert store.history(identity)["independence_verified"] is False
    # Invented accounting output validates report policy/immutability only.
    replay = deepcopy(trial)
    for account in ("candidate", "benchmark", "buy_hold"):
        replay[account]["equity_curve"] = [{"date": day, "nav": 1000.0} for day in bundle["named_reference"]["validation"]]
    replay["limits"] = []
    projection = {"warmup": [trial["development"][-1]], "gaps": []}
    report = named_validation._report(frozen_summary(bundle), projection, replay, "personal-use", {"use_number": 1, "warnings": []})
    assert report["assessment_kind"] == "personal_historical_validation" and report["use_count"] is None
    assert report["formal_validation_eligible"] is report["shadow_eligible"] is report["independence_verified"] is False
    with pytest.raises(ValueError, match="dedicated reserved"):
        store.publish(report)
    with data_scope(roots, bundle), closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="explicit limitations"):
            store.stage_publish(db, {**report, "formal_validation_eligible": True}, named_roots=roots)
        published = store.stage_publish(db, report, named_roots=roots)
    with closing(store.connect()) as db, db:
        with pytest.raises(ValueError, match="explicit synthetic"):
            store.stage_admit(db, identity, published["validation_receipt_id"], admission_id="invented", approved_by="Fixture", confirm=True)
    revoke_named(store, "personal-use")
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="revoked"):
            store.stage_reserve(db, bundle, "personal-use", acknowledge_overlap=True, named_roots=roots)
    assert len(store.history(identity)["uses"]) == 1
    assert NamedValidationAuthority(identity, "personal-use").candidate_digest == identity


def test_invented_real_mode_never_enters_strict_release(fixture):
    _, _, _, bundle = fixture
    candidate = bundle["candidate"]
    candidate["runtime_identity"]["data_kind"] = "real"  # invented metadata; no real source is used
    assert named_validation_profile(bundle) == ("personal_validation", "real", "personal_historical_validation")
    candidate["execution_rules"]["validation_mode"] = "ordinary"
    with pytest.raises(ValueError, match="real strict"):
        named_validation_profile(bundle)


def test_personal_receipt_classification_uses_stored_reservation_not_caller(fixture):
    roots, _, trial, bundle = fixture
    store = ObservedStore(roots.data)
    identity = bundle["candidate"]["identity"]
    store.freeze(bundle)
    strict = deepcopy(bundle)
    strict_content = strict["candidate"]
    strict_content.pop("identity")
    strict_content["execution_rules"]["validation_mode"] = "ordinary"
    strict_content["identity"] = digest(strict_content)
    store.freeze(strict)
    authorization = "personal-reserved"
    grant_named(roots, store, identity, authorization, approved_by="Invented operator", confirm=True,
                acknowledge_unknown=True, expires_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                personal_validation=True)
    with data_scope(roots, bundle), closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        store.stage_reserve(db, bundle, authorization, acknowledge_overlap=True, named_roots=roots)
    replay = deepcopy(trial)
    for account in ("candidate", "benchmark", "buy_hold"):
        replay[account]["equity_curve"] = [{"date": day, "nav": 1000.0} for day in bundle["named_reference"]["validation"]]
    replay["limits"] = []
    report = named_validation._report(frozen_summary(bundle), {"warmup": [trial["development"][-1]], "gaps": []}, replay,
                                      authorization, {"use_number": 1, "warnings": []})
    omitted = {key: value for key, value in report.items() if key != "candidate_digest"}
    replaced = {**report, "candidate_digest": strict_content["identity"]}
    for invalid in (omitted, replaced):
        with pytest.raises(ValueError, match="actual reserved candidate"):
            store.publish(invalid)
        with closing(store.connect()) as db, db, pytest.raises(ValueError, match="actual reserved candidate"):
            store.stage_publish(db, invalid, named_roots=roots)
    with pytest.raises(ValueError, match="dedicated reserved"):
        store.publish(report)
    revoke_named(store, authorization)
    with closing(store.connect()) as db, db, pytest.raises(ValueError, match="revoked"):
        store.stage_publish(db, report, named_roots=roots)
    with closing(store.connect()) as db:
        assert db.execute("SELECT count(*) FROM reports").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM uses").fetchone() == (1,)
