"""Synthetic acceptance examples at the authorized intake and closed Recall seams."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from prajna_core.governance import redact_evidence
from prajna_core.knowledge import (
    ArtifactRef,
    EvidenceReference,
    ExperimentResult,
    IntakeGrant,
    KnowledgeError,
    KnowledgeIntake,
    Recall,
    ResearchFinding,
    ResearchHypothesis,
)


@pytest.fixture
def intake(tmp_path):
    return KnowledgeIntake(tmp_path, grants={
        "dev_writer": IntakeGrant(
            token="dev-secret", role="dev_intake", scope="synthetic",
            data_kind="synthetic", strategy_id="demo",
        ),
        "orchestrator": IntakeGrant(
            token="trusted-secret", role="trusted_redaction", scope="synthetic",
            data_kind="synthetic", strategy_id="demo",
        ),
    })


def artifact(tmp_path, name, payload):
    raw = json.dumps(payload, sort_keys=True).encode()
    path = tmp_path / "research_runs" / "demo" / "run_one" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return ArtifactRef(
        run_id="run_one", relative_path=name,
        content_digest=hashlib.sha256(raw).hexdigest(),
    )


def hypothesis(**changes):
    return ResearchHypothesis(**({
        "hypothesis_id": "hyp_one", "strategy_id": "demo", "scope": "synthetic",
        "data_kind": "synthetic", "revision": 1, "statement": "A testable ETF claim",
        "economic_mechanism": "Synthetic mechanism",
        "applicability": {
            "market": "cn_etf", "universe_class": "broad_market",
            "horizon_band": "weeks", "regime_codes": ["high_volatility"],
        },
        "kill_criteria": [{
            "metric": "excess_return", "comparator": "lt", "threshold": 0.0,
            "unit": "ratio", "diagnostic_or_horizon": "dev_backtest",
        }],
        "status": "active",
    } | changes))


def finding(**changes):
    return ResearchFinding(**({
        "finding_id": "finding_one", "strategy_id": "demo", "scope": "synthetic",
        "data_kind": "synthetic", "revision": 1, "hypothesis_id": "hyp_one",
        "hypothesis_revision": 1, "evidence_level": "E0", "assessment": "untested",
        "applicability": hypothesis().to_json()["applicability"],
        "failure_causes": [],
        "evidence": [EvidenceReference(
            source_kind="hypothesis_revision", source_id="hyp_one",
            revision=1, relation="context",
        )],
        "review_state": "published", "discovery_note": "Synthetic evidence only",
    } | changes))


def submit(intake, tmp_path, record, *, slot="one"):
    return intake.submit(
        record, artifact_ref=artifact(tmp_path, f"{slot}.json", record.to_json()),
        source_id="dev_writer", token="dev-secret", slot=slot,
    )


def publish(intake, tmp_path):
    submit(intake, tmp_path, hypothesis(), slot="hypothesis")
    submit(intake, tmp_path, finding(), slot="finding")


def test_authorized_dev_record_is_published_without_private_provenance(intake, tmp_path):
    publish(intake, tmp_path)
    recalled = Recall(
        tmp_path / "knowledge" / "published",
        scope="synthetic", data_kind="synthetic",
    )({"scope": "synthetic", "data_kind": "synthetic"})
    assert recalled["findings"][0]["finding_id"] == "finding_one"
    assert recalled["findings"][0]["hypothesis_statement"] == "A testable ETF claim"
    wire = json.dumps(recalled)
    for private in ("artifact_ref", "research_runs", "dev-secret", "metric_buckets"):
        assert private not in wire
    published = tmp_path / "knowledge" / "published"
    assert sorted(path.relative_to(published).as_posix() for path in published.rglob("*.json")) == [
        "synthetic/synthetic/projection.json",
    ]
    cards = list((tmp_path / "knowledge" / "store" / "cards").glob("*.md"))
    assert len(cards) == 1
    assert "Synthetic evidence only" in cards[0].read_text()
    assert cards[0].stat().st_mode & 0o222 == 0


def experiment(**changes):
    return ExperimentResult(**({
        "experiment_id": "exp_one", "strategy_id": "demo", "scope": "synthetic",
        "data_kind": "synthetic", "hypothesis_id": "hyp_one", "hypothesis_revision": 1,
        "evidence_level": "E2", "method": "backtest", "outcome": "completed",
        "dev_snapshot_id": "dev_one", "dev_slice_digest": "a" * 64,
        "parameter_digest": "b" * 64, "run_fingerprint": "c" * 64,
        "runtime_version": "synthetic-v1",
        "metrics": [{
            "metric": "excess_return", "finite_value": -0.02,
            "unit": "ratio", "method": "dev_backtest",
        }],
    } | changes))


def recall(tmp_path, **query):
    return Recall(
        tmp_path / "knowledge" / "published", scope="synthetic", data_kind="synthetic",
    )({"scope": "synthetic", "data_kind": "synthetic"} | query)


def test_refutation_appends_and_retains_both_sides(intake, tmp_path):
    publish(intake, tmp_path)
    submit(intake, tmp_path, experiment(), slot="exp_one")
    submit(intake, tmp_path, experiment(experiment_id="exp_two"), slot="exp_two")
    supported = finding(
        revision=2, supersedes_revision=1, evidence_level="E2", assessment="supported",
        evidence=[*finding().evidence, EvidenceReference(
            source_kind="experiment_result", source_id="exp_one", relation="supports",
        )],
    )
    submit(intake, tmp_path, supported, slot="support")
    refuted = finding(
        revision=3, supersedes_revision=2, evidence_level="E2", assessment="refuted",
        evidence=[*supported.evidence, EvidenceReference(
            source_kind="experiment_result", source_id="exp_two", relation="contradicts",
        )],
    )
    submit(intake, tmp_path, refuted, slot="refute")
    result = recall(tmp_path)["findings"][0]
    assert result["revision"] == 3
    assert {ref["relation"] for ref in result["evidence"]} == {
        "supports", "contradicts", "context",
    }
    assert "metrics" not in json.dumps(result)
    with pytest.raises(KnowledgeError, match="invalid_reference"):
        submit(intake, tmp_path, finding(
            revision=4, supersedes_revision=3, evidence_level="E2", assessment="refuted",
            evidence=[refuted.evidence[-1]],
        ), slot="drop_support")


@pytest.mark.parametrize("protected", ["build_id", "trailing_hash"])
def test_experiment_contract_rejects_trusted_snapshot_fields(protected):
    with pytest.raises(TypeError):
        experiment(**{protected: "protected-value"})


@pytest.mark.parametrize("change", [
    {"dev_slice_digest": "not-a-digest"},
    {"metrics": [{"metric": "nav", "finite_value": float("nan"),
                  "unit": "ratio", "method": "dev_backtest"}]},
    {"outcome": "passed"},
])
def test_experiment_rejects_invalid_dev_provenance(change):
    with pytest.raises(KnowledgeError, match="invalid_record"):
        experiment(**change)


def test_cross_partition_and_other_hypothesis_references_are_rejected(intake, tmp_path):
    publish(intake, tmp_path)
    submit(intake, tmp_path, hypothesis(hypothesis_id="hyp_two"), slot="hyp_two")
    submit(intake, tmp_path, experiment(hypothesis_id="hyp_two"), slot="other_exp")
    with pytest.raises(KnowledgeError, match="invalid_reference"):
        submit(intake, tmp_path, finding(
            revision=2, supersedes_revision=1, evidence_level="E2", assessment="supported",
            evidence=[EvidenceReference(
                source_kind="experiment_result", source_id="exp_one", relation="supports",
            )],
        ), slot="wrong_lineage")
    with pytest.raises(KnowledgeError, match="not_authorized"):
        submit(intake, tmp_path, hypothesis(scope="replay", data_kind="replay"), slot="cross")


def test_changed_kill_criteria_requires_new_hypothesis_identity(intake, tmp_path):
    submit(intake, tmp_path, hypothesis(), slot="hyp")
    criteria = [dict(hypothesis().to_json()["kill_criteria"][0], threshold=-0.1)]
    with pytest.raises(KnowledgeError, match="new_hypothesis_required"):
        submit(intake, tmp_path, hypothesis(
            revision=2, supersedes_revision=1, kill_criteria=criteria,
        ), slot="rewrite")
    submit(intake, tmp_path, hypothesis(
        hypothesis_id="hyp_two", kill_criteria=criteria,
        derived_from_hypothesis_id="hyp_one", derived_from_revision=1,
    ), slot="new_hypothesis")


def summary(data_kind="synthetic", evidence_level="E4"):
    return redact_evidence({
        "evidence_level": evidence_level, "data_kind": data_kind, "verdict": "failed",
        "metric_buckets": {"excess_return": -0.024, "max_drawdown": -0.03, "cost_drag": 0.01},
        "failure_codes": ["cost_drag"], "applicability_tags": ["cn_etf", "1d"],
    }, scope=data_kind)


def test_trusted_summary_is_idempotent_human_only_and_cannot_trigger_republish(intake, tmp_path):
    publish(intake, tmp_path)
    projection = tmp_path / "knowledge" / "published" / "synthetic" / "synthetic" / "projection.json"
    before = (projection.read_bytes(), projection.stat().st_mtime_ns, recall(tmp_path))
    for level in ("E3", "E4"):
        evidence = summary(evidence_level=level)
        kwargs = {"source_id": "orchestrator", "token": "trusted-secret", "slot": level}
        summary_id = intake.submit_summary(evidence, **kwargs)
        assert intake.submit_summary(evidence, **kwargs) == summary_id
        review = intake.review_summaries(source_id="orchestrator", token="trusted-secret")
        assert review[0]["summary"]["evidence_level"] == level
        for forged in (evidence.to_json(), {"ShadowResult": {"nav": 100}}):
            with pytest.raises(KnowledgeError, match="invalid_record"):
                intake.submit_summary(forged, **(kwargs | {"slot": "forgery"}))
        with pytest.raises(KnowledgeError, match="not_authorized"):
            intake.submit_summary(
                evidence, source_id="dev_writer", token="dev-secret", slot="forged",
            )
    for protected in ("trusted_store/raw_trailing.json", "shadow_ledgers/ledger.json"):
        path = tmp_path / protected
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"protected": "changed"}')
    assert (projection.read_bytes(), projection.stat().st_mtime_ns, recall(tmp_path)) == before
    with pytest.raises(KnowledgeError, match="not_authorized"):
        intake.submit_summary(
            summary("replay"), source_id="orchestrator", token="trusted-secret", slot="cross",
        )
    with pytest.raises(KnowledgeError, match="not_authorized"):
        intake.review_summaries(source_id="dev_writer", token="dev-secret")


def test_crash_after_append_recovers_same_slot_and_never_exposes_partial_projection(
    intake, tmp_path, monkeypatch,
):
    publish(intake, tmp_path)
    before = recall(tmp_path)
    real_replace = os.replace
    with monkeypatch.context() as patch:
        def interrupt_projection(source, destination):
            if Path(destination).name == "projection.json":
                raise OSError("private-path-to-protected-source")
            return real_replace(source, destination)
        patch.setattr(os, "replace", interrupt_projection)
        with pytest.raises(KnowledgeError, match="^unavailable$"):
            submit(intake, tmp_path, finding(
                revision=2, supersedes_revision=1, review_state="withdrawn",
            ), slot="withdraw")
    assert recall(tmp_path) == before
    for _ in range(2):
        submit(intake, tmp_path, finding(
            revision=2, supersedes_revision=1, review_state="withdrawn",
        ), slot="withdraw")
        assert recall(tmp_path)["findings"] == []
    with pytest.raises(KnowledgeError, match="conflicting_retry"):
        submit(intake, tmp_path, finding(
            revision=2, supersedes_revision=1, review_state="published",
        ), slot="withdraw")


@pytest.mark.parametrize("table", ["records", "summaries"])
@pytest.mark.parametrize("attack", ["UPDATE {0} SET payload='{{}}'", "DELETE FROM {0}",
                                    "INSERT OR REPLACE INTO {0} SELECT * FROM {0}"])
def test_sqlite_rejects_mutation_even_from_accidental_owner_sql(intake, tmp_path, table, attack):
    publish(intake, tmp_path)
    intake.submit_summary(
        summary(), source_id="orchestrator", token="trusted-secret", slot="summary",
    )
    with sqlite3.connect(tmp_path / "knowledge" / "store" / "index.sqlite3") as db:
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(attack.format(table))


@pytest.mark.parametrize("corruption", ["protected_tier", "raw_metrics", "bad_shape"])
def test_recall_fails_closed_on_non_dev_or_malformed_projection(intake, tmp_path, corruption):
    publish(intake, tmp_path)
    projection_path = tmp_path / "knowledge/published/synthetic/synthetic/projection.json"
    projection = json.loads(projection_path.read_text())
    if corruption == "protected_tier":
        projection["findings"][0]["evidence_level"] = "E4"
    elif corruption == "raw_metrics":
        projection["findings"][0]["trailing_hash"] = "protected-value"
    else:
        projection = {"findings": "private-path"}
    if corruption != "bad_shape":
        projection["projection_version"] = hashlib.sha256(json.dumps(
            projection["findings"], sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
    # Simulate storage damage from the trusted owner, not Discovery write access.
    projection_path.chmod(0o644)
    projection_path.write_text(json.dumps(projection))
    with pytest.raises(KnowledgeError, match="^unavailable$"):
        recall(tmp_path)


def test_experiment_accepts_materialized_dev_snapshot_digest_identity(intake, tmp_path):
    submit(intake, tmp_path, hypothesis(), slot="hyp")
    submit(intake, tmp_path, experiment(dev_snapshot_id="1" * 64), slot="dev_digest")


def test_retired_hypothesis_invalidates_published_reference_closure(intake, tmp_path):
    publish(intake, tmp_path)
    submit(intake, tmp_path, hypothesis(
        revision=2, supersedes_revision=1, status="retired",
    ), slot="retire")
    assert recall(tmp_path)["findings"] == []


def test_retro_proposals_have_no_store_authority_or_operator_shadow_input(intake, tmp_path):
    skill = Path(".github/skills/prajna-retro/SKILL.md").read_text()
    assert "Record / Reflect / Revise" in skill
    assert "Never read operator `ShadowResult`" in skill
    assert "Never write `knowledge/store/`" in skill
    assert "proposals" in skill and "RedactedEvidenceSummary" in skill
    for source in ("Discovery", "prajna-retro"):
        with pytest.raises(KnowledgeError, match="not_authorized"):
            intake.submit(
                hypothesis(), artifact_ref=artifact(tmp_path, "proposal.json", {}),
                source_id=source, token="self-declared", slot="forged",
            )
        with pytest.raises(KnowledgeError, match="not_authorized"):
            intake.submit_summary(
                summary(), source_id=source, token="self-declared", slot="forged",
            )


@pytest.mark.parametrize("query,code", [
    ({}, "invalid_query"),
    ({"scope": "synthetic", "data_kind": "*"}, "invalid_query"),
    ({"scope": "synthetic", "data_kind": "real"}, "invalid_query"),
    ({"scope": "real", "data_kind": "real"}, "not_authorized"),
    ({"scope": "synthetic", "data_kind": "synthetic", "limit": 0}, "invalid_query"),
    ({"scope": "synthetic", "data_kind": "synthetic", "limit": 51}, "invalid_query"),
    ({"scope": "synthetic", "data_kind": "synthetic", "limit": True}, "invalid_query"),
    ({"scope": "synthetic", "data_kind": "synthetic", "strategy_id": "*"}, "invalid_query"),
    ({"scope": "synthetic", "data_kind": "synthetic", "sql": "SELECT *"}, "invalid_query"),
    ({"scope": "synthetic", "data_kind": "synthetic", "path": "../store"}, "invalid_query"),
])
def test_recall_rejects_nonclosed_queries_without_input_echo(intake, tmp_path, query, code):
    reader = Recall(
        tmp_path / "knowledge" / "published", scope="synthetic", data_kind="synthetic",
    )
    with pytest.raises(KnowledgeError, match=f"^{code}$"):
        reader(query)


def test_recall_filters_limits_orders_and_hides_drafts(intake, tmp_path):
    with pytest.raises(KnowledgeError, match="^unavailable$"):
        recall(tmp_path)
    publish(intake, tmp_path)
    before = recall(tmp_path)
    submit(intake, tmp_path, finding(
        finding_id="hidden_finding", review_state="draft", discovery_note="unpublished-private",
    ), slot="draft")
    assert recall(tmp_path) == before
    submit(intake, tmp_path, finding(finding_id="finding_two"), slot="second")
    assert [row["finding_id"] for row in recall(tmp_path)["findings"]] == [
        "finding_two", "finding_one",
    ]
    assert recall(tmp_path, limit=1)["findings"][0]["finding_id"] == "finding_two"
    assert len(recall(tmp_path, limit=50)["findings"]) == 2
    assert recall(tmp_path, strategy_id="unknown")["findings"] == []
    assert recall(tmp_path, hypothesis_id="unknown")["findings"] == []
    submit(intake, tmp_path, finding(
        revision=2, supersedes_revision=1, review_state="withdrawn",
        discovery_note="withdrawn-private",
    ), slot="withdraw")
    assert [row["finding_id"] for row in recall(tmp_path)["findings"]] == ["finding_two"]
    assert "private" not in json.dumps(recall(tmp_path))


@pytest.mark.parametrize("attack", ["digest", "symlink", "cross_strategy", "outside"])
def test_intake_rejects_unowned_or_modified_artifacts(intake, tmp_path, attack):
    ref = artifact(tmp_path, "hyp.json", {})
    if attack == "digest":
        (tmp_path / "research_runs/demo/run_one/hyp.json").write_text("changed")
    elif attack == "symlink":
        path = tmp_path / "research_runs/demo/run_one/hyp.json"
        path.unlink()
        other = tmp_path / "private.json"
        other.write_text("{}")
        path.symlink_to(other)
    elif attack == "cross_strategy":
        run = tmp_path / "research_runs/demo/run_one"
        other = tmp_path / "research_runs/another/run_one"
        other.mkdir(parents=True)
        (other / "hyp.json").write_text("{}")
        (run / "hyp.json").unlink()
        run.rmdir()
        run.symlink_to(other, target_is_directory=True)
    else:
        with pytest.raises(KnowledgeError, match="^invalid_artifact$"):
            ArtifactRef(run_id="run_one", relative_path="../../private.json",
                        content_digest=ref.content_digest)
        return
    with pytest.raises(KnowledgeError, match="^(invalid_artifact|digest_mismatch)$"):
        intake.submit(
            hypothesis(), artifact_ref=ref, source_id="dev_writer",
            token="dev-secret", slot="hyp",
        )
    with pytest.raises(KnowledgeError, match="^unavailable$"):
        recall(tmp_path)


def test_concurrent_retries_and_stale_predecessors_do_not_overwrite(intake, tmp_path):
    publish(intake, tmp_path)
    record = finding(revision=2, supersedes_revision=1, discovery_note="new revision")
    ref = artifact(tmp_path, "revision.json", record.to_json())
    def attempt(_):
        return intake.submit(
            record, artifact_ref=ref, source_id="dev_writer", token="dev-secret",
            slot="same_retry",
        )
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(attempt, range(4))) == ["finding_one"] * 4
    with pytest.raises(KnowledgeError, match="^stale_revision$"):
        submit(intake, tmp_path, record, slot="new_slot_same_revision")
    assert recall(tmp_path)["findings"][0]["discovery_note"] == "new revision"
    assert len(list((tmp_path / "knowledge/store/cards").glob("*.md"))) == 2


@pytest.mark.parametrize("data_kind", ["synthetic", "replay"])
def test_nonreal_shadow_summary_cannot_be_queried_as_real(tmp_path, data_kind):
    writer = KnowledgeIntake(tmp_path, grants={"trusted": IntakeGrant(
        token="trusted-secret", role="trusted_redaction", scope=data_kind,
        data_kind=data_kind, strategy_id="demo",
    )})
    writer.submit_summary(
        summary(data_kind), source_id="trusted", token="trusted-secret", slot="shadow",
    )
    assert not list((tmp_path / "knowledge/published").iterdir())
    reader = Recall(tmp_path / "knowledge/published", scope="real", data_kind="real")
    with pytest.raises(KnowledgeError, match="^unavailable$"):
        reader({"scope": "real", "data_kind": "real"})


def test_intake_never_follows_storage_symlinks_outside_external_root(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "not_knowledge"
    outside.mkdir()
    (root / "knowledge").symlink_to(outside, target_is_directory=True)
    with pytest.raises(KnowledgeError, match="^external_storage_required$"):
        KnowledgeIntake(root, grants={"dev_writer": IntakeGrant(
            token="dev-secret", role="dev_intake", scope="synthetic",
            data_kind="synthetic", strategy_id="demo",
        )})
    assert not list(outside.iterdir())


def test_summary_retry_cannot_rebind_the_authorized_source_to_another_strategy(intake, tmp_path):
    kwargs = {"source_id": "orchestrator", "token": "trusted-secret", "slot": "summary"}
    intake.submit_summary(summary(), **kwargs)
    rebound = KnowledgeIntake(tmp_path, grants={"orchestrator": IntakeGrant(
        token="trusted-secret", role="trusted_redaction", scope="synthetic",
        data_kind="synthetic", strategy_id="another_strategy",
    )})
    with pytest.raises(KnowledgeError, match="^conflicting_retry$"):
        rebound.submit_summary(summary(), **kwargs)


def test_artifact_symlink_swap_after_containment_check_is_rejected(intake, tmp_path, monkeypatch):
    ref = artifact(tmp_path, "hyp.json", {})
    owned = tmp_path / "research_runs/demo/run_one/hyp.json"
    protected = tmp_path / "protected.json"
    protected.write_text("{}")
    original_resolve = Path.resolve
    swapped = False
    def swap_after_check(path, *args, **kwargs):
        nonlocal swapped
        resolved = original_resolve(path, *args, **kwargs)
        if path == owned and not swapped:
            owned.unlink()
            owned.symlink_to(protected)
            swapped = True
        return resolved
    monkeypatch.setattr(Path, "resolve", swap_after_check)
    with pytest.raises(KnowledgeError, match="^invalid_artifact$"):
        intake.submit(
            hypothesis(), artifact_ref=ref, source_id="dev_writer",
            token="dev-secret", slot="hyp",
        )
    assert swapped


def test_process_death_after_canonical_commit_recovers_on_same_source_slot(intake, tmp_path):
    record = hypothesis()
    ref = artifact(tmp_path, "hyp.json", record.to_json())
    child = """
import json
import os
import sys
from pathlib import Path
from prajna_core.knowledge import ArtifactRef, IntakeGrant, KnowledgeIntake, ResearchHypothesis

root = Path(sys.argv[1])
writer = KnowledgeIntake(root, grants={"dev_writer": IntakeGrant(
    token="dev-secret", role="dev_intake", scope="synthetic",
    data_kind="synthetic", strategy_id="demo",
)})
os.replace = lambda *_: os._exit(73)
writer.submit(
    ResearchHypothesis(**json.loads(sys.argv[2])),
    artifact_ref=ArtifactRef(**json.loads(sys.argv[3])),
    source_id="dev_writer", token="dev-secret", slot="crash_slot",
)
"""
    result = subprocess.run(
        [sys.executable, "-c", child, str(tmp_path),
         json.dumps(record.to_json()), json.dumps(ref.to_json())],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 73, result.stderr
    with pytest.raises(KnowledgeError, match="^unavailable$"):
        recall(tmp_path)
    assert intake.submit(
        record, artifact_ref=ref, source_id="dev_writer",
        token="dev-secret", slot="crash_slot",
    ) == "hyp_one"
    assert recall(tmp_path)["findings"] == []
    with pytest.raises(KnowledgeError, match="^stale_revision$"):
        intake.submit(
            record, artifact_ref=ref, source_id="dev_writer",
            token="dev-secret", slot="another_slot",
        )


@pytest.mark.parametrize("change", [{"market": "crypto_spot"}, {"regime_codes": []}])
def test_finding_cannot_widen_its_hypothesis_applicability(intake, tmp_path, change):
    submit(intake, tmp_path, hypothesis(), slot="hyp")
    applicability = hypothesis().to_json()["applicability"] | change
    with pytest.raises(KnowledgeError, match="^invalid_reference$"):
        submit(intake, tmp_path, finding(applicability=applicability), slot="widen")


def test_each_partition_publishes_only_its_own_projection(tmp_path):
    grants = {
        f"{kind}_writer": IntakeGrant(
            token=f"{kind}-secret", role="dev_intake", scope=kind, data_kind=kind, strategy_id="demo",
        ) for kind in ("synthetic", "real")
    }
    writer = KnowledgeIntake(tmp_path, grants=grants)
    for kind in ("synthetic", "real"):
        for slot, record in (
            ("hypothesis", hypothesis(scope=kind, data_kind=kind)),
            ("finding", finding(scope=kind, data_kind=kind, finding_id=f"{kind}_finding")),
        ):
            writer.submit(
                record, artifact_ref=artifact(tmp_path, f"{kind}-{slot}.json", record.to_json()),
                source_id=f"{kind}_writer", token=f"{kind}-secret", slot=slot,
            )
    published = tmp_path / "knowledge" / "published"
    for kind in ("synthetic", "real"):
        wire = (published / kind / kind / "projection.json").read_text()
        other = "real" if kind == "synthetic" else "synthetic"
        assert f"{kind}_finding" in wire and f"{other}_finding" not in wire
        recalled = Recall(published, scope=kind, data_kind=kind)({"scope": kind, "data_kind": kind})
        assert [row["finding_id"] for row in recalled["findings"]] == [f"{kind}_finding"]
    assert not (published / "projection.json").exists()
