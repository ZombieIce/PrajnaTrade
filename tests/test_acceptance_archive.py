"""Archived scope and evidence remain binding after retirement of the renderer."""
import hashlib
import json
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs/acceptance"
SCENARIO_IDS = (
    "tests_and_cli",
    "real_snapshot_baseline",
    "real_data_mock",
    "controlled_real_llm",
    "independent_validation_reports",
    "immutable_release_forward",
)


def test_issue_17_evidence_is_scoped_and_still_blocked():
    manifest_path = DOCS / "issue-17-manifest.json"
    report_path = DOCS / "issue-17-report.md"
    assert manifest_path.is_file()
    assert report_path.is_file()
    value = json.loads(manifest_path.read_text(encoding="utf-8"))
    scenarios = {scenario["id"]: scenario for scenario in value["scenarios"]}
    assert set(scenarios) == set(SCENARIO_IDS)
    assert scenarios["tests_and_cli"]["status"] == "verified"
    assert all(
        scenarios[scenario_id]["status"] == "blocked"
        for scenario_id in SCENARIO_IDS
        if scenario_id not in {
            "tests_and_cli", "real_snapshot_baseline", "real_data_mock",
            "controlled_real_llm",
        }
    )

    real_snapshot = scenarios["real_snapshot_baseline"]
    assert real_snapshot["scope"] == {
        "data": "real",
        "agent": "mock",
        "period": "historical",
    }
    assert real_snapshot["status"] == "verified"
    assert real_snapshot["blockers"] == []
    evidence = {entry["type"]: entry for entry in real_snapshot["evidence"]}
    assert {"real_snapshot", "real_baseline", "machine_cross_check", "discovery_isolation"} <= evidence.keys()
    assert evidence["human_reconciliation"]["reference"].startswith(
        "https://github.com/ZombieIce/PrajnaTrade/issues/24#issuecomment-"
    )
    real_mock = scenarios["real_data_mock"]
    assert real_mock["status"] == "verified"
    assert real_mock["scope"] == {"data": "real", "agent": "mock", "period": "historical"}
    assert real_mock["blockers"] == []
    assert any(
        entry["type"] == "real_discovery_mock" for entry in real_mock["evidence"]
    )
    real_llm = scenarios["controlled_real_llm"]
    assert real_llm["status"] == "verified"
    assert real_llm["scope"] == {
        "data": "real",
        "agent": "real",
        "period": "historical",
    }
    assert real_llm["blockers"] == []
    llm_evidence = {entry["type"] for entry in real_llm["evidence"]}
    assert {"real_model_session", "model_submissions", "container_isolation", "model_notes"} <= llm_evidence
    real_validation = scenarios["independent_validation_reports"]
    assert real_validation["scope"] == {"data": "real", "agent": "real", "period": "historical"}
    assert real_validation["status"] == "blocked"
    assert "THRESHOLD_NOT_MET" in real_validation["observed"]
    assert {entry["type"] for entry in real_validation["evidence"]} == {
        "synthetic_mechanism", "real_validation_rejection",
    }
    for scenario in scenarios.values():
        if scenario["id"] in {
            "real_snapshot_baseline", "real_data_mock", "controlled_real_llm",
            "independent_validation_reports",
        }:
            continue
        assert scenario["scope"] == {
            "data": "synthetic",
            "agent": "mock",
            "period": "historical",
        }
        for entry in scenario["evidence"]:
            assert entry["type"] in {"test_suite", "test_file", "synthetic_mechanism"}
    for scenario in scenarios.values():
        for blocker in scenario["blockers"]:
            assert blocker["missing"].strip()
            assert blocker["unblock"].strip()
    assert value["real_chain"] == {
        "agent_candidate": None,
        "approved_releases": [],
        "forward_days": [],
    }
    assert "pending" not in value["delivery"]["test_result"]
    assert "passed" in value["delivery"]["test_result"]

    # The exact missing prerequisites from #24/#26/#27 and this handoff are
    # explicit in the checked-in manifest.
    manifest_text = manifest_path.read_text(encoding="utf-8").lower()
    for phrase in (
        "official exchange calendar",
        "point-in-time availability",
        "real protected evaluation",
        "at least two real candidates",
        "at least two consecutive, common, committed real forward trading days",
    ):
        assert phrase in manifest_text, phrase

    report = report_path.read_text(encoding="utf-8")
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    assert hashlib.sha256(canonical.encode()).hexdigest() in report
    assert "**Verdict: NOT PASSED — blocked**" in report
