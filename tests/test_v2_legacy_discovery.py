"""Replay an archived synthetic Discovery from 6d95dbf via the public operator CLI."""

import json
from pathlib import Path

import pytest
from cli_helpers import module_cli
from test_v2_auto_history_cli import COLLECTED, DATA, DEFINE, SESSIONS, LoopbackProvider, Market
from test_v2_observed_discovery import MACOS


@pytest.fixture
def archived_run(tmp_path):
    pool = ("511260", "513300", "518880")
    (tmp_path / "PrajnaStrategies").mkdir()
    created = module_cli(DEFINE, "--pool", *pool, "--benchmark", *pool, "--date-axis", "observed_union",
                         "--confirm", cwd=tmp_path)
    assert created.returncode == 0, created.stdout
    provider = LoopbackProvider(Market(pool))
    try:
        synced = module_cli(DATA, "sync", "--strategy", "etf_daily", "--start", SESSIONS[0], "--end", SESSIONS[11],
                            "--collected-at", COLLECTED, cwd=tmp_path, env=provider.env())
        assert synced.returncode == 0, synced.stdout
    finally:
        provider.close()
    data = tmp_path / "PrajnaData"
    fixture = Path(__file__).parent / "fixtures/issue202"
    receipt = data / "research_receipts/base.json"
    report = data / "research_runs/base/comparison.json"
    for path in (receipt, report):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((fixture / path.name).read_bytes())
    snapshot = json.loads(receipt.read_bytes())["dev_snapshot_id"]
    assert json.loads(synced.stdout)["dev_snapshot_id"] == snapshot
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"runtime_revision": "observed-open-lot-v1", "initial_cash": 1_000_000,
                                  "transaction_cost_bps": 0}))
    return (DATA, "discover", "--strategy", "etf_daily", "--dev-snapshot", snapshot, "--policy", policy)


@pytest.mark.isolation
@MACOS
def test_explicit_observed_axis_reproduces_archived_stdlib_run_only_on_request(tmp_path, archived_run):
    data = tmp_path / "PrajnaData"
    receipt = data / "research_receipts/base.json"
    report = data / "research_runs/base/comparison.json"
    before = receipt.read_bytes(), report.read_bytes()
    result = module_cli(*archived_run, "--replay-run", "base", "--run", "again", cwd=tmp_path)
    assert result.returncode == 0, (result.stdout, result.stderr)
    replay = json.loads(result.stdout)
    assert replay["environment_lock"] is None and replay["preflight"] == {"strategy": "passed"}
    assert replay["replay_of"] == "base" and replay["cycle_id"] is None
    assert replay["research_identity"] == "ec0c8d1e8ec3b1a09d616531a5b2dafab53aad2051e2a267820c0d3f2f96190b"
    comparison = json.loads((data / "research_runs/again/comparison.json").read_bytes())
    for key, value in json.loads(before[1]).items():
        assert comparison[key] == value
    assert comparison["benchmark"]["equity_curve"][-1]["nav"] == 1_000_610.5
    current = module_cli(*archived_run, "--run", "new", cwd=tmp_path)
    assert current.returncode == 0, current.stdout
    modern = json.loads(current.stdout)
    assert modern["environment_lock"] and modern["research_identity"] != replay["research_identity"]
    assert before == (receipt.read_bytes(), report.read_bytes())
    lookup = module_cli(DATA, "runs", "--strategy", "etf_daily", "--run", "again", cwd=tmp_path)
    assert json.loads(lookup.stdout)["runs"] == [replay]
    # A modern lock-bound run is not a substitute for an original stdlib receipt.
    refused = module_cli(*archived_run, "--replay-run", "new", "--run", "wrong", cwd=tmp_path)
    assert refused.returncode == 2 and "pre-cycle" in json.loads(refused.stdout)["error"]


def test_legacy_replay_requires_original_receipt_intent_policy_and_code(tmp_path, archived_run):
    data = tmp_path / "PrajnaData"

    def reject(reason, *flags, run="base"):
        result = module_cli(*archived_run, "--replay-run", run, "--run", "trial", *flags, cwd=tmp_path)
        assert result.returncode == 2 and reason in json.loads(result.stdout)["error"], result.stdout
        assert not (data / "research_runs/trial").exists()
        assert not (data / "research_receipts/trial.json").exists()

    reject("run name", run="../base")
    reject("Missing", run="missing")
    reject("policy", "--environment-lock", "a" * 64)
    reject("policy", "--slippage-bps", "0")
    reject("not --cycle", "--cycle", "b" * 64)
    receipt = data / "research_receipts/base.json"
    original = receipt.read_bytes()
    receipt.write_text(json.dumps({**json.loads(original), "dev_snapshot_id": "0" * 64}))
    reject("projection")
    receipt.write_bytes(original)
    policy = tmp_path / "policy.json"
    before = policy.read_bytes()
    policy.write_text(json.dumps({**json.loads(before), "initial_cash": 200_000}))
    reject("Research identity")
    policy.write_bytes(before)
    package = tmp_path / "PrajnaStrategies/etf_daily"
    source = package / "strategy/decision.py"
    source.write_text(source.read_text() + "\n# changed package\n")
    reject("Research identity")
    (package / "requirements.txt").write_text("numpy\n")
    reject("dependencies")


@pytest.mark.isolation
@MACOS
def test_legacy_replay_never_publishes_a_divergent_result(tmp_path, archived_run):
    # The older format committed only to the inputs. Require the complete
    # isolated result to match even when those inputs are unchanged.
    data = tmp_path / "PrajnaData"
    report = data / "research_runs/base/comparison.json"
    old = json.loads(report.read_bytes())
    old["benchmark"]["equity_curve"][-1]["nav"] += 1
    report.write_text(json.dumps(old))
    result = module_cli(*archived_run, "--replay-run", "base", "--run", "again", cwd=tmp_path)
    assert result.returncode == 2 and "Replay result differs" in json.loads(result.stdout)["error"]
    assert not (data / "research_runs/again").exists()
    assert not (data / "research_receipts/again.json").exists()
    assert json.loads(report.read_bytes()) == old
