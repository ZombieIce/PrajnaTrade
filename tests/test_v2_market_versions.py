"""Operator-only local package import; all input in this file is synthetic."""

import hashlib
import json

import pytest
from cli_helpers import assert_hex, data_report, module_cli, offline_env, repo_root

from prajna_core.data.cli import main

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

SAMPLE = repo_root() / "examples/daily-synthetic.json"


def _args(root, path=SAMPLE):
    return ["import-daily", "--workspace", str(root), "--file", str(path),
            "--sha256", hashlib.sha256(path.read_bytes()).hexdigest()]


def test_offline_publish_and_read_without_strategy_or_original_file(tmp_path):
    path = tmp_path / "daily.json"
    path.write_bytes(SAMPLE.read_bytes())
    env = offline_env(tmp_path)
    run = module_cli("prajna_core.data", *_args(tmp_path, path), env=env, cwd=tmp_path)
    assert run.returncode == 0, run.stderr or run.stdout
    result = json.loads(run.stdout)
    assert result["scope"] == "market_data_version" and result["data_kind"] == "synthetic"
    assert result["counts"] == {"calendar": 4, "securities": 2, "daily": 3, "status": 4}
    assert result["source"] == "prajna-synthetic-fixture"
    assert result["license"]["scope"] == "private_research_and_archive"
    assert result["units"]["etf_volume"] == "units"
    assert result["package_sha256"] == _args(tmp_path)[-1]
    assert_hex(result["version_id"])
    path.unlink()
    read = module_cli("prajna_core.data", "version", "--workspace", tmp_path, "--version",
                      result["version_id"], env=env, cwd=tmp_path)
    assert read.returncode == 0, read.stderr or read.stdout
    assert result == json.loads(read.stdout)
    assert not (tmp_path / "PrajnaStrategies").exists()
    from prajna_core.data.market_versions import read_market_version

    manifest, rows = read_market_version(tmp_path / "PrajnaData", result["version_id"])
    assert manifest["price_basis"] == "unadjusted"
    assert rows["calendar"][-2] == {"date": "2026-11-27", "open_exchanges": ["SSE", "SZSE"]}
    assert rows["securities"][0]["symbol"] == "000066"
    assert rows["daily"][1]["close"] == "1.001"
    assert rows["daily"][2]["volume"] == 0
    assert rows["status"][-1]["suspended"] is True


@pytest.mark.parametrize("location,bad,reason", [
    (("source",), " ", "source"),
    (("license", "reference"), None, "license"),
    (("license", "scope"), "display_only", "license"),
    (("price_basis",), "adjusted", "price_basis"),
    (("schema",), "another", "schema"),
    (("data_kind",), "live", "data_kind"),
    (("frequency",), "1m", "frequency"),
    (("timezone",), "UTC", "timezone"),
    (("units", "volume"), "lots", "units"),
    (("units", "etf_close"), "CNY/share", "units"),
    (("units", "turnover"), "%", "units"),
    (("calendar", "2026-11-25"), [], "listing"),
    (("securities", "000066", "board"), "growth", "board"),
    (("securities", "000066", "exchange"), "SSE", "main-board"),
    (("securities", "000066", "delisting"), "2026-11-26", "delisting"),
    (("daily", 1, "symbol"), "000066", "duplicate"),
    (("daily", 1, "close"), "1.002", "OHLC"),
    (("daily", 1, "open"), "0", "open"),
    (("daily", 1, "turnover"), "0.01", "turnover"),
    (("daily", 1, "volume"), True, "volume"),
    (("daily", 1, "amount"), "NaN", "amount"),
    (("daily", 1, "previous_close"), "1.00000000000000000000001", "previous_close"),
    (("daily", 1, "available_at"), "2026-11-25T09:00:00+08:00", "close"),
    (("daily", 2, "date"), "2026-11-28", "session"),
    (("daily", 2, "amount"), "1000.00", "amount"),
    (("daily",), [], "daily"),
    (("status", 0, "suspended"), True, "suspended"),
    (("status", 0, "st"), 1, "st"),
    (("status", 1, "st"), False, "st"),
    (("status", 1, "symbol"), "600083", "identity"),
    (("status", 1, "available_at"), "2026-11-29T09:00:00+08:00", "collected_at"),
    (("status",), [], "status"),
])
def test_bad_package_retains_specific_rejection(tmp_path, capsys, location, bad, reason):
    package = json.loads(SAMPLE.read_text())
    target = package
    for key in location[:-1]:
        target = target[key]
    target[location[-1]] = bad
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(package))
    assert main(_args(tmp_path, path)) == 2
    error = json.loads(capsys.readouterr().out)
    assert error["status"] == "error" and reason in error["error"]
    assert "version_id" not in error
    assert_hex(error["rejection_id"])
    from prajna_core.data.market_versions import read_import_rejection

    assert read_import_rejection(tmp_path / "PrajnaData", error["rejection_id"])["error"] == error["error"]


def test_malformed_and_mismatched_bytes_rejected_before_publication(tmp_path, capsys):
    path = tmp_path / "response"
    for raw, reason in [(b'{"a":1,"a":2}', "Duplicate"), (b"<html>", "Expecting value")]:
        path.write_bytes(raw)
        assert main(_args(tmp_path, path)) == 2
        report = json.loads(capsys.readouterr().out)
        assert reason in report["error"]
        assert_hex(report["rejection_id"])
    assert main([*_args(tmp_path)[:-1], "0" * 64]) == 2
    report = json.loads(capsys.readouterr().out)
    assert "SHA-256 mismatch" in report["error"]
    assert report["package_sha256"] == _args(tmp_path)[-1]


def test_interrupted_import_leaves_no_readable_new_version_and_retries_exactly(tmp_path, capsys):
    args = _args(tmp_path)
    assert main(args) == 0
    original = json.loads(capsys.readouterr().out)
    changed = tmp_path / "amended.json"
    changed.write_text(SAMPLE.read_text().replace('"11.01"', '"11.02"'))
    assert main(_args(tmp_path / "control", changed)) == 0
    revision = json.loads(capsys.readouterr().out)
    assert revision["version_id"] != original["version_id"]
    # Crash the real operator after one durable object, before it can commit this update.
    env = offline_env(tmp_path)
    with (tmp_path / "sitecustomize.py").open("a") as stream:
        stream.write(
            "n = 0\n"
            "def interrupt(event, args):\n"
            "    global n\n"
            "    if event == 'os.rename':\n"
            "        n += 1\n"
            "        if n == 2: os._exit(89)\n"
            "sys.addaudithook(interrupt)\n"
        )
    run = module_cli("prajna_core.data", *_args(tmp_path, changed), env=env, cwd=tmp_path)
    assert run.returncode == 89, run.stdout or run.stderr
    verify = ["version", "--workspace", str(tmp_path), "--version"]
    assert main([*verify, revision["version_id"]]) == 2
    assert "Missing" in json.loads(capsys.readouterr().out)["error"]
    for _ in range(2):
        assert main(_args(tmp_path, changed)) == 0
        assert json.loads(capsys.readouterr().out) == revision
    for record in (original, revision):
        assert main([*verify, record["version_id"]]) == 0
        assert json.loads(capsys.readouterr().out) == record


def test_operator_rejects_workspace_overlap_and_discovery_cannot_route_import(tmp_path, capsys):
    run = module_cli("prajna_core.discovery", *_args(tmp_path), cwd=tmp_path)
    assert run.returncode == 2
    assert main([*_args(tmp_path), "--data-root", "PrajnaStrategies/data"]) == 2
    assert "overlap" in json.loads(capsys.readouterr().out)["error"]
    assert not (tmp_path / "PrajnaStrategies").exists()


def test_pinned_reads_and_reimports_do_not_repair_damaged_evidence(tmp_path, capsys):
    from prajna_core.data.market_versions import read_market_version

    assert main(_args(tmp_path)) == 0
    version = json.loads(capsys.readouterr().out)["version_id"]
    data = tmp_path / "PrajnaData"
    manifest, _ = read_market_version(data, version)
    # Corrupt by public content fingerprint, independent of physical layout or partitioning.
    fingerprint = manifest["partitions"][0]["sha256"]
    target = next(p for p in data.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == fingerprint)
    target.write_bytes(b"corrupt")
    for args in (["version", "--workspace", str(tmp_path), "--version", version], _args(tmp_path)):
        assert main(args) == 2
        assert "Hash mismatch" in json.loads(capsys.readouterr().out)["error"]
    assert target.read_bytes() == b"corrupt"


def test_preserve_historical_stock_and_exact_publication_evidence(tmp_path, capsys):
    from prajna_core.data.market_versions import read_market_version

    package = json.loads(SAMPLE.read_text())
    stock = package["securities"]["000066"]
    stock.update(delisting="2026-11-27", delisting_announced_at="2026-11-26T16:00:00+08:00")
    del package["securities"]["513300"]
    package["units"] = {k: v for k, v in package["units"].items() if not k.startswith("etf_")}
    for name in ("daily", "status"):
        package[name] = [r for r in package[name] if r["symbol"] == "000066"]
    path = tmp_path / "stock.json"
    path.write_text(json.dumps(package))
    assert main(_args(tmp_path, path)) == 0
    version = json.loads(capsys.readouterr().out)["version_id"]
    manifest, rows = read_market_version(tmp_path / "PrajnaData", version)
    assert manifest["collected_at"] == "2026-11-28T09:00:00+08:00"
    assert rows["securities"] == [{"symbol": "000066", **stock}]
    assert rows["status"] == package["status"]
    assert rows["daily"] == package["daily"]


def test_invalid_units_cannot_be_hidden_behind_a_valid_unit_declaration(tmp_path, capsys):
    package = json.loads(SAMPLE.read_text())
    package["daily"][1]["volume"] = 10  # lots misreported as units => 100x implied price
    path = tmp_path / "lots.json"
    path.write_text(json.dumps(package))
    assert main(_args(tmp_path, path)) == 2
    assert "amount" in json.loads(capsys.readouterr().out)["error"]


def test_operator_child_accepts_explicit_private_roots(tmp_path):
    workspace = tmp_path / "workspace"
    external = tmp_path / "external"
    env = {
        **offline_env(tmp_path),
        "PRAJNA_WORKSPACE_DIR": str(workspace),
        "PRAJNA_STRATEGIES_DIR": str(external / "strategies"),
        "PRAJNA_DATA_DIR": str(external / "data"),
    }
    command, _, _, *selection = _args(workspace)
    run = module_cli("prajna_core.data", command, *selection, env=env, cwd=tmp_path)
    assert run.returncode == 0, run.stdout
    version = json.loads(run.stdout)["version_id"]
    assert main(["version", "--workspace", str(workspace), "--data-root",
                 str(external / "data"), "--version", version]) == 0
    assert not (workspace / "PrajnaData").exists()


@pytest.mark.parametrize("existing", [True, False])
def test_import_rejects_overlapping_strategy_alias_before_creating_data(tmp_path, existing, capsys):
    strategies = tmp_path / "Private" / "Strategies"
    if existing:
        strategies.mkdir(parents=True, mode=0o700)
    alias = tmp_path / "Private" / "STRATEGIES"
    if existing and not alias.exists():  # case-sensitive: use the actual ancestor
        alias = strategies
    data = alias / "nested" / "data"
    args = [*_args(tmp_path), "--strategies-root", str(strategies), "--data-root", str(data)]
    assert main(args) == 2
    assert "overlap" in json.loads(capsys.readouterr().out)["error"]
    assert not (alias / "nested").exists()


@pytest.mark.parametrize("role", ["data", "market_data"])
def test_import_rejects_foreign_private_directory_before_opening_source(tmp_path, monkeypatch, role):
    import os
    import stat

    from prajna_core.data.market_versions import import_daily

    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    target = data if role == "data" else data / "market_data"
    target.mkdir(mode=0o700, exist_ok=True)
    # Change only the selected directory's reported owner, never its permissions.
    info = target.stat()
    fstat = os.fstat

    def synthetic_owner(fd):
        result = fstat(fd)
        if not os.path.samestat(info, result):
            return result
        fields = list(result)
        fields[stat.ST_UID] = info.st_uid + 1
        return os.stat_result(fields)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", synthetic_owner)
        with pytest.raises(ValueError, match="[Oo]wner"):
            import_daily(data, tmp_path / "absent", "0" * 64)
    assert not list(target.iterdir())


@pytest.mark.parametrize("directory", [".Prajna/updates", "PrajnaStrategies/data", "private/../other"])
def test_direct_library_reserves_workspace_names_before_creating_anything(tmp_path, directory):
    from prajna_core.data.market_versions import market_lake

    with pytest.raises(ValueError):
        market_lake(tmp_path / directory, create=True)
    assert not list(tmp_path.iterdir())


def test_local_source_pins_do_not_change_identity_or_prove_supplier_rights(tmp_path, capsys):
    original = data_report(tmp_path, capsys, "import-daily", *_args(tmp_path)[3:])
    pinned = data_report(tmp_path, capsys, "import-daily", *_args(tmp_path)[3:],
                         "--source", "prajna-synthetic-fixture", "--license-reference", "fixture-v1",
                         "--expect-data-kind", "synthetic")
    assert pinned == original
    assert pinned["source_assurance"] == "declaration_only"
    version = pinned["version_id"]
    assert data_report(tmp_path, capsys, "version", "--version", version) == original
    report = data_report(tmp_path, capsys, "diagnose", "--version", version, "--symbols", "513300",
                         "--fields", "etf_close", "--purpose", "decision")
    assert report["version_id"] == version
    assert report["quality_scope"] == "field_evidence_only"
    for key in ("source_assurance", "package_sha256", "source", "license", "collected_at", "units"):
        assert report["publication"][key] == pinned[key]
    assert report["symbols"]["513300"]["etf_close"]["available_through"] == "2026-11-25"


@pytest.mark.parametrize("kind,pins", [
    ("real", ()), ("replay", ()),
    ("synthetic", ("--source", "prajna-synthetic-fixture")),
    ("synthetic", ("--source", "another", "--license-reference", "fixture-v1")),
    ("synthetic", ("--source", "prajna-synthetic-fixture", "--license-reference", "another")),
])
def test_local_declarations_cannot_supply_operator_pins(tmp_path, capsys, kind, pins):
    from prajna_core.data.market_versions import archived_pack

    # Malformed claims on an invented fixture, never real evidence.
    path = tmp_path / "untrusted.json"
    packet = json.loads(SAMPLE.read_text())
    if kind != "synthetic":
        packet.update(data_kind=kind, source="operator-fixture-source")
        packet["license"]["reference"] = "operator-archive-case"
    path.write_text(json.dumps(packet))
    error = data_report(tmp_path, capsys, "import-daily", *_args(tmp_path, path)[3:], *pins, code=2)
    assert "--source" in error["error"] and "--license-reference" in error["error"]
    assert "version_id" not in error and error["data_kind"] == "unverified"
    assert archived_pack(tmp_path / "PrajnaData", error["package_sha256"]) is None


@pytest.mark.parametrize("source,reference", [
    ("unknown", "fixture-v1"), ("fixture", "UNKNOWN"), ("fixture", "unverified"), ("fixture", "none"),
])
def test_matching_unknown_origin_is_not_a_license(tmp_path, capsys, source, reference):
    packet = json.loads(SAMPLE.read_text())
    packet["source"] = source
    packet["license"]["reference"] = reference
    path = tmp_path / "unknown.json"
    path.write_text(json.dumps(packet))
    error = data_report(tmp_path, capsys, "import-daily", *_args(tmp_path, path)[3:], "--source", source,
                        "--license-reference", reference, code=2)
    assert "identifier" in error["error"] and "version_id" not in error


@pytest.mark.parametrize("option", ["--file", "--sha256", "--workspace", "--data-root", "--version", "--sha"])
def test_refuse_ambiguous_or_abbreviated_operator_options_before_access(tmp_path, option):
    args = _args(tmp_path)
    if option == "--version":
        args = ["version", "--workspace", str(tmp_path), "--version", "a" * 64, "--version", "b" * 64]
    elif option == "--sha":
        args[-2] = option
    elif option == "--data-root":
        args += [option, "one", option, "two"]
    else:
        args += [option, args[args.index(option) + 1]]
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2 and not list(tmp_path.iterdir())


@pytest.mark.parametrize("location", ["alias", "linked", "private-strategy", ".prajna", ".venv",
                                       "PrajnaUniverse", "PrajnaData"])
def test_reject_aliased_or_managed_files_before_reading(tmp_path, capsys, location):
    base = tmp_path / location
    if location == "alias":
        (tmp_path / "private-asset").mkdir()
        base.symlink_to(tmp_path / "private-asset")
    else:
        base.mkdir(mode=0o700)
    path = base / "private-input.json"
    path.write_bytes(SAMPLE.read_bytes())
    if location == "linked":
        (tmp_path / "hard-link").hardlink_to(path)
    args = [*_args(tmp_path, path), "--strategies-root", "private-strategy"]
    assert main(args) == 2
    error = json.loads(capsys.readouterr().out)
    assert error.get("package_sha256") is None and "version_id" not in error
    assert str(tmp_path) not in error["error"]


@pytest.mark.parametrize("location", ["security", "listing", "date", "calendar"])
def test_rejections_do_not_archive_untrusted_payload_fragments(tmp_path, capsys, location):
    from prajna_core.data.market_versions import read_import_rejection

    packet = json.loads(SAMPLE.read_text())
    marker = "private-fragment"
    if location == "security":
        packet["securities"][marker] = packet["securities"].pop("000066")
    elif location == "calendar":
        packet["calendar"][marker] = []
    elif location == "listing":
        packet["securities"]["000066"]["listing"] = marker
    else:
        packet["daily"][0]["date"] = marker
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(packet))
    error = data_report(tmp_path, capsys, "import-daily", *_args(tmp_path, path)[3:], code=2)
    assert marker not in error["error"] and "version_id" not in error
    assert read_import_rejection(tmp_path / "PrajnaData", error["rejection_id"])["error"] == error["error"]


@pytest.mark.parametrize("field", ["package_sha256", "version_id"])
def test_duplicate_archive_links_block_publication_reuse_and_consumption(tmp_path, capsys, field):
    receipt = data_report(tmp_path, capsys, "import-daily", *_args(tmp_path)[3:])
    version = receipt["version_id"]
    target = next((tmp_path / "PrajnaData").rglob(receipt[field]))
    (tmp_path / "second-name").hardlink_to(target)
    for args in (["version", "--version", version], ["import-daily", *_args(tmp_path)[3:]],
                 ["diagnose", "--version", version, "--symbols", "000066", "--fields", "close"]):
        result = data_report(tmp_path, capsys, *args, code=2)
        assert "version_id" not in result and "unlinked" in result["error"]


def test_operator_pins_do_not_justify_a_future_collection_claim(tmp_path, capsys):
    # A deliberately impossible claim about a synthetic file, not a replay sample.
    packet = json.loads(SAMPLE.read_text())
    packet.update(data_kind="replay", source="operator-fixture-source", collected_at="9999-12-30T12:00:00+08:00")
    packet["license"]["reference"] = "operator-archive-case"
    path = tmp_path / "future.json"
    path.write_text(json.dumps(packet))
    report = data_report(tmp_path, capsys, "import-daily", *_args(tmp_path, path)[3:],
                         "--source", "operator-fixture-source", "--license-reference", "operator-archive-case",
                         "--expect-data-kind", "replay", code=2)
    assert "collected_at" in report["error"] and "version_id" not in report


@pytest.mark.parametrize("kind,source,reference", [
    ("real", "prajna-synthetic-fixture", "operator-archive-id"),
    ("replay", "external-operator-record", "fixture-v1"),
    ("real", "SYNTHETIC-ETF", "operator-archive-id"),
    ("replay", "prajna-invented-intervals", "operator-archive-id"),
    ("real", "fixture-bars", "operator-archive-id"),
    ("real", "synthetic-daily", "operator-archive-id"),
])
def test_reserved_fixture_origin_cannot_be_published_as_nonsynthetic(tmp_path, capsys, kind, source, reference):
    from prajna_core.data.market_versions import archived_pack

    # Contradictory metadata on an invented packet; this is not a real/replay dataset.
    packet = json.loads(SAMPLE.read_text())
    packet.update(data_kind=kind, source=source)
    packet["license"]["reference"] = reference
    path = tmp_path / "relabelled.json"
    path.write_text(json.dumps(packet))
    error = data_report(tmp_path, capsys, "import-daily", *_args(tmp_path, path)[3:],
                        "--source", source, "--license-reference", reference, "--expect-data-kind", kind, code=2)
    assert "synthetic fixture" in error["error"] and error["data_kind"] == "unverified"
    assert "version_id" not in error
    assert archived_pack(tmp_path / "PrajnaData", error["package_sha256"]) is None


@pytest.mark.parametrize("kind,expected", [("synthetic", "replay"), ("real", None), ("replay", "real")])
def test_operator_kind_expectation_is_separate_from_source_and_license(tmp_path, capsys, kind, expected):
    packet = json.loads(SAMPLE.read_text())
    packet.update(data_kind=kind, source="operator-fixture-source")
    packet["license"]["reference"] = "operator-archive-case"
    path = tmp_path / "mismatched-kind.json"
    path.write_text(json.dumps(packet))
    expectation = ["--expect-data-kind", expected] if expected else []
    error = data_report(tmp_path, capsys, "import-daily", *_args(tmp_path, path)[3:],
                        "--source", "operator-fixture-source", "--license-reference", "operator-archive-case",
                        *expectation, code=2)
    assert "--expect-data-kind" in error["error"] and "version_id" not in error


@pytest.mark.parametrize("field", ["source", "license"])
def test_quarantined_daily_origin_never_publishes_or_replaces_valid_version(tmp_path, capsys, field):
    from prajna_core.data.market_versions import archived_pack

    good = data_report(tmp_path, capsys, "import-daily", *_args(tmp_path)[3:])
    packet = json.loads(SAMPLE.read_text())
    if field == "source":
        packet["source"] = "QuArAnTiNeD"
    else:
        packet["license"]["reference"] = "QuArAnTiNeD"
    path = tmp_path / "rejected.json"
    path.write_text(json.dumps(packet))
    args = _args(tmp_path, path)[3:]
    bad = data_report(tmp_path, capsys, "import-daily", *args, "--source", packet["source"],
                      "--license-reference", packet["license"]["reference"], "--expect-data-kind", "synthetic", code=2)
    assert "quarantined" in bad["error"].casefold() and "version_id" not in bad
    assert archived_pack(tmp_path / "PrajnaData", args[-1]) is None
    assert data_report(tmp_path, capsys, "version", "--version", good["version_id"]) == good
