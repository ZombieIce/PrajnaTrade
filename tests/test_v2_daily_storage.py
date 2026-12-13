"""Private operator maintenance of the synthetic daily fixture, never real evidence."""

import hashlib
import json

import pytest
from cli_helpers import assert_hex, module_cli, offline_env, repo_root

from prajna_core.data.cli import main


@pytest.fixture
def operator(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("PRAJNA_DATA_DIR", raising=False)
    monkeypatch.delenv("PRAJNA_STRATEGIES_DIR", raising=False)

    def run(command, *args, code=0, workspace=tmp_path):
        assert main([command, "--workspace", str(workspace), *map(str, args)]) == code
        return json.loads(capsys.readouterr().out)

    return run


@pytest.fixture
def frozen(operator):
    source = repo_root() / "examples/daily-synthetic.json"
    version = operator("import-daily", "--file", source, "--sha256", hashlib.sha256(source.read_bytes()).hexdigest())

    def build(symbol, field):
        return operator("build-daily", "--version", version["version_id"], "--symbols", symbol, "--fields", field,
                        "--start", "2026-11-25", "--end", "2026-11-27",
                        "--as-of", "2026-11-27T16:00:00+08:00")["build_id"]

    return version, build("000066", "open"), build("513300", "etf_close")


def test_operator_can_trace_both_frozen_builds_to_one_physical_version(tmp_path, operator, frozen):
    version, stock, etf = frozen
    report = operator("storage", "space")
    assert report["data_kind"] == "synthetic"
    assert_hex(report["snapshot_sha256"])
    assert report["protected_bytes"] == sum(
        file.stat().st_size for file in (tmp_path / "PrajnaData").rglob("*") if file.is_file()
    )
    assert report["reclaimable_bytes"] == 0
    assert report["build_versions"] == {stock: version["version_id"], etf: version["version_id"]}
    refs = report["version_inputs"][version["version_id"]]
    assert refs["source"] == version["package_sha256"]
    assert len(refs["partitions"]) == 6
    denied = module_cli("prajna_core.discovery", "storage", "space", "--workspace", tmp_path,
                        cwd=tmp_path, env=offline_env(tmp_path))
    assert denied.returncode == 2 and stock not in denied.stderr + denied.stdout


def test_separate_backup_restore_and_external_migration_keep_frozen_results(tmp_path, operator, frozen):
    version, stock, _ = frozen
    original = operator("read-build", "--build", stock)
    assert original["rows"]["daily"][0]["open"] == "11.01"
    before = operator("storage", "space")
    backup = tmp_path / "backup"
    snapshot = operator("storage", "backup", "--to", backup)
    assert snapshot["snapshot_sha256"] == before["snapshot_sha256"]
    external = tmp_path / "external"
    operator("storage", "migrate", "--to", external)
    assert operator("read-build", "--data-root", external, "--build", stock) == original
    assert operator("version", "--data-root", external, "--version", version["version_id"]) == version
    assert operator("storage", "space") == before
    # The backup alone must suffice, not a fallback to the original tree.
    (tmp_path / "PrajnaData").rename(tmp_path / "disconnected")
    restored = operator("storage", "restore", "--from", backup, "--sha256", snapshot["snapshot_sha256"])
    assert restored["snapshot_sha256"] == before["snapshot_sha256"]
    assert operator("storage", "space") == before
    assert operator("read-build", "--build", stock) == original
