"""Offline replay of complete builds through the operator data and seal CLIs."""

import errno
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from cli_helpers import cli_env, ok, write_json
from cli_helpers import subprocess_cli as run
from test_issue127_data_golden_cli import OTHER, write_market_response


def _second_batch(path: Path, initial: dict, sessions: list[str], build_id: str) -> Path:
    response = write_json(path.parent / "other-dividend.json", {
        "symbol": OTHER, "event_id": "synthetic-cash-2", "stage": "implementation",
        "security_class": "A_share", "currency": "CNY", "amount_unit": "per_share", "amount": 0.2,
        "record_date": sessions[16], "ex_date": sessions[17], "pay_date": sessions[19],
    })
    return write_json(path, {
        **initial, "base_build_id": build_id,
        "evidence": [{
            "path": response.name, "kind": "dividend_announcement", "source": "synthetic:second-batch",
            "available_at": sessions[15] + "T10:00:00+08:00",
            "collected_at": "2024-07-02T10:00:00+08:00",
        }],
    })


def test_incremental_sync_replays_the_exact_archived_evidence(tmp_path: Path) -> None:
    first, sessions = write_market_response(tmp_path / "first")
    data_root = tmp_path / "data"
    data = ("--data-root", str(data_root))
    original = ok(run("data", "sync", *data, "--input", str(first)))["build_id"]
    before = ok(run("data", "verify", *data, "--build-id", original))
    first_input = json.loads(first.read_bytes())
    second = _second_batch(tmp_path / "second" / "input.json", first_input, sessions, original)
    for source in first.parent.iterdir():
        source.unlink()

    updated = ok(run("data", "sync", *data, "--input", str(second)))["build_id"]
    assert updated != original
    assert ok(run("data", "sync", *data, "--input", str(second)))["build_id"] == updated
    second_input = json.loads(second.read_bytes())
    rebased = write_json(second.parent / "rebase.json", {**second_input, "base_build_id": updated})
    assert ok(run("data", "sync", *data, "--input", str(rebased)))["build_id"] == updated
    different_pool = write_json(second.parent / "changed-pool.json", {
        **second_input, "stock_pool": {**first_input["stock_pool"], "version": "synthetic-changed"},
    })
    rejected = run("data", "sync", *data, "--input", str(different_pool))
    assert rejected.returncode == 2 and "keep the base build's stock pool" in rejected.stderr
    after = ok(run("data", "verify", *data))
    assert after["build_id"] == updated
    assert before["stock_pool"] == after["stock_pool"] == first_input["stock_pool"]
    assert before["rules"] == after["rules"]
    assert before["exporter_version"] == after["exporter_version"] == "snapshot-json-v1"
    assert len(after["evidence"]) == len(before["evidence"]) + 1
    assert all(item in after["evidence"] for item in before["evidence"])

    for manifest in before, after:
        for descriptor in manifest["tables"].values():
            table = data_root / descriptor["path"]
            assert hashlib.sha256(table.read_bytes()).hexdigest() == descriptor["sha256"]

    new_item, = (item for item in after["evidence"] if item not in before["evidence"])
    new_bytes = (second.parent / "other-dividend.json").read_bytes()
    assert new_item["sha256"] == hashlib.sha256(new_bytes).hexdigest()
    assert (data_root / new_item["archive_path"]).read_bytes() == new_bytes

    for build_id, count in ((original, 1), (updated, 2)):
        output = tmp_path / f"{count}.json"
        ok(run("data", "export-snapshot", *data, "--build-id", build_id, "--output", str(output)))
        snapshot = json.loads(output.read_bytes())
        assert len(snapshot["dividend_facts"]) == count
        if build_id == updated:
            fact, = (row for row in snapshot["dividend_facts"] if row["symbol"] == OTHER)
            assert fact["evidence_ids"] == [new_item["id"]]
    assert ok(run("data", "verify", *data, "--build-id", original)) == before

def test_interrupted_publish_and_failed_retry_keep_the_previous_build_current(tmp_path: Path) -> None:
    first, sessions = write_market_response(tmp_path / "first")
    data_root = tmp_path / "data"
    data = ("--data-root", str(data_root))
    failpoint = cli_env(PRAJNATRADE_TEST_FAILPOINT="data_before_publish")
    bootstrap = ("data", "sync", *data, "--input", str(first))
    interrupted_bootstrap = run(*bootstrap, env=failpoint)
    assert interrupted_bootstrap.returncode == 2 and "data_before_publish" in interrupted_bootstrap.stderr
    no_current = run("data", "verify", *data)
    assert no_current.returncode == 2 and "No current data build" in no_current.stderr

    original = ok(run(*bootstrap))["build_id"]
    second = _second_batch(
        tmp_path / "second" / "input.json", json.loads(first.read_bytes()), sessions, original,
    )
    command = ("data", "sync", *data, "--input", str(second))
    interrupted = run(*command, env=failpoint)
    assert interrupted.returncode == 2
    assert "data_before_publish" in interrupted.stderr
    assert ok(run("data", "verify", *data))["build_id"] == original

    new_build, = (path for path in (data_root / "builds").iterdir() if path.name != original)
    ready = ok(run("data", "verify", *data, "--build-id", new_build.name))
    table = data_root / ready["tables"]["raw_bars"]["path"]
    table_bytes = table.read_bytes()
    table.write_bytes(b"corrupt Parquet")
    failed = run(*command)
    assert failed.returncode == 2 and "Hash mismatch for raw_bars table" in failed.stderr
    output = tmp_path / "partial.json"
    failed_export = run(
        "data", "export-snapshot", *data, "--build-id", new_build.name, "--output", str(output),
    )
    assert failed_export.returncode == 2 and "Hash mismatch for raw_bars table" in failed_export.stderr
    assert not output.exists()
    assert ok(run("data", "verify", *data))["build_id"] == original

    table.write_bytes(table_bytes)
    assert ok(run(*command))["build_id"] == new_build.name
    assert ok(run("data", "verify", *data)) == ready

    newest_evidence = next(item for item in ready["evidence"] if item["source"] == "synthetic:second-batch")
    (data_root / newest_evidence["archive_path"]).write_bytes(b"corrupt raw response")
    failed_verify = run("data", "verify", *data, "--build-id", new_build.name)
    assert failed_verify.returncode == 2 and "Hash mismatch for raw evidence" in failed_verify.stderr
    assert ok(run("data", "verify", *data, "--build-id", original))["build_id"] == original

def _wait_for_fifo_reader(path: Path) -> int:
    deadline = time.monotonic() + 20
    while True:
        try:
            return os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as error:
            if error.errno != errno.ENXIO or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def test_running_export_stays_pinned_when_current_changes(tmp_path: Path) -> None:
    first, sessions = write_market_response(tmp_path / "first")
    data_root = tmp_path / "data"
    data = ("--data-root", str(data_root))
    original = ok(run("data", "sync", *data, "--input", str(first)))["build_id"]
    old_output, running_output = tmp_path / "old.json", tmp_path / "running.json"
    export = ("data", "export-snapshot", *data)
    old_export = ok(run(*export, "--build-id", original, "--output", str(old_output)))

    second = _second_batch(
        tmp_path / "second" / "input.json", json.loads(first.read_bytes()), sessions, original,
    )

    # Pause the reader when it opens the already-pinned manifest at the filesystem boundary.
    manifest = data_root / "builds" / original / "manifest.json"
    preserved = manifest.rename(manifest.with_suffix(".saved"))
    manifest_bytes = preserved.read_bytes()
    os.mkfifo(manifest, 0o600)
    command = (sys.executable, "-m", "prajnatrade", *export, "--output", str(running_output))
    with subprocess.Popen(command, env=cli_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as reader:
        try:
            with os.fdopen(_wait_for_fifo_reader(manifest), "wb") as stream:
                # The reader keeps the FIFO open while the writer verifies the restored manifest.
                preserved.replace(manifest)
                updated = ok(run("data", "sync", *data, "--input", str(second)))["build_id"]
                assert updated != original
                assert ok(run("data", "verify", *data))["build_id"] == updated
                stream.write(manifest_bytes)
            stdout, stderr = reader.communicate(timeout=20)
            assert reader.returncode == 0, stderr
        finally:
            if preserved.exists():
                preserved.replace(manifest)
            if reader.poll() is None:
                reader.kill()
    assert json.loads(stdout) == old_export
    assert running_output.read_bytes() == old_output.read_bytes()

    snapshots = ("--store", str(tmp_path / "snapshots"))
    seal = (
        "snapshot", "seal", *snapshots, "--full-history",
        "--authorized-start", sessions[0], "--authorized-end", sessions[-1],
    )
    source = ok(run(*seal, "--authorization-id", "synthetic-source-130", "--input", str(old_output)))
    auth = ("--authorization-id", "synthetic-replay-130", "--source-snapshot-id", source["snapshot_id"])
    sealed = ok(run(*seal, *auth, "--input", str(old_output)))
    assert ok(run(*seal, *auth, "--input", str(running_output)))["snapshot_id"] == sealed["snapshot_id"]
    sealed_manifest = ok(run("snapshot", "manifest", *snapshots, "--id", sealed["snapshot_id"]))
    assert sealed_manifest["authorized_history"]["source"]["snapshot_id"] == source["snapshot_id"]
