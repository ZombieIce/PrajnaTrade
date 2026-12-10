import json
from dataclasses import FrozenInstanceError, replace

import pytest

from prajna_core.contracts.data import DataRequirement, DataSnapshot, DateRange, SplitDescriptor
from prajna_core.contracts.release import ReleaseLifecycleEvent, StrategyRelease
from prajna_core.contracts.strategy import CandidateDigest, StrategyCodeIdentity, StrategyManifest


def manifest(market):
    return StrategyManifest(
        strategy_id="sample", market=market,
        data_requirements=[DataRequirement(
            universe=["ASSET"], market=market, data_kinds=["bars"], frequency="1d",
            price_basis="unadjusted", history_range=DateRange("2026-01-05", "2026-01-06"),
        )],
        warmup_sessions=10, history_requirements={"daily": 20}, benchmark="ASSET",
        plugin_entrypoint="strategy.main:decide", parameter_schema={"type": "object"},
        execution_policy="actual-open-v1", schedule_policy={"monthly_decision_session": 1},
    )


@pytest.mark.parametrize("market", ["cn_etf", "cn_a_share_main_board"])
def test_manifest_accepts_whole_lots_for_cn_markets(market):
    assert replace(manifest(market), execution_policy="actual-open-lot-v1").to_json()[
        "execution_policy"
    ] == "actual-open-lot-v1"


def test_manifest_rejects_whole_lots_for_crypto_and_invalid_warmup():
    crypto = manifest("crypto_spot")
    with pytest.raises(ValueError, match="Whole-lot"):
        replace(crypto, execution_policy="actual-open-lot-v1")
    with pytest.raises(ValueError, match="warmup_sessions"):
        replace(crypto, warmup_sessions=True)
    with pytest.raises(ValueError, match="same market"):
        replace(crypto, data_requirements=manifest("cn_etf").data_requirements)


def test_config_only_edit_changes_code_and_candidate_identity_without_loading_plugin():
    sources = {"strategy/main.py": b"raise RuntimeError('never import this plugin')"}
    identity = StrategyCodeIdentity.from_sources("sample", sources, {"a": 1, "b": 2})
    assert identity == StrategyCodeIdentity.from_sources("sample", sources, {"b": 2, "a": 1})
    changed = StrategyCodeIdentity.from_sources("sample", sources, {"a": 2, "b": 2})
    assert identity.dependencies_hash == changed.dependencies_hash
    assert identity.identity != changed.identity
    with pytest.raises(ValueError, match="bytes"):
        StrategyCodeIdentity.from_sources("sample", {"strategy/main.py": "not bytes"}, {})
    with pytest.raises(ValueError, match="finite"):
        StrategyCodeIdentity.from_sources("sample", sources, {"a": float("inf")})

    dev, trailing = "2026-01-05", "2026-01-06"
    snapshot = DataSnapshot(
        build_id="build", snapshot_id="snapshot", trading_calendar=(dev, trailing), as_of=trailing,
        split_descriptor=SplitDescriptor(
            development=DateRange(dev, dev), trailing=DateRange(trailing, trailing),
            development_hash="dev-content", trailing_hash="trailing-content",
        ),
    )
    candidate = CandidateDigest(
        strategy_code_identity=identity, runtime_identity={"engine": "prajna"},
        execution_rules={"policy": "actual-open-v1"}, valuation_rules={"policy": "strict-close-v1"},
        cost_rules={"fee": 0}, data_snapshot=snapshot, split_identity=snapshot.split_identity,
    )
    assert candidate.identity != replace(candidate, strategy_code_identity=changed).identity
    with pytest.raises(ValueError, match="split_identity"):
        replace(candidate, split_identity="other")

    record = {"id": "human-admission", "evidence": {"reviewed": True}}
    release = StrategyRelease(
        release_id="release", candidate_digest=candidate.identity, validation_receipt_id="receipt",
        admission_record=record, scope="synthetic", data_kind="synthetic",
    )
    record["evidence"]["reviewed"] = False
    assert json.loads(json.dumps(release.to_json()))["admission_record"]["evidence"]["reviewed"]
    with pytest.raises(ValueError, match="provenance"):
        replace(release, scope="real")
    for field, invalid in (("validation_receipt_id", ""), ("admission_record", {}), ("data_kind", "replay")):
        with pytest.raises(ValueError, match=field):
            replace(release, **{field: invalid})
        payload = release.to_json()
        del payload[field]
        with pytest.raises(TypeError, match=field):
            StrategyRelease(**payload)

    event = ReleaseLifecycleEvent(release_id=release.release_id, status="paused")
    assert event.to_json() == {"release_id": "release", "status": "paused"}
    with pytest.raises(ValueError, match="lifecycle"):
        replace(event, status="running")
    with pytest.raises(FrozenInstanceError):
        release.release_id = "different"
