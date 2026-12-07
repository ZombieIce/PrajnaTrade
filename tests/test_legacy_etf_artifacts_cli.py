"""Verify public CLI compatibility using ETF artifacts from a historical checkout."""

import json
import os
import shutil
from functools import partial
from pathlib import Path

import pytest
from cli_helpers import cli, cli_env, ok, write_json
from test_formal_validation_cli import trending_snapshot, v2_round_input
from test_research_loop_cli import round_input, version_input
from test_shadow_cli import report_days, shadow_feed
from test_version_review_cli import observation_input


@pytest.mark.parametrize("formal", [False, True], ids=("discovery-replay", "formal-and-shadow"))
@pytest.mark.parametrize("carry", [False, True], ids=("strict-close", "carry-forward"))
def test_historical_etf_artifacts_continue_on_current_cli(tmp_path: Path, formal: bool, carry: bool) -> None:
    legacy_src = os.environ.get("PRAJNATRADE_TEST_LEGACY_ETF_SRC")
    if not legacy_src:
        pytest.skip("Set PRAJNATRADE_TEST_LEGACY_ETF_SRC to src/ from 2bd3dcf, bcf337f, or c5c0517.")
    old_cli = partial(cli, env=cli_env(PYTHONPATH=legacy_src), use_subprocess=True)
    new_cli = partial(cli, use_subprocess=True)

    project = ("--project", str(tmp_path / "project"))
    snapshots = ("--store", str(tmp_path / "snapshots"))
    store = ("--store", str(tmp_path / "trusted"))
    old = trending_snapshot(20)
    snapshot_input = write_json(tmp_path / "etf.json", old)
    snapshot_id = ok(old_cli("snapshot", "seal", *snapshots, "--input", str(snapshot_input)))["snapshot_id"]
    manifest_args = ("snapshot", "manifest", *snapshots, "--id", snapshot_id)
    old_manifest = ok(old_cli(*manifest_args))
    ok(old_cli("project", "init", *project))
    plugin_source = tmp_path / "legacy_etf.py"
    plugin_source.write_text(
        "def make(params):\n"
        "    def strategy(history, state):\n"
        + ("        return {'511260': 0.25, '159612': 0.25, 'CASH': 0.5}\n" if carry
           else "        return {'511260': 0.5, 'CASH': 0.5}\n") +
        "    return strategy\n",
        encoding="utf-8",
    )
    plugin_config = write_json(tmp_path / "plugins.json", {
        "plugins": [{"family": "legacy_etf", "entrypoint": f"{plugin_source}:make"}],
    })
    plugin_args = ("--plugin-config", str(plugin_config))
    registered = ok(old_cli("plugin", "register", *project, *plugin_args))["plugins"][0]
    split = (
        ("--discovery-split", "70/30", "--execution-rules", "actual-open-lot-v1")
        if formal else ()
    )
    campaign = ok(old_cli(
        "campaign", "create", *project, *snapshots, "--snapshot-id", snapshot_id,
        "--attempts", "4", "--max-seconds", "30", "--discovery-warmup-sessions", "3", *split,
        *(("--valuation-policy", "carry-forward-suspended-v1") if carry else ()),
        *(("--initial-cash", "100000") if carry else ()),
    ))
    campaign_args = ("--campaign-id", campaign["campaign_id"])
    round_config = write_json(tmp_path / "round.json", v2_round_input() if formal else round_input())
    opened = ok(old_cli(
        "round", "open", *project, *store, *campaign_args, "--direction-key", "legacy-etf",
        "--name", "legacy-etf", "--authorization-id", "synthetic-etf", "--input", str(round_config),
    ))
    round_args = ("--round-id", opened["round_id"])

    def experiment(runner, submission: str, variant: str) -> dict:
        request = write_json(tmp_path / f"{submission}.json", {
            "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": submission,
            "hypothesis": "Replay the pre-stock ETF strategy", "strategy": {"family": "legacy_etf"},
            "parameters": {"variant": variant},
        })
        return ok(runner("experiment", "submit", *project, "--input", str(request), agent=True))

    def lock(receipt: dict, submission: str) -> tuple[str, str]:
        request = write_json(tmp_path / f"version-{submission}.json", version_input(receipt["experiment_id"]))
        locked = ok(old_cli(
            "round", "submit", *project, *round_args, "--submission-id", submission, "--input", str(request),
            agent=True,
        ))
        assert locked["locked"]["strategy"]["plugin"]["plugin_id"] == registered["plugin_id"]
        return ("--version-id", locked["version_id"])

    def validate(runner, version_args: tuple[str, str]) -> dict:
        return ok(runner(
            "round", "validate", *project, *store, *round_args, *version_args,
            "--snapshot-store", snapshots[1],
        ))

    frozen = experiment(old_cli, "pre-stock", "recheck")
    version_args = lock(frozen, "recheck")
    before = validate(old_cli, version_args) if formal else None
    if before is not None:
        assert before["outcome"] == "passed"
        tracking_args = lock(experiment(old_cli, "pre-stock-tracking", "track"), "track")
        assert validate(old_cli, tracking_args)["outcome"] == "passed"
        sessions = ["2099-01-02", "2099-01-03", "2099-01-04"]
        if carry:
            sessions += ["2099-01-05", "2099-01-06"]
        calendar = write_json(tmp_path / "calendar.json", {
            "schema_version": 1, "data_kind": "synthetic", "source": "synthetic_calendar", "sessions": sessions,
        })
        decision = write_json(tmp_path / "approve.json", observation_input())
        release_id = ok(old_cli(
            "round", "review", *project, *store, *round_args, *tracking_args, "--decision", "approve",
            "--reviewer", "operator", "--reason", "Synthetic ETF tracking", "--calendar", str(calendar),
            "--input", str(decision),
        ))["tracking"]["release_id"]
        artifact = Path(store[1]) / "releases" / release_id / "artifact.json"
        old_artifact = artifact.read_bytes()
        assert json.loads(old_artifact)["candidate"]["strategy"]["plugin"]["plugin_id"] == registered["plugin_id"]
        ledger = tmp_path / "ledger"

        def update(runner, index: int, *, ledger_path: Path = ledger) -> None:
            payload = shadow_feed(sessions if carry else sessions[:index + 1])
            if carry and index == 4:
                for row in payload["raw_bars"]:
                    if row["date"] == sessions[4] and row["symbol"] in ("511260", "159612"):
                        row.update(trading_status="suspended", open=None, high=None, low=None, close=None, volume=None)
                for row in payload["derived"]:
                    if row["date"] == sessions[4] and row["symbol"] in ("511260", "159612"):
                        row["value"] = None
            feed = write_json(tmp_path / f"feed-{index}.json", payload)
            result = ok(runner(
                "shadow", "update", *store, "--ledger", str(ledger_path), "--data", str(feed),
                "--date", sessions[index], "--release-id", release_id, "--corrections-store",
                snapshots[1], *plugin_args,
            ))
            assert result["versions"][0]["status"] in (
                ("committed", "committed_with_anomalies") if carry else ("committed",)
            )

        update(old_cli, 0)
        if carry:
            for index in range(1, 4):
                update(old_cli, index)
        before_report = tmp_path / "before.json"
        result = ok(old_cli(
            "shadow", "report", "--ledger", str(ledger), "--version", release_id, "--output", str(before_report),
        ))
        assert result["integrity"]["verified"] is True
        old_days = json.loads(before_report.read_text(encoding="utf-8"))["days"]
        assert [d["date"] for d in old_days] == sessions[:4 if carry else 1]

    assert ok(new_cli(*manifest_args)) == old_manifest
    assert ok(new_cli("snapshot", "seal", *snapshots, "--input", str(snapshot_input)))["snapshot_id"] == snapshot_id
    rerun = experiment(new_cli, "current-replay", "recheck")
    assert rerun["fingerprints"] == frozen["fingerprints"]
    assert rerun["strategy"]["plugin"] == frozen["strategy"]["plugin"]
    assert rerun["discovery"] == frozen["discovery"]
    if before is None:
        replay = validate(new_cli, version_args)
        assert replay["checks"]["replay"]["ok"] is True
        print(f"ETF v1: snapshot={snapshot_id}; experiment={frozen['experiment_id']}")
        return

    original_receipt = Path(store[1]) / "research-loop-validations" / f"{before['validation_id']}.json"
    old_receipt = original_receipt.read_bytes()
    recheck = ok(new_cli(
        "round", "revalidate", *project, *store, *round_args, *version_args, "--snapshot-store",
        snapshots[1], "--reason", "Recheck the frozen ETF version on the compatible runtime",
    ))
    assert recheck["status"] == "revalidated"
    assert recheck["previous_validation_id"] == before["validation_id"]
    assert recheck["outcome"] == "passed"
    assert original_receipt.read_bytes() == old_receipt
    legacy_appended = None
    if carry:
        old_ledger = tmp_path / "legacy-appended"
        shutil.copytree(ledger, old_ledger)
        update(old_cli, 4, ledger_path=old_ledger)
        old_output = tmp_path / "legacy-appended.json"
        ok(old_cli("shadow", "report", "--ledger", str(old_ledger),
                   "--version", release_id, "--output", str(old_output)))
        legacy_appended = json.loads(old_output.read_bytes())["days"][-1]
    update(new_cli, 4 if carry else 1)
    days = report_days(ledger, release_id, tmp_path / "after.json")
    assert [d["date"] for d in days] == sessions[:5 if carry else 2]
    assert days[:len(old_days)] == old_days
    if carry:
        assert days[-1]["result"]["carried_forward_symbols"] == ["159612", "511260"]
        assert days[-1]["result"] == legacy_appended["result"]
        assert days[-1]["result_hash"] == legacy_appended["result_hash"]
    assert artifact.read_bytes() == old_artifact
    print(f"ETF v2: snapshot={snapshot_id}; validation={before['validation_id']}; release={release_id}")
