"""Installed native ETF Validation using synthetic, audited market partitions only."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from cli_helpers import data_report, offline_env
from test_v2_etf_prepare import PRICES
from test_v2_etf_research_bridge import DENIED_ACCESS_AUDIT, operator  # noqa: F401
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import FUNDS, SESSIONS, synthetic_release
from test_v2_native_etf_factor import native_cycle
from test_v2_observed_discovery import MACOS

from prajna_core.data.market_versions import read_daily_version_header


def _partitions(root, acquisitions, days):
    return {
        part["sha256"] for acquisition in acquisitions
        for part in read_daily_version_header(root / "PrajnaData", acquisition["version_id"])["partitions"]
        if part["table"] in {"daily", "status"} and part["date"] in days
    }


def _validation(root, command, *args, allowed=(), code=0):
    entry = Path(sys.executable).with_name("prajna-validation")
    env = offline_env(root)
    with (root / "sitecustomize.py").open("a", encoding="utf-8") as hook:
        hook.write(DENIED_ACCESS_AUDIT)
    env.update(PRAJNA_TEST_DENIAL_LAKE=str(root / "PrajnaData" / "market_data"),
               PRAJNA_TEST_ALLOWED_PARTITIONS=",".join(sorted(allowed)))
    result = subprocess.run([entry, command, "--workspace", str(root), *args], env=env,
                            cwd=root, capture_output=True, text=True, timeout=60)
    assert result.returncode == code, (result.stdout, result.stderr)
    if code == 87:
        assert "Denied request attempted market payload access" in result.stderr
        return None
    return json.loads(result.stdout)


@pytest.mark.isolation
@MACOS
def test_installed_freeze_native_trial_does_not_open_held_out_rows(tmp_path, capsys, operator):  # noqa: F811
    def invoke(*args):
        return data_report(tmp_path, capsys, *args)

    record_workspace(tmp_path)
    (tmp_path / "PrajnaStrategies").mkdir()
    claims = {
        (symbol, day, field): {"lower": "09:30:00", "effective_at": day + "T09:30:00+08:00"}
        for symbol in FUNDS for day in SESSIONS for field in ("etf_open", "suspended")
    }
    publication, acquisitions = synthetic_release(tmp_path, capsys, fields=PRICES, invoke=invoke,
                                                   evidence_sessions=len(SESSIONS), claim_overrides=claims)
    grant, cycle = native_cycle(invoke, publication, fields=PRICES)
    discovery_only = _partitions(tmp_path, acquisitions, cycle["warmup"] + cycle["development"])
    common = ("--strategy", "portfolio", "--template", "permanent", "--warmup", "2")
    plan = operator("etf", "preview", *common, program="prajna-discovery", allowed=set())
    trial = operator("etf", "run", *common, "--run", "selection", "--preview-id", plan["preview_id"],
                     program="prajna-discovery", allowed=discovery_only)
    frozen = operator("freeze", "--strategy", "portfolio", "--run", "selection", "--etf-cycle", cycle["cycle_id"],
                      "--research-grant", grant, program="prajna-validation", allowed=discovery_only)
    assert frozen["status"] == "frozen"
    assert frozen["data_kind"] == "synthetic"
    assert frozen["cycle_id"] == trial["cycle_id"]
    assert frozen["scoring_sessions"][0] == cycle["validation_boundary"]["start"]
    assert frozen["scoring_sessions"][-1] == cycle["validation_boundary"]["end"]
    assert frozen["strategy_code_identity"] == trial["package"]
    assert frozen["cost_rules"] == trial["options"]
    assert frozen["execution_rules"]["benchmark_members"] == trial["benchmark_members"]
    assert trial["development"][-1] < frozen["scoring_sessions"][0]
    # Denial must happen before opening market bytes even if the freeze is valid.
    identity = frozen["candidate_digest"]
    inputs = ("--candidate", identity, "--authorization-id", "synthetic-use")
    assert "active operator authorization" in _validation(tmp_path, "run", *inputs, code=2)["error"]
    _validation(tmp_path, "authorize", *inputs, code=2)
    assert _validation(tmp_path, "authorize", *inputs, "--confirm")["status"] == "authorized"

    # A changed implementation cannot borrow the original sealed strategy ID.
    source = tmp_path / "PrajnaStrategies" / "portfolio" / "strategy" / "decision.py"
    source.write_bytes(source.read_bytes() + b"\n# changed bytes\n")
    freeze_args = ("--strategy", "portfolio", "--run", "selection", "--etf-cycle", cycle["cycle_id"],
                   "--research-grant", grant)
    rejected = _validation(tmp_path, "freeze", *freeze_args, allowed=discovery_only, code=2)
    assert "restore" in rejected["error"].lower()
    # A frozen run instead loads the sealed code, not the edited live package.
    all_scoped = discovery_only | _partitions(tmp_path, acquisitions, frozen["scoring_sessions"])
    # Positive protection control: the process stops as soon as an otherwise
    # authorized request attempts to open a held-out partition. Retrying uses
    # the same reservation and doesn't issue a second authorization.
    _validation(tmp_path, "run", *inputs, allowed=discovery_only, code=87)
    waiting = _validation(tmp_path, "history", "--candidate", identity)
    assert waiting["use_count"] == 1 and waiting["uses"][0]["status"] == "reserved"
    accepted = _validation(tmp_path, "run", *inputs, allowed=all_scoped)
    assert accepted["status"] == "completed" and accepted["use_number"] == 1
    receipt = accepted["validation_receipt_id"]
    report = _validation(tmp_path, "report", "--receipt", receipt)
    assert report["scope"] == "validation" and report["evidence_grade"] == "L3"
    assert report["return_basis"] == "unadjusted_price_only"
    assert report["actual_source_observations"]
    assert all(row["system"]["received_at"] and row["session"] in frozen["scoring_sessions"]
               for row in report["actual_source_observations"])
    for side in ("candidate", "benchmark"):
        assert report[side]["metrics"]["complete_interval"]
        assert [p["date"] for p in report[side]["equity_curve"]] == frozen["scoring_sessions"]
        assert report[side]["fills"]
    assert _validation(tmp_path, "run", *inputs) == accepted
    assert _validation(tmp_path, "report", "--receipt", receipt) == report
    history = _validation(tmp_path, "history", "--candidate", identity)
    assert history["use_count"] == 1 and history["recorded_local_candidate_count"] == 1
    assert len(history["uses"][0]["attempts"]) == 2

    admission = ("--candidate", identity, "--receipt", receipt, "--admission-id", "synthetic-admission",
                 "--approved-by", "synthetic-operator")
    assert "human approval" in _validation(tmp_path, "admit", *admission, code=2)["error"].lower()
    admitted = _validation(tmp_path, "admit", *admission, "--confirm")
    assert admitted["candidate_digest"] == identity and admitted["data_kind"] == "synthetic"
    assert _validation(tmp_path, "release", "--release", admitted["release_id"]) == admitted

    another = ("--candidate", identity, "--authorization-id", "repeat-use")
    _validation(tmp_path, "authorize", *another, "--confirm")
    assert _validation(tmp_path, "run", *another, code=3)["status"] == "warning"
    assert _validation(tmp_path, "history", "--candidate", identity)["use_count"] == 1

    # A mixed invalid batch is rejected before the first valid candidate uses
    # protected data or spends an attempt.
    bad_batch = (*another, "--candidate", identity, "--authorization-id", "never-authorized")
    _validation(tmp_path, "run", *bad_batch, "--acknowledge-overlap", code=2)
    assert _validation(tmp_path, "history", "--candidate", identity)["use_count"] == 1

    # The old mode's authorization cannot be borrowed by an exact but
    # separately frozen strict selection. Strict refusal never opens rows.
    source.write_bytes(source.read_bytes().removesuffix(b"\n# changed bytes\n"))
    strict = _validation(tmp_path, "freeze", *freeze_args, "--mode", "strict", allowed=discovery_only)
    assert strict["candidate_digest"] != identity
    wrong = ("--candidate", strict["candidate_digest"], "--authorization-id", "synthetic-use")
    assert "exact ETF candidate" in _validation(tmp_path, "run", *wrong, code=2)["error"]
    strict_use = ("--candidate", strict["candidate_digest"], "--authorization-id", "strict-use")
    _validation(tmp_path, "authorize", *strict_use, "--confirm")
    failure = _validation(tmp_path, "run", *strict_use, "--acknowledge-overlap", code=3)
    assert failure["reason"] == "strict_native_open_and_release_evidence_unavailable"
    assert "validation_receipt_id" not in failure

    revoked = _validation(tmp_path, "revoke-authorization", "--authorization-id", "synthetic-use", "--confirm")
    assert revoked["status"] == "revoked"
    _validation(tmp_path, "run", *inputs, code=2)
    _validation(tmp_path, "report", "--receipt", receipt, code=2)
    resumed = operator("etf", "resume", "--run", "selection", program="prajna-discovery", allowed=set())
    assert resumed == trial and receipt not in str(resumed)
    _validation(tmp_path, "report", "--receipt", failure["report_id"])
    operator("revoke-etf-research", "--research-grant", grant, allowed=set())
    _validation(tmp_path, "report", "--receipt", failure["report_id"], code=2)


@pytest.mark.isolation
@MACOS
def test_installed_freeze_locked_risk_and_external_etf_and_batch(tmp_path, capsys, operator):  # noqa: F811
    from datetime import date, timedelta

    from test_v2_etf_external_strategy import external, synthetic_prices

    record_workspace(tmp_path)
    external(tmp_path / "PrajnaStrategies", FUNDS, 6)
    dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(33)]
    days = [d.isoformat() for d in dates if d.weekday() < 5]
    claims = {
        (symbol, day, field): {"kind": "exact", "lower": "09:30:00", "upper": "09:30:00",
                               "effective_at": day + "T09:30:00+08:00"}
        for symbol in FUNDS for day in days for field in ("etf_open", "suspended")
    }
    publication, acquisitions = synthetic_release(
        tmp_path, capsys, dates=dates, fields=PRICES, evidence_sessions=len(days), anchor_delay=0,
        claim_overrides=claims, closes=synthetic_prices(FUNDS, days),
    )
    # This fixture spans a different month than the shared native-cycle helper.
    grant = data_report(
        tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", publication["etf_handoff_version"],
        "--research-purpose", "historical_discovery", "--expires-at", "2099-01-01T00:00:00+08:00",
        "--allow-l3", "--symbols", *FUNDS, "--fields", *PRICES, "--start", days[0], "--end", days[-1],
        "--as-of", f"{days[-1]}T15:31:00+08:00",
    )["grant_id"]
    candidates = []
    for strategy, flags in (
        ("low_vol", ("--template", "inverse_volatility", "--parameters", '{"window":6}')),
        ("risk_parity", ("--template", "erc", "--parameters", '{"window":6}')),
        ("external_mix", ()),
    ):
        arguments = ("--name", "basket", "--research-grant", grant, "--strategy", strategy, "--warmup", "6", *flags)
        plan = operator("etf", "preview", *arguments, program="prajna-discovery")
        # The audit allows only the published operator metadata and already
        # authorized Development columns. Not a single trailing Parquet ID.
        allowed = _partitions(tmp_path, acquisitions, plan["warmup"] + plan["development"])
        result = operator("etf", "run", *arguments, "--run", strategy, "--preview-id", plan["preview_id"],
                          program="prajna-discovery", allowed=allowed, metadata_writes=("daily_builds", "daily_cycles"))
        freeze = ("--strategy", strategy, "--run", strategy, "--etf-cycle", result["cycle_id"], "--research-grant", grant)
        frozen = _validation(tmp_path, "freeze", *freeze, allowed=allowed)
        lock = frozen["environment_lock"]
        assert lock and len(lock) == 64
        assert frozen["parameters"]["window"] == 6
        assert frozen["strategy_code_identity"]["dependencies_hash"] != result["package"]["dependencies_hash"]
        assert _validation(tmp_path, "freeze", *freeze, "--compute-lock", lock, allowed=allowed) == frozen
        _validation(tmp_path, "freeze", *freeze, "--compute-lock", "e" * 64, allowed=allowed, code=2)
        candidates.append(frozen)

    expected = candidates[0]["scoring_sessions"]
    assert all(item["scoring_sessions"] == expected and item["cycle_id"] == candidates[0]["cycle_id"]
               for item in candidates)
    assert len({item["candidate_digest"] for item in candidates}) == 3
    pairs = []
    for n, candidate in enumerate((candidates[0], candidates[-1]), 1):
        pair = ("--candidate", candidate["candidate_digest"], "--authorization-id", f"selected-{n}")
        pairs.extend(pair)
        _validation(tmp_path, "authorize", *pair, "--confirm")
    result = _validation(tmp_path, "run", *pairs, "--acknowledge-overlap",
                         allowed=allowed | _partitions(tmp_path, acquisitions, expected))
    assert result["status"] == "completed" and result["candidate_count"] == 2
    assert [entry["use_number"] for entry in result["results"]] == [1, 2]
    assert result["results"][1]["warnings"][0]["dates"] == expected
    assert _validation(tmp_path, "run", *pairs) == result
    history = _validation(tmp_path, "history", "--candidate", candidates[0]["candidate_digest"])
    assert history["recorded_local_candidate_count"] == history["use_count"] == 2
