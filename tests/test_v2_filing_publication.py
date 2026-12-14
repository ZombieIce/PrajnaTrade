"""Offline published original filings only, never evidence that a real issuer filed."""

import json
from hashlib import sha256

import pytest
from cli_helpers import assert_hex, data_report, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
SAMPLE = repo_root() / "examples/financials-synthetic.json"
COMMAND = ("init-packs", "--pack", "financial")


def _amended():
    packet = json.loads(SAMPLE.read_bytes())
    first = packet["observations"][0]
    first["audit"] = {"through": "2024-05-08T17:00:00+08:00", "reference": "independent-ledger"}
    first["versions"].append(dict(
        first["versions"][0], document="amendment", version=2, revision="2024-05-07T15:31:00+08:00",
        received_at="2024-05-07T15:32:00+08:00", instant={"total_assets": "1001.00"}, ytd={}, quarter={"revenue": "-1.50"},
    ))
    return packet


def _opts(root, packet):
    f = root / "input"
    f.write_text(json.dumps(packet))
    return (*COMMAND, "--local-filings", f, "--input-source", packet["source"], "--archive-reference",
            packet["license"]["reference"], "--expect-data-kind", packet["data_kind"],
            "--sha256", sha256(f.read_bytes()).hexdigest())


def _publish(root, capsys, opts):
    preview = data_report(root, capsys, *opts, "--preview")
    assert preview["requests"] == 0 and preview["status"] == "planned" and "filing_version" not in preview
    return data_report(root, capsys, *opts, "--execute", "--confirm-private-archive", preview["plan_id"])


def _read(root, capsys, pin, *extra, code=0):
    return data_report(root, capsys, *COMMAND, "--filing-version", pin, "--offline", *extra, code=code)


def test_reference_reopens_exact_original_and_revision_bytes_without_selecting_a_vintage(tmp_path, capsys):
    from prajna_core.data.filing_publication import read_filing_publication

    packet = _amended()
    opts = _opts(tmp_path, packet)
    result = _publish(tmp_path, capsys, opts)
    assert result["status"] == "recorded" and result["source_assurance"] == "declaration_only"
    assert result["data_kind"] == "synthetic" and not result["decision_ready"] and not result["formal_validation_eligible"]
    assert not result["profile_complete"] and not result["revision_coverage_verified"]
    assert result["reliable_start"] is None and result["original_filings"] == 2 and result["corrections"] == 1
    assert result["without_audit"] == 1 and result["date_only_disclosures"] == 2
    assert result["originals"]["statement_counts"] == {"balance_sheet": 2, "income_statement": 2, "cash_flow": 2}
    assert result["revisions"]["statement_counts"] == {"balance_sheet": 1, "income_statement": 1, "cash_flow": 0}
    assert result["revisions"]["basis_fields"]["quarter"] == ["revenue"]
    assert result["revisions"]["basis_fields"]["ytd"] == []
    assert "1001.00" not in str(result) and "amendment" not in str(result)
    assert _publish(tmp_path, capsys, opts) == result
    path = tmp_path / "input"
    raw = path.read_bytes()
    path.unlink()
    pin = result["filing_version"]
    assert_hex(pin)
    assert _read(tmp_path, capsys, pin) == result
    assert read_filing_publication(tmp_path / "PrajnaData", pin) == (result, raw)
    revised = _publish(tmp_path, capsys, _opts(tmp_path, json.loads(SAMPLE.read_bytes())))
    assert revised["filing_version"] != pin
    assert _read(tmp_path, capsys, pin) == result
    copy = tmp_path / "copy"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", copy)
    assert _read(tmp_path, capsys, pin, "--data-root", copy) == result


@pytest.mark.parametrize("issue", [
    "current", "hole", "same_day", "after_receipt", "wrong_basis", "unit", "rounding",
    "unsupported_source", "fixture_license", "quarantined", "reported",
])
def test_current_snapshot_and_bad_history_never_publish(tmp_path, capsys, issue):
    packet = _amended()
    row = packet["observations"][0]
    original, change = row["versions"]
    if issue == "current":
        original.update(version=None, updated_on="2024-05-02")
        row.update(versions=[original], audit=None)
    if issue == "hole":
        change["version"] = 3
    if issue == "same_day":
        change["revision"] = row["announcement"]
    if issue == "after_receipt":
        change["revision"] = "2024-05-07T15:33:00+08:00"
    if issue == "wrong_basis":
        change["quarter"]["total_assets"] = "100"
    if issue == "unit":
        packet["units"]["net_profit"] = "USD"
    if issue == "rounding":
        original["instant"]["total_assets"] = "100.003"
    if issue == "unsupported_source":
        packet.update(source="eastmoney-dividend", evidence={})
    if issue == "fixture_license":
        packet.update(data_kind="replay", source="annual")
    if issue == "quarantined":
        packet.update(source="quarantined")
    if issue == "reported":
        packet = json.loads((repo_root() / "examples/init-packs/financial.json").read_bytes())
    data_report(tmp_path, capsys, *_opts(tmp_path, packet), "--preview", code=2)
    assert not (tmp_path / "PrajnaData").exists()


def test_approval_is_scoped_and_fields_are_counted_not_inferred_from_declared_units(tmp_path, capsys):
    first = _opts(tmp_path, _amended())
    plan = data_report(tmp_path, capsys, *first, "--preview")
    assert "approval_id" not in plan and not (tmp_path / "PrajnaData").exists()
    packet = _amended()
    packet["observations"] = packet["observations"][:1]
    packet["observations"][0]["versions"][0]["ytd"] = {}
    second = _opts(tmp_path, packet)
    auth = ("--execute", "--confirm-private-archive", plan["plan_id"])
    for opts in ((*first, *auth), (*second, *auth), (*second, "--execute"),
                 (*second, "--collector-port", 9511, "--preview"),
                 (*second, "--share-report-versions", "a" * 64, "--preview"),
                 (*second, "--directory-version", "a" * 64, "--preview")):
        data_report(tmp_path, capsys, *opts, code=2)
    assert not (tmp_path / "PrajnaData").exists()
    result = _publish(tmp_path, capsys, second)
    assert result["originals"]["statement_counts"] == {"balance_sheet": 1, "income_statement": 0, "cash_flow": 0}
    assert result["revisions"]["statement_counts"]["income_statement"] == 1
    pin = result["filing_version"]
    args = ("diagnose", "--filing-version", pin, "--purpose", "review")
    info = data_report(tmp_path, capsys, *args)
    assert info["quality_scope"] == "filing_inventory_only" and info["publication"] == result
    assert not info["decision_ready"] and not info["formal_validation_eligible"]
    data_report(tmp_path, capsys, *args, "--symbols", "600083", code=2)
    data_report(tmp_path, capsys, "diagnose", "--filing-version", pin, "--purpose", "decision", code=2)
    data_report(tmp_path, capsys, "init-packs", "--pack", "universe", "--event-version", pin, "--offline", code=2)
    _read(tmp_path, capsys, result["approval_id"], code=2)


@pytest.mark.parametrize("failure", ["approval", "original"])
def test_damaged_approval_or_bytes_block_read_and_republish_not_an_implicit_repair(tmp_path, capsys, failure):
    from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt

    opts = _opts(tmp_path, _amended())
    result = _publish(tmp_path, capsys, opts)
    version = result["filing_version"]
    root = tmp_path / "PrajnaData"
    receipt = read_pack_receipt(root, version)
    forged = archive_pack_receipt(root, {**receipt, "revision_coverage_verified": True})
    _read(tmp_path, capsys, forged, code=2)
    group, digest = ("universe_sources", result["filing_sha256"]) if failure == "original" else (
        "pack_receipts", result["approval_id"])
    f = root / "market_data" / group / digest[:2] / digest
    raw = f.read_bytes()
    f.unlink()
    _read(tmp_path, capsys, version, code=2)
    data_report(tmp_path, capsys, "diagnose", "--filing-version", version, "--purpose", "review", code=2)
    data_report(tmp_path, capsys, "storage", "space", code=2)
    data_report(tmp_path, capsys, *opts, "--execute", "--confirm-private-archive", result["plan_id"], code=2)
    assert not f.exists()
    f.write_bytes(raw)
    assert _read(tmp_path, capsys, version) == result


def test_interrupted_original_write_exposes_only_a_pending_plan(tmp_path, capsys):
    opts = _opts(tmp_path, _amended())
    plan = data_report(tmp_path, capsys, *opts, "--preview")
    lake = tmp_path / "PrajnaData" / "market_data"
    obstacle = lake / "universe_sources" / opts[-1][:2]
    for directory in (lake.parent, lake, obstacle.parent):
        directory.mkdir(mode=0o700)
    obstacle.write_text("occupied")
    command = (*opts, "--execute", "--confirm-private-archive", plan["plan_id"])
    data_report(tmp_path, capsys, *command, code=2)
    obstacle.unlink()
    before = data_report(tmp_path, capsys, "storage", "space")
    assert before["pending_filing_plans"] == [plan["plan_id"]] and not before["pending_share_plans"]
    assert len(before["receipt_versions"]) == 1
    _read(tmp_path, capsys, next(iter(before["receipt_versions"])), code=2)
    result = data_report(tmp_path, capsys, *command)
    assert _read(tmp_path, capsys, result["filing_version"]) == result
    assert not data_report(tmp_path, capsys, "storage", "space")["pending_filing_plans"]


def test_managed_originals_cannot_be_used_as_standalone_samples_even_after_migration(tmp_path, capsys):
    from prajna_core.data.cli import main

    opts = _opts(tmp_path, _amended())
    pub = _publish(tmp_path, capsys, opts)
    root = tmp_path / "PrajnaData"
    other = tmp_path / "separate-root"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", other)
    digest = pub["filing_sha256"]
    version = pub["filing_version"]

    def sample(path, purpose="decision", code=2):
        result = main(["financials", "--sample", str(path), "--period", "2023-12-31",
                       "--as-of", "2024-05-07T16:00:00+08:00", "--purpose", purpose])
        report = json.loads(capsys.readouterr().out)
        assert result == code, report
        if code:
            assert report["status"] == "error" and "symbols" not in report and "amendment" not in str(report)
        else:
            assert report["symbols"]["600083"]["decision_input"] and report["symbols"]["600083"]["version"] == 2

    for location in (root, other):
        f = location / "market_data" / "universe_sources" / digest[:2] / digest
        for purpose in ("decision", "forward", "review"):
            sample(f, purpose)
        alias = tmp_path / "alias"
        alias.symlink_to(f.parent, target_is_directory=True)
        sample(alias / digest)
        alias.unlink()
        alias.hardlink_to(f)
        sample(alias)
        alias.unlink()
        assert _read(tmp_path, capsys, version, "--data-root", location) == pub
        approval = pub["approval_id"]
        (location / "market_data" / "pack_receipts" / approval[:2] / approval).unlink()
        _read(tmp_path, capsys, version, "--data-root", location, code=2)
        sample(f)
    # The workspace-free sample command cannot authenticate or link detached bytes.
    sample(tmp_path / "input", code=0)


def test_indicator_uses_external_filings_not_pending_or_archived_review_bytes(tmp_path, capsys):
    examples = SAMPLE.parent
    file = examples / "directory-synthetic.json"
    version = data_report(tmp_path, capsys, "import-daily", "--file", file,
                          "--sha256", sha256(file.read_bytes()).hexdigest())["version_id"]
    events = examples / "capital-synthetic.json"
    packet = json.loads((examples / "indicators-filings-synthetic.json").read_bytes())
    opts = _opts(tmp_path, packet)
    path, digest = tmp_path / "input", opts[-1]

    def inspect(path, code=2):
        report = data_report(tmp_path, capsys, "indicators", "--version", version, "--file", events,
                             "--sha256", sha256(events.read_bytes()).hexdigest(), "--date", "2024-04-29",
                             "--as-of", "2024-04-29T16:00:00+08:00", "--filings", path,
                             "--filings-sha256", sha256(path.read_bytes()).hexdigest(), "--period", "2023-12-31",
                             code=code)
        if code:
            assert report["status"] == "error" and "symbols" not in report
        else:
            assert report["symbols"]["600083"]["indicators"]["pe_annual"]["value"] == "-20"

    plan = data_report(tmp_path, capsys, *opts, "--preview")
    inspect(path, code=0)
    lake = tmp_path / "PrajnaData" / "market_data"
    obstacle = lake / "universe_sources" / digest[:2]
    obstacle.parent.mkdir(exist_ok=True)
    obstacle.write_text("occupied")
    command = (*opts, "--execute", "--confirm-private-archive", plan["plan_id"])
    data_report(tmp_path, capsys, *command, code=2)
    obstacle.unlink()
    assert data_report(tmp_path, capsys, "storage", "space")["pending_filing_plans"] == [plan["plan_id"]]
    inspect(path)
    pub = data_report(tmp_path, capsys, *command)
    assert _read(tmp_path, capsys, pub["filing_version"]) == pub
    inspect(path)
    inspect(obstacle / digest)
    independent = tmp_path / "other"
    independent.write_text(json.dumps(dict(packet, source="another-fixture")))
    inspect(independent, code=0)
    approval = pub["approval_id"]
    (lake / "pack_receipts" / approval[:2] / approval).unlink()
    (obstacle / digest).unlink()
    inspect(path)
    inspect(independent, code=0)
    published = pub["filing_version"]
    (lake / "pack_receipts" / published[:2] / published).write_bytes(b"{}")
    inspect(path)
