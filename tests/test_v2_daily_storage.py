"""Private operator maintenance of the synthetic daily fixture, never real evidence."""

import hashlib

import pytest
from cli_helpers import assert_hex, data_report, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.mark.parametrize("case", [
    "daily", "legacy_receipt", "incomplete", "unbound", "wrong_type", "wrong_request", "wrong_plan", "wrong_grant",
])
def test_acquisition_reader_validates_metadata_before_payload(monkeypatch, tmp_path, case):
    from prajna_core.contracts.acquisition import AcquisitionIssue, AcquisitionRejected
    from prajna_core.contracts.schema import canonical_json, digest
    from prajna_core.data import market_objects as objects
    from prajna_core.data import market_versions as versions

    plan = {"asset": "stock"}
    grant = {"reference": "fixture"}
    request = digest({"plan": plan, "license": grant})
    metadata = {
        "scope": "market_data_version", "schema": "cn-daily-v1", "license": grant,
        "acquisition": {"plan": plan, "plan_id": digest(plan), "request_id": request},
    }
    if case == "wrong_type":
        metadata["schema"] = "cn-fields-v1"
    elif case == "wrong_request":
        metadata["acquisition"]["request_id"] = "b" * 64
    elif case == "wrong_plan":
        metadata["acquisition"]["plan_id"] = "c" * 64
    elif case == "wrong_grant":
        metadata["license"] = {"reference": "different-fixture"}

    # Keep the real private store and immutable metadata checks in the new module.
    version = digest(metadata)
    lake = objects.market_lake(tmp_path, create=True)
    key = objects.market_key("daily_versions", version)
    target = lake / key
    if case != "incomplete":
        target.parent.mkdir(parents=True, mode=0o700)
        target.write_bytes(canonical_json(metadata).encode("ascii"))

    calls = []
    original_lake, original_object, original_checked = versions.market_lake, versions._object, objects._checked

    def resolve_lake(root):
        calls.append(("lake", root))
        return original_lake(root)

    def locate_object(root, object_key):
        calls.append(("object", root, object_key))
        return original_object(root, object_key)

    def read_metadata(root, group, fingerprint):
        calls.append(("metadata", root, group, fingerprint))
        return original_checked(root, group, fingerprint)

    indexed = case not in ("legacy_receipt", "unbound")
    monkeypatch.setattr(versions, "acquisition_link", lambda *args: version if indexed else None)
    monkeypatch.setattr(versions, "_receipt_binding", lambda *args: version if case == "legacy_receipt" else None)
    monkeypatch.setattr(versions, "market_lake", resolve_lake)
    monkeypatch.setattr(versions, "_object", locate_object)
    monkeypatch.setattr(objects, "_checked", read_metadata)
    monkeypatch.setattr(versions, "_verify_payload", lambda root, manifest: calls.append(("payload", root, manifest)))

    existence = [("lake", tmp_path), ("object", lake, key)]
    read = [*existence, ("metadata", lake, "daily_versions", version)]
    if case in ("daily", "legacy_receipt"):
        assert versions.acquired_version(tmp_path, request)["version_id"] == version
        assert calls == [*read, ("payload", lake, metadata)]
    elif case == "unbound":
        assert versions.acquired_version(tmp_path, request) is None
        assert not calls
    elif case == "incomplete":
        with pytest.raises(AcquisitionRejected) as error:
            versions.acquired_version(tmp_path, request)
        assert error.value.issue == AcquisitionIssue.PUBLICATION_INCOMPLETE
        assert calls == existence
    else:
        reason = {
            "wrong_type": "Expected a daily market data version",
            "wrong_request": "Acquisition binding points to a different request",
            "wrong_plan": "Acquisition binding does not match its plan and grant",
            "wrong_grant": "Acquisition binding does not match its plan and grant",
        }[case]
        with pytest.raises(ValueError, match=f"^{reason}$") as error:
            versions.acquired_version(tmp_path, request)
        assert type(error.value) is ValueError
        assert calls == read


@pytest.fixture
def operator(tmp_path, capsys):
    def run(command, *args, code=0, workspace=tmp_path):
        return data_report(workspace, capsys, command, *args, code=code)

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


def test_field_versions_and_pack_receipts_survive_migration(operator, frozen, tmp_path):
    from prajna_core.data.market_versions import read_pack_receipt

    catalog = repo_root() / "examples/init-packs/synthetic.json"
    report = operator("init-packs", "--catalog", catalog)
    version = report["packs"]["universe"][0]["version_id"]
    migrated = tmp_path / "external"
    storage = operator("storage", "migrate", "--to", migrated)
    assert version in storage["version_inputs"]
    assert version in storage["receipt_versions"][report["receipt_id"]]
    assert operator("version", "--version", version, "--data-root", migrated)["schema"] == "cn-fields-v1"
    assert read_pack_receipt(migrated, report["receipt_id"])["packs"] == report["packs"]


def _object(directory, fingerprint):
    original, = (p for p in directory.rglob("*") if p.is_file()
                 and hashlib.sha256(p.read_bytes()).hexdigest() == fingerprint)
    return original


def test_only_duplicate_writer_scratch_is_reclaimable_never_unique_or_frozen(operator, tmp_path, frozen):
    version, stock, _ = frozen
    data = tmp_path / "PrajnaData"
    source = _object(data, version["package_sha256"])
    duplicate = source.with_name("tmp12ab34cd")
    duplicate.write_bytes(source.read_bytes())
    unique = source.with_name("tmp78xy90zw")
    unique.write_bytes(b"sole surviving evidence")
    legacy = data / "market_data" / "old-archive"
    legacy.mkdir()
    untouched = legacy / duplicate.name
    untouched.write_bytes(source.read_bytes())
    operator_read = operator("read-build", "--build", stock)
    before = operator("storage", "space")
    assert before["reclaimable_bytes"] == source.stat().st_size
    assert duplicate.exists()
    cleaned = operator("storage", "cleanup")
    assert cleaned["reclaimed_bytes"] == source.stat().st_size and not duplicate.exists()
    assert unique.read_bytes() == b"sole surviving evidence" and untouched.read_bytes() == source.read_bytes()
    assert operator("storage", "space")["snapshot_sha256"] == before["snapshot_sha256"]
    assert operator("storage", "cleanup")["reclaimed_bytes"] == 0
    assert operator("read-build", "--build", stock) == operator_read


@pytest.mark.parametrize("failure", ["wrong-digest", "missing-version", "replaced-source", "missing-build"])
def test_restore_requires_the_exact_complete_backup_before_publication(operator, tmp_path, frozen, failure):
    version, stock, _ = frozen
    backup = tmp_path / "archive"
    expected = operator("storage", "backup", "--to", backup)["snapshot_sha256"]
    if failure == "wrong-digest":
        expected = "0" * 64
    elif failure == "missing-version":
        _object(backup, version["version_id"]).unlink()
    elif failure == "missing-build":
        _object(backup, stock).unlink()
    else:
        _object(backup, version["package_sha256"]).write_bytes(b"corrupted")
    destination = tmp_path / "restore"
    result = operator("storage", "restore", "--data-root", destination,
                      "--from", backup, "--sha256", expected, code=2)
    assert result["status"] == "error" and not destination.exists()
    assert operator("read-build", "--build", stock)["rows"]["daily"][0]["open"] == "11.01"


@pytest.mark.parametrize("failure", ["symlink", "overlap", "git", "occupied", "unavailable", "metadata", "dotdot"])
def test_unsafe_or_unavailable_destination_cannot_change_original(operator, tmp_path, frozen, failure):
    before = operator("storage", "space")
    existing = tmp_path / "existing"
    existing.mkdir()
    sentinel = existing / "sentinel"
    sentinel.write_bytes(b"leave me alone")
    destination = tmp_path / "external"
    if failure == "symlink":
        destination.symlink_to(existing)
        destination /= "nested"
    elif failure == "overlap":
        destination = tmp_path / "PrajnaData" / "copy"
    elif failure == "git":
        (existing / ".git").mkdir()
        destination = existing / "copy"
    elif failure == "occupied":
        destination = existing
    elif failure == "unavailable":
        destination /= "offline"
    elif failure == "metadata":
        destination = tmp_path / ".prajna"
    else:
        destination = existing / ".." / "copy"
    assert operator("storage", "migrate", "--to", destination, code=2)["status"] == "error"
    assert operator("storage", "space") == before
    assert sentinel.read_bytes() == b"leave me alone"
    assert not (destination / "market_data").exists()


@pytest.mark.parametrize("failure", ["symlink", "hardlink", "missing"])
def test_cleanup_checks_all_references_before_removing_even_one_duplicate(operator, tmp_path, frozen, failure):
    version, _, _ = frozen
    root = tmp_path / "PrajnaData"
    source = _object(root, version["package_sha256"])
    duplicate = source.with_name("tmp01abcd23")
    duplicate.write_bytes(source.read_bytes())
    damaged = _object(root, version["version_id"])
    replacement = tmp_path / "detached"
    damaged.rename(replacement)
    if failure == "symlink":
        damaged.symlink_to(replacement)
    elif failure == "hardlink":
        damaged.hardlink_to(replacement)
    operator("storage", "cleanup", code=2)
    assert duplicate.read_bytes() == source.read_bytes()
    assert hashlib.sha256(replacement.read_bytes()).hexdigest() == version["version_id"]


def test_a_writer_like_name_in_an_unmanaged_folder_is_not_a_disposable_cache(operator, tmp_path, frozen):
    version, _, _ = frozen
    data = tmp_path / "PrajnaData"
    source = _object(data, version["package_sha256"])
    custom = data / "market_data" / "daily_personal" / version["package_sha256"][:2]
    custom.mkdir(parents=True)
    for name in ("tmp01234567", version["package_sha256"]):
        (custom / name).write_bytes(source.read_bytes())
    assert operator("storage", "cleanup")["reclaimed_bytes"] == 0
    assert (custom / "tmp01234567").read_bytes() == source.read_bytes()


def test_unique_opaque_receipt_and_isolated_copy_never_disappear(operator, tmp_path, frozen):
    from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt

    version, _, _ = frozen
    root = tmp_path / "PrajnaData"
    receipt = {"scope": "pack_update", "data_kind": "synthetic", "base": version["version_id"],
               "status": "partial", "reason": "missing_sessions"}
    identity = archive_pack_receipt(root, receipt)
    external = tmp_path / "external"
    report = operator("storage", "backup", "--to", external)
    assert report["receipt_versions"][identity] == [version["version_id"]]
    assert read_pack_receipt(external, identity) == receipt


def test_ambiguous_cleanup_root_cannot_resolve_to_the_last_flag(tmp_path, frozen):
    run = module_cli("prajna_core.data", "storage", "cleanup", "--workspace", tmp_path / "other",
                     "--workspace", tmp_path, cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 2 and "only once" in run.stderr and not run.stdout


def test_two_frozen_cycles_share_a_protected_projection_across_restore(operator, tmp_path, frozen):
    _, stock, _ = frozen
    original = operator("cycle-daily", "--name", "pilot", "--build", stock)
    second = operator("cycle-daily", "--name", "repeat", "--build", stock)
    projection = original["dev_snapshot_id"]
    assert projection == second["dev_snapshot_id"]
    read = ["--name", "pilot", "--cycle", original["cycle_id"]]
    visible = operator("project-daily", *read)
    backup = tmp_path / "frozen"
    snap = operator("storage", "backup", "--to", backup)
    for cycle in [original, second]:
        assert snap["cycle_inputs"][cycle["cycle_id"]] == {"build": stock, "projection": projection}
    target = tmp_path / "restored"
    operator("storage", "restore", "--from", backup, "--sha256", snap["snapshot_sha256"], "--data-root", target)
    operator("storage", "cleanup", "--data-root", target)
    assert operator("cycle-daily", "--name", "repeat", "--build", stock, "--data-root", target) == second
    assert operator("project-daily", *read, "--data-root", target) == visible
    _object(target, projection).unlink()
    assert "Missing" in operator("storage", "space", "--data-root", target, code=2)["error"]


def test_cycle_storage_only_moves_validated_index_records(operator, tmp_path, frozen):
    _, stock, _ = frozen
    cycle = operator("cycle-daily", "--name", "pilot", "--build", stock)
    start = operator("storage", "space")
    source = tmp_path / "PrajnaData"
    note = "market_data/daily_cycles/unmanaged.note"
    (source / note).write_text("not market evidence")
    backup = tmp_path / "archive"
    migrated = tmp_path / "external"
    restored = tmp_path / "restored"
    saved = operator("storage", "backup", "--to", backup)
    assert saved["snapshot_sha256"] == start["snapshot_sha256"] and not (backup / note).exists()
    operator("storage", "migrate", "--to", migrated)
    (backup / note).write_text("not in snapshot")
    operator("storage", "restore", "--from", backup, "--sha256", saved["snapshot_sha256"], "--data-root", restored)
    for target in (migrated, restored):
        assert not (target / note).exists()
        assert operator("cycle-daily", "--name", "pilot", "--build", stock, "--data-root", target) == cycle
    assert (source / note).read_text() == "not market evidence"
    record, = (source / note).parent.glob("*.json")
    record.write_text("{}")
    assert operator("storage", "backup", "--to", tmp_path / "bad", code=2)["status"] == "error"
    assert not (tmp_path / "bad").exists()


def test_backup_reserves_planned_strategy_root_but_permits_nested_siblings(operator, tmp_path, frozen):
    directory = tmp_path / "external"
    directory.mkdir()
    args = ("storage", "backup", "--strategies-root", directory / "strategies", "--to")
    assert operator(*args, directory / "STRATEGIES", code=2)["status"] == "error"
    assert not list(directory.iterdir())
    report = operator(*args, directory / "strategies-backup")
    assert report["snapshot_sha256"] == operator("storage", "space")["snapshot_sha256"]
