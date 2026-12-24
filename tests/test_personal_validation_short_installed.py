"""Personal Validation rehearsal on the actual installed named ETF operator.

No historical installation proof or extra Development replay is needed. The
fixture is wholly invented; the audit blocks unadmitted partition opens and
native strategy isolation is still required.
"""

import json
import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from time import monotonic

import pytest
from acceptance_personal_thirteen_installed import (
    freeze_named_fixture,
    named_fixture_workspace,  # noqa: F401
    opening_allowlist,
    output_metadata,
)
from cli_helpers import observed_run
from test_v2_etf_portfolio import DAYS, FUNDS, ZERO_COST, cell, conversion, halt, projection
from test_v2_observed_discovery import MACOS
from test_workspace_setup import platform as platform

from prajna_core.contracts.schema import digest
from prajna_core.display import daily_display

_ACCOUNTS = ("candidate", "benchmark", "buy_hold")
_SAME_ENGINE = r"""
import json,sys
from prajna_core.data.etf_portfolio import run_portfolio,run_validation_portfolio
from prajna_core.registry.portfolio import preview_portfolio_package
from prajna_core.contracts.schema import digest
request=json.load(sys.stdin)
source=request["projection"]
package=preview_portfolio_package("conversion",request["symbols"])
args={"options":request["options"],"score_start":request["scoring"][0],"checkpoint":lambda:None,"include_cash":True}
old=run_portfolio(source,package,None,**args)
held={**source,"scope":"native_etf_validation_projection_v1","purpose":"historical_validation"}
new=run_validation_portfolio(held,package,None,**args)
assert old["scope"]=="development" and new["scope"]=="validation"
for role in ("candidate","benchmark","buy_hold"):
    assert old[role]==new[role]
    ledger=new[role]
    assert [row["date"] for row in ledger["equity_curve"]]==request["scoring"]
    assert ledger["equity_curve"][0]["cash"]==request["options"]["initial_cash"]
    assert not any(ledger["equity_curve"][0]["shares"].values())
    assert ledger["equity_curve"][2]["shares"][request["symbols"][0]]==20000
    assert ledger["equity_curve"][2]["nav"]==ledger["equity_curve"][1]["nav"]
    assert not any(fill["date"]==request["scoring"][2] for fill in ledger["fills"])
try:
    run_portfolio(held,package,None,**args)
except ValueError:
    pass
else:
    raise AssertionError("ordinary Discovery accepted Validation purpose")
print(json.dumps({"status":"completed","scope":"synthetic_same_input_engine_only","scoring":request["scoring"],
                  "three_ledgers":{role:digest(old[role]) for role in ("candidate","benchmark","buy_hold")}},
                 sort_keys=True))
"""


def same_installed_engine(workspace):
    """Same inputs and costs; two tiny actual isolated replays, no market store."""
    # See test_named_etf_validation_accounting: this is the original split/halt
    # regression, now executed using the same physical installed interpreter.
    days = ["2026-01-27", *DAYS[:4]]
    data = projection(days=days, warmup=1)
    symbol = FUNDS[0]
    data["share_events"] = [conversion(symbol, DAYS, ratio="2", rounding="floor")]
    halt(data, symbol, DAYS[2])
    for field in ("etf_open", "etf_close"):
        cell(data, symbol, DAYS[3], field)["value"] = "5"
    request = {
        "projection": data,
        "symbols": list(FUNDS),
        "scoring": DAYS[:4],
        "options": {**ZERO_COST, "initial_cash": 400_000},
    }
    # Do not carry the source checkout, operator audit hooks or a user's
    # environment into the independent installed calculator.
    environment = {k: v for k, v in os.environ.items() if k in {"PATH", "TMPDIR", "LANG"}}
    environment.update(HOME=str(workspace.parent), UV_OFFLINE="1", UV_NO_INDEX="1")
    result = observed_run(
        [workspace / ".venv/bin/python", "-I", "-B", "-c", _SAME_ENGINE],
        cwd=workspace,
        env=environment,
        input=json.dumps(request),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout or result.stderr
    evidence = json.loads(result.stdout)
    assert evidence["status"] == "completed" and evidence["scoring"] == DAYS[:4]
    assert set(evidence["three_ledgers"]) == set(_ACCOUNTS)
    return evidence


def _old_pair(workspace, trial):
    binding = {
        "dataset_id": trial["dataset_id"],
        "cycle_id": trial["cycle_id"],
        "frozen_id": trial["frozen_id"],
        "snapshot": trial["dev_snapshot_id"],
    }
    directory = (
        workspace / ".prajna/etf-personal-dataset-reports" / digest(binding) / trial["run_name"]
    )
    pair = {
        name: sha256((directory / name).read_bytes()).hexdigest()
        for name in ("authority.json", "comparison.json")
    }
    assert (
        json.loads((directory / "authority.json").read_bytes())["checksum"]
        == pair["comparison.json"]
    )
    return pair


def _assert_unrecorded(console, candidate):
    history = console("prajna-validation", "history", "--candidate", candidate, allowed=set())
    assert history["use_count"] is None
    assert history["use_history"] == {"status": "unknown", "known_record_count": 0}
    assert history["uses"] == []


def _assert_one_record(console, candidate, authorization):
    history = console("prajna-validation", "history", "--candidate", candidate, allowed=set())
    assert history["use_count"] is None
    assert history["use_history"] == {"status": "unknown", "known_record_count": 1}
    assert len(history["uses"]) == 1
    only = history["uses"][0]
    assert only["authorization_id"] == authorization
    assert [event["state"] for event in only["attempt_events"]] == ["started", "completed"]
    return only


def exercise_installed_personal_validation(
    workspace, console, *, shadow_bridge=None, record_stage=None
):
    """Complete one short fresh independent synthetic installed rehearsal."""
    started = monotonic()
    record_stage = record_stage or (lambda name, record: None)
    assert not (workspace / ".prajna/etf-datasets/origin.json").exists()
    assert not (workspace / ".prajna/etf-personal-dataset-reports").exists()
    preflight = console("prajna-setup", "verify", "--require-isolation")
    assert preflight["status"] == "ready" and preflight["discovery_ready"] is True
    assert preflight["checks"]["isolation"]["status"] == "passed"
    equivalent = same_installed_engine(workspace)
    record_stage("same_engine", equivalent)

    selector, frozen, warm, development, reserved, allowed = freeze_named_fixture(
        workspace, console
    )
    assert len(warm) == 6 and len(development) == 14 and len(reserved) == 5
    weights = dict.fromkeys(frozen["symbols"], 0.0)
    for symbol in frozen["symbols"][:5]:
        weights[symbol] = 0.2
    weights["CASH"] = 0.0
    params = {"frequency": "monthly", "weights": weights}
    trial_args = (
        *selector,
        "--strategy",
        "allocation",
        "--template",
        "fixed",
        "--parameters",
        json.dumps(params, sort_keys=True),
    )
    plan = console("prajna-discovery", "etf", "preview", *trial_args, allowed=set())
    assert plan["development"] == list(development) and plan["warmup"] == list(warm)
    trial = console(
        "prajna-discovery",
        "etf",
        "run",
        *trial_args,
        "--preview-id",
        plan["preview_id"],
        "--run",
        "original",
        allowed=allowed,
    )
    assert trial["status"] == "completed" and trial["data_kind"] == "synthetic"
    assert trial["scope"] == "development" and "validation_execution_proof" not in trial
    assert trial["parameters"]["weights"] == weights
    assert trial["benchmark_members"] == sorted(frozen["symbols"])
    old = _old_pair(workspace, trial)
    original_identity = trial["research_identity"]
    record_stage(
        "original_development",
        {
            "status": "completed",
            "research_identity": original_identity,
            "sealed_pair": old,
            "development_count": len(development),
            "original_execution_proof_present": False,
        },
    )
    assert all(
        [row["date"] for row in trial[key]["equity_curve"]] == list(development)
        for key in _ACCOUNTS
    )

    # No fallback: this candidate deliberately uses the retained daily source
    # partitions, not a member file. The existing audit rejects any body outside
    # the exact permit and this additional audit rejects compact-member bodies.
    with (workspace.parent / "operator-audit/sitecustomize.py").open("a") as audit:
        audit.write(
            "\ndef forbid_member(event,args):\n"
            "    if event == 'open' and isinstance(args[0], (str, bytes)):\n"
            "        if 'etf_members' in Path(os.fsdecode(args[0])).parts: os._exit(88)\n"
            "sys.addaudithook(forbid_member)\n"
        )

    # Original Discovery is still forbidden to preview an overlapping window.
    blocked = console(
        "prajna-discovery",
        "etf",
        "preview",
        *selector,
        "--strategy",
        "allocation",
        "--score-start",
        reserved[0],
        "--score-end",
        reserved[-1],
        expect=2,
        allowed=set(),
    )
    assert blocked["status"] == "blocked"
    before = output_metadata(workspace)
    strict = console(
        "prajna-validation", "inspect", *selector, "--run", "original", expect=3, allowed=set()
    )
    assert strict["status"] == "requires_discovery_rerun"
    assert strict["reason"] == "missing_contemporaneous_execution_proof"
    assert output_metadata(workspace) == before
    personal = (*selector, "--run", "original", "--personal-validation")
    inspected = console("prajna-validation", "inspect", *personal, allowed=set())
    assert inspected["status"] == "ready_to_freeze"
    assert inspected["research_identity"] == original_identity
    assert inspected["validation_sessions"] == len(reserved)
    assert output_metadata(workspace) == before
    candidate = console("prajna-validation", "freeze", *personal, allowed=set())
    assert (
        candidate["status"] == "frozen"
        and candidate["candidate_digest"] == inspected["candidate_digest"]
    )
    assert candidate["scoring_sessions"] == list(reserved)
    assert candidate["parameters"] == trial["parameters"]
    assert candidate["cost_rules"] == trial["options"]
    assert candidate["strategy_code_identity"] == trial["package"]
    assert candidate["execution_rules"]["validation_mode"] == "personal_validation"
    assert candidate["execution_rules"]["benchmark_members"] == trial["benchmark_members"]
    identity = candidate["candidate_digest"]
    assert console("prajna-validation", "freeze", *personal, allowed=set()) == candidate
    assert _old_pair(workspace, trial) == old
    _assert_unrecorded(console, identity)
    record_stage(
        "personal_candidate_frozen",
        {
            "status": "frozen",
            "candidate_digest": identity,
            "old_research_identity": original_identity,
            "scoring_count": len(reserved),
            "use_history": "unknown",
            "known_use_records": 0,
        },
    )

    authorization = "synthetic-personal-one"
    run = ("--candidate", identity, "--authorization-id", authorization)
    # No current authorization and wrong confirmation/mode/identity must not
    # open even one protected body or create a use.
    assert console("prajna-validation", "run", *run, expect=2, allowed=set())["status"] == "error"
    expiry = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
    auth_args = ("--approved-by", "Synthetic fixture operator", "--expires-at", expiry)
    assert (
        console(
            "prajna-validation",
            "authorize",
            *run,
            *auth_args,
            "--personal-validation",
            "--acknowledge-unknown",
            expect=2,
            allowed=set(),
        )["status"]
        == "error"
    )
    assert (
        console(
            "prajna-validation",
            "authorize",
            *run,
            *auth_args,
            "--personal-validation",
            "--confirm",
            expect=2,
            allowed=set(),
        )["status"]
        == "error"
    )
    assert (
        console(
            "prajna-validation",
            "authorize",
            *run,
            *auth_args,
            "--confirm",
            "--acknowledge-unknown",
            expect=2,
            allowed=set(),
        )["status"]
        == "error"
    )
    grant = console(
        "prajna-validation",
        "authorize",
        *run,
        *auth_args,
        "--confirm",
        "--acknowledge-unknown",
        "--personal-validation",
        allowed=set(),
    )
    assert grant["status"] == "authorized" and grant["data_kind"] == "synthetic"
    record_stage(
        "personal_authorized",
        {
            "status": "authorized_synthetic_only",
            "candidate_digest": identity,
            "authorization_id": authorization,
            "expires_at": expiry,
        },
    )
    assert (
        console(
            "prajna-validation",
            "run",
            "--candidate",
            "0" * 64,
            "--authorization-id",
            authorization,
            expect=2,
            allowed=set(),
        )["status"]
        == "error"
    )
    _assert_unrecorded(console, identity)

    compute_warm = development[-len(warm) :]
    permitted = opening_allowlist(
        workspace / "PrajnaData",
        frozen["source_version_id"],
        visible=(*compute_warm, *reserved),
        reserved=(*warm, *development[: -len(warm)]),
    )
    validation = console("prajna-validation", "run", *run, allowed=permitted, timeout=180)
    assert validation["status"] == "completed" and validation["scope"] == "validation"
    assert validation["data_kind"] == "synthetic"
    assert validation["assessment_kind"] == "personal_historical_validation"
    assert validation["independence_verified"] is False
    assert validation["history_status"] == "unknown"
    assert (
        validation["formal_validation_eligible"] is False and validation["shadow_eligible"] is False
    )
    assert validation["scoring_sessions"] == list(reserved)
    assert validation["warmup_sessions"]["bars"] == list(compute_warm)
    assert validation["benchmark_members"] == trial["benchmark_members"]
    for role in _ACCOUNTS:
        ledger = validation[role]
        assert ledger["metrics"]["complete_interval"] and ledger["settled"]
        assert [row["date"] for row in ledger["equity_curve"]] == list(reserved)
        assert ledger["equity_curve"][0]["cash"] == trial["options"]["initial_cash"]
        assert not any(ledger["equity_curve"][0]["shares"].values())
        assert ledger["signals"][0]["decision_date"] == reserved[0]
        assert ledger["signals"][0]["execution_date"] == reserved[1]
        assert min(row["date"] for row in ledger["fills"]) == reserved[1]
        assert all(row["date"] in reserved for row in ledger["fills"] + ledger["order_attempts"])
    assert validation["candidate"]["variant"] == "allocation"
    assert validation["benchmark"]["variant"] == "monthly_equal_weight"
    assert validation["buy_hold"]["variant"] == "buy_and_hold"
    receipt = validation["validation_receipt_id"]
    _assert_one_record(console, identity, authorization)
    # Cached repeat and read-only report are not a second consumption.
    assert console("prajna-validation", "run", *run, allowed=set()) == validation
    assert console(
        "prajna-validation", "report", "--receipt", receipt, allowed=set()
    ) == daily_display(validation)
    _assert_one_record(console, identity, authorization)
    assert _old_pair(workspace, trial) == old

    # A personal research result is not strict admission or implied Shadow.
    strict_admit = console(
        "prajna-validation",
        "admit",
        "--candidate",
        identity,
        "--receipt",
        receipt,
        "--admission-id",
        "not-strict",
        "--approved-by",
        "Synthetic fixture operator",
        "--confirm",
        expect=2,
        allowed=set(),
    )
    assert strict_admit["status"] == "error"
    base_evidence = {
        "scope": "synthetic_personal_validation_installed_acceptance",
        "status": "validation_computation_and_replay_pass",
        "original_identity": original_identity,
        "original_pair": old,
        "same_input_three_ledgers": equivalent["three_ledgers"],
        "candidate_digest": identity,
        "receipt": receipt,
        "warmup_count": len(compute_warm),
        "validation_count": len(reserved),
        "validation_three_ledgers": {key: digest(validation[key]) for key in _ACCOUNTS},
        "known_use_records": 1,
        "independence_verified": False,
        "formal_validation_eligible": False,
        "shadow_eligible": False,
        "wall_seconds_through_validation": monotonic() - started,
    }
    # Distinct evidence before optional liaison. Never turn a Shadow failure
    # into an assertion that no actual Validation calculation took place.
    record_stage("validation_base", base_evidence)
    shadow_evidence = {"status": "not_requested"}
    if shadow_bridge is not None:
        start_shadow = monotonic()
        released = None
        revoke_attempted = False
        shadow_step = "manual_admission"
        try:
            first_day, after_revoke = shadow_bridge
            assert (
                console(
                    "prajna-shadow",
                    "inspect-release",
                    "--release",
                    identity,
                    "--candidate",
                    identity,
                    "--mode",
                    "replay",
                    expect=2,
                    allowed=set(),
                )["status"]
                == "error"
            )
            released = console(
                "prajna-validation",
                "admit",
                "--candidate",
                identity,
                "--receipt",
                receipt,
                "--admission-id",
                "synthetic-personal-manual-admission",
                "--approved-by",
                "Synthetic fixture human operator",
                "--personal-validation",
                "--confirm",
                allowed=set(),
            )
            assert released["data_kind"] == "synthetic"
            assert (
                released["candidate_digest"] == identity
                and released["validation_receipt_id"] == receipt
            )
            assert (
                console(
                    "prajna-validation",
                    "release",
                    "--release",
                    released["release_id"],
                    "--personal-validation",
                    allowed=set(),
                )
                == released
            )
            record_stage(
                "synthetic_personal_admission",
                {
                    "status": "approved_synthetic_only",
                    "release_id": released["release_id"],
                    "candidate_digest": identity,
                    "receipt": receipt,
                    "admission_id": "synthetic-personal-manual-admission",
                },
            )
            shadow_step = "independent_account_first_day"
            account, grant = first_day(workspace, console, released)
            _assert_one_record(console, identity, authorization)
            record_stage(
                "synthetic_shadow_first_day",
                {
                    "status": "replay_one_day_pass",
                    "release_id": released["release_id"],
                    "account_selector": list(account),
                    "independent_data_grant": list(grant),
                    "actual_forward": False,
                    "known_validation_records": 1,
                    "wall_seconds": monotonic() - start_shadow,
                },
            )
            shadow_step = "release_revocation"
            revoke_attempted = True
            assert (
                console(
                    "prajna-validation",
                    "revoke-release",
                    "--release",
                    released["release_id"],
                    allowed=set(),
                )["status"]
                == "revoked"
            )
            after_revoke(console, account, grant)
            for flags in ((), ("--personal-validation",)):
                assert (
                    console(
                        "prajna-validation",
                        "release",
                        "--release",
                        released["release_id"],
                        *flags,
                        expect=2,
                        allowed=set(),
                    )["status"]
                    == "error"
                )
            _assert_one_record(console, identity, authorization)
            shadow_evidence = {
                "status": "synthetic_first_day_and_revocation_pass",
                "release_id": released["release_id"],
                "actual_forward": False,
                "known_validation_records": 1,
                "wall_seconds": monotonic() - start_shadow,
            }
        except Exception as error:
            # No retry and no new calculation. The separate V base evidence
            # remains sealed by the external operator even if the liaison fails.
            shadow_evidence = {
                "status": "failed",
                "stage": shadow_step,
                "error_class": type(error).__name__,
                "wall_seconds": monotonic() - start_shadow,
            }
            if released is not None:
                shadow_evidence["release_id"] = released["release_id"]
                # Safe teardown only; do not retry an already attempted
                # revocation or any failed replay/first-day calculation.
                if not revoke_attempted:
                    try:
                        revoke_attempted = True
                        revoked = console(
                            "prajna-validation",
                            "revoke-release",
                            "--release",
                            released["release_id"],
                            allowed=set(),
                        )
                        shadow_evidence["release_revoked_after_failure"] = (
                            revoked["status"] == "revoked"
                        )
                    except Exception:
                        shadow_evidence["release_revoked_after_failure"] = False
            record_stage("synthetic_shadow_failure", shadow_evidence)
        else:
            record_stage("synthetic_shadow_revocation", shadow_evidence)
    # Test a revoked unused approval and an independently live but withdrawn
    # source, without running another calculation or reading any body.
    revoked = "synthetic-unused-revoked"
    pending = "synthetic-unused-withdrawn"
    for token in (revoked, pending):
        assert (
            console(
                "prajna-validation",
                "authorize",
                "--candidate",
                identity,
                "--authorization-id",
                token,
                *auth_args,
                "--confirm",
                "--acknowledge-unknown",
                "--personal-validation",
                allowed=set(),
            )["status"]
            == "authorized"
        )
    assert (
        console(
            "prajna-validation",
            "revoke-authorization",
            "--authorization-id",
            revoked,
            allowed=set(),
        )["status"]
        == "revoked"
    )
    assert (
        console(
            "prajna-validation",
            "run",
            "--candidate",
            identity,
            "--authorization-id",
            revoked,
            "--acknowledge-overlap",
            expect=2,
            allowed=set(),
        )["status"]
        == "error"
    )
    assert (
        console(
            "prajna-data",
            "etf-dataset",
            "--name",
            "thirteen-rehearsal",
            "--source-version",
            frozen["source_version_id"],
            "--withdraw-source",
            allowed=set(),
        )["status"]
        == "completed"
    )
    assert (
        console(
            "prajna-validation",
            "run",
            "--candidate",
            identity,
            "--authorization-id",
            pending,
            "--acknowledge-overlap",
            expect=2,
            allowed=set(),
        )["status"]
        == "error"
    )
    assert console("prajna-validation", "run", *run, expect=2, allowed=set())["status"] == "error"
    assert (
        console("prajna-validation", "report", "--receipt", receipt, expect=2, allowed=set())[
            "status"
        ]
        == "error"
    )
    assert (
        console(
            "prajna-validation",
            "revoke-authorization",
            "--authorization-id",
            authorization,
            allowed=set(),
        )["status"]
        == "revoked"
    )
    assert _assert_one_record(console, identity, authorization)["authorization_revoked_at"]
    assert _old_pair(workspace, trial) == old
    evidence = {
        **base_evidence,
        "status": "completed",
        "shadow": shadow_evidence,
        "wall_seconds_total": monotonic() - started,
    }
    record_stage("validation_final", evidence)
    return evidence


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_personal_validation_short(named_fixture_workspace):  # noqa: F811
    workspace, console = named_fixture_workspace
    evidence = exercise_installed_personal_validation(workspace, console)
    assert evidence["status"] == "completed"
