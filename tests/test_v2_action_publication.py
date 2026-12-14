"""A source declaration is not verification that an issuer implemented or paid anything."""

import json
from hashlib import sha256

import pytest
from cli_helpers import assert_hex, data_report, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXAMPLES = repo_root() / "examples"
COMMAND = ("init-packs", "--pack", "actions")


def _terms():
    return json.loads((EXAMPLES / "actions-synthetic.json").read_bytes())


def _directory(root, capsys, name="actions-bars-synthetic.json"):
    path = EXAMPLES / name
    return data_report(root, capsys, "import-daily", "--file", path,
                       "--sha256", sha256(path.read_bytes()).hexdigest())["version_id"]


def _options(root, directory, terms):
    path = root / "terms"
    path.write_text(json.dumps(terms))
    return (*COMMAND, "--local-actions", path, "--input-source", terms["source"],
            "--archive-reference", terms["license"]["reference"], "--expect-data-kind", terms["data_kind"],
            "--directory-version", directory, "--sha256", sha256(path.read_bytes()).hexdigest())


def _publish(root, capsys, opts, code=0):
    preview = data_report(root, capsys, *opts, "--preview")
    assert preview["status"] == "planned" and preview["requests"] == 0
    assert "action_version" not in preview and "approval_id" not in preview
    return data_report(root, capsys, *opts, "--execute", "--confirm-private-archive", preview["plan_id"], code=code)


def _read(root, capsys, pin, *opts, code=0):
    return data_report(root, capsys, *COMMAND, "--action-version", pin, "--offline", *opts, code=code)


def test_implemented_is_a_declared_status_only_and_returns_the_exact_input_for_trusted_review(tmp_path, capsys):
    directory = _directory(tmp_path, capsys)
    opts = _options(tmp_path, directory, _terms())
    pub = _publish(tmp_path, capsys, opts)
    assert pub["status"] == "recorded" and pub["requests"] == 0
    assert pub["notice_counts"] == {"approved": 0, "proposal": 1, "implemented": 1, "cancelled": 0}
    assert pub["data_kind"] == "synthetic" and pub["source_assurance"] == "declaration_only"
    assert pub["directory_version"] == directory and pub["date_only_disclosures"] == 2
    assert not pub["decision_ready"] and not pub["formal_validation_eligible"] and not pub["profile_complete"]
    assert not pub["implementation_verified"] and not pub["payment_verified"] and not pub["history_verified"]
    assert "cash" not in pub and "terms-v2" not in str(pub) and "return" not in pub
    assert _publish(tmp_path, capsys, opts) == pub
    raw = (tmp_path / "terms").read_bytes()
    (tmp_path / "terms").unlink()
    version = pub["action_version"]
    assert_hex(version)
    assert _read(tmp_path, capsys, version) == pub
    from prajna_core.data.action_publication import read_action_publication

    assert read_action_publication(tmp_path / "PrajnaData", version) == (pub, raw)
    copy = tmp_path / "copy"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", copy)
    assert _read(tmp_path, capsys, version, "--data-root", copy) == pub


@pytest.mark.parametrize("state", ["proposal", "approved", "cancelled", "empty", "failed", "implemented"])
def test_selected_fund_only_observes_non_records_never_proves_absence(tmp_path, capsys, state):
    directory = _directory(tmp_path, capsys, "daily-synthetic.json")
    terms = _terms()
    response = state if state in ("empty", "failed") else "records"
    notices = [] if response != "records" else [dict(terms["notices"][0], status=state, conversion="0.50")]
    terms.update(unit="CNY/unit", symbol="513300", response=response, notices=notices)
    code = 0 if state == "implemented" else 3
    pub = _publish(tmp_path, capsys, _options(tmp_path, directory, terms), code=code)
    assert pub["response"] == response and not pub["implementation_verified"] and not pub["payment_verified"]
    assert pub["status"] == ("partial" if code else "recorded")
    assert pub["notice_counts"]["implemented"] == int(not code)
    pin = pub["action_version"]
    assert _read(tmp_path, capsys, pin, code=code) == pub
    if code:
        from prajna_core.data.action_publication import read_action_publication

        with pytest.raises(ValueError):
            read_action_publication(tmp_path / "PrajnaData", pin)
        assert pub["reason"] == ("source_" + response if not notices else "no_implemented_terms")
    args = ("diagnose", "--action-version", pin)
    report = data_report(tmp_path, capsys, *args, "--purpose", "review")
    assert report["publication"] == pub and report["quality_scope"] == "action_evidence_only"
    assert not report["decision_ready"]
    data_report(tmp_path, capsys, *args, "--purpose", "decision", code=2)


@pytest.mark.parametrize("change", [
    {"symbol": "600519"}, {"unit": "CNY/unit"}, {"source": "quarantined"},
    {"source": "eastmoney-dividend"}, {"data_kind": "replay"},
    {"date": "2026-11-27"}, {"date": "not-a-date"}, {"response": "empty"},
    {"available_at": "2026-11-26T12:00:00+08:00"}, {"response": "success"},
])
def test_wrong_session_identity_permission_or_proof_cannot_publish(tmp_path, capsys, change):
    directory = _directory(tmp_path, capsys)
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    opts = _options(tmp_path, directory, {**_terms(), **change})
    data_report(tmp_path, capsys, *opts, "--preview", code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before


def test_reported_snapshot_contradictory_notice_and_bad_terms_are_not_evidence(tmp_path, capsys):
    directory = _directory(tmp_path, capsys)
    terms = _terms()
    reported = json.loads((EXAMPLES / "init-packs/actions.json").read_bytes())
    data_report(tmp_path, capsys, *_options(tmp_path, directory, reported), "--preview", code=2)
    proposal, notice = terms["notices"]
    for change in (
        {"published": "2026-11-27"}, {"id": notice["id"]}, {"status": "implemented"},
        {"status": "cancelled"}, {"cash": 1.0}, {"conversion": "2"}, {"status": "paid"},
    ):
        opts = _options(tmp_path, directory, dict(terms, notices=[{**proposal, **change}, notice]))
        data_report(tmp_path, capsys, *opts, "--preview", code=2)
    opts = _options(tmp_path, directory, terms)
    path = tmp_path / "terms"
    path.write_bytes(path.read_bytes() + b" " * (1024 * 1024))
    data_report(tmp_path, capsys, *opts[:-1], sha256(path.read_bytes()).hexdigest(), "--preview", code=2)


def test_exact_directory_and_packet_cannot_exchange_approval_or_restore_missing_evidence(tmp_path, capsys):
    one = _directory(tmp_path, capsys)
    two = _directory(tmp_path, capsys, "daily-synthetic.json")
    opts = _options(tmp_path, one, _terms())
    pub = _publish(tmp_path, capsys, opts)
    version = pub["action_version"]
    alternate = _options(tmp_path, two, _terms())
    approval = ("--execute", "--confirm-private-archive", pub["plan_id"])
    data_report(tmp_path, capsys, *alternate, *approval, code=2)
    independent = _publish(tmp_path, capsys, alternate)
    assert independent["action_version"] != version
    changed = _terms()
    changed["notices"][1]["cash"] = "0.60"
    other = _options(tmp_path, one, changed)
    data_report(tmp_path, capsys, *other, *approval, code=2)
    data_report(tmp_path, capsys, *opts, *approval, code=2)
    _options(tmp_path, one, _terms())
    _read(tmp_path, capsys, pub["approval_id"], code=2)
    lake = tmp_path / "PrajnaData" / "market_data"
    for group, key in (("daily_versions", one), ("pack_receipts", pub["approval_id"]),
                       ("universe_sources", pub["action_sha256"])):
        f = lake / group / key[:2] / key
        raw = f.read_bytes()
        f.unlink()
        _read(tmp_path, capsys, version, code=2)
        data_report(tmp_path, capsys, "diagnose", "--action-version", version, "--purpose", "review", code=2)
        data_report(tmp_path, capsys, "storage", "space", code=2)
        data_report(tmp_path, capsys, *opts, *approval, code=2)
        assert not f.exists()
        if group != "universe_sources":
            assert _read(tmp_path, capsys, independent["action_version"]) == independent
        f.write_bytes(raw)
        assert _read(tmp_path, capsys, version) == pub


def test_interruption_preserves_an_unpublished_action_approval_not_a_version(tmp_path, capsys):
    opts = _options(tmp_path, _directory(tmp_path, capsys), _terms())
    plan = data_report(tmp_path, capsys, *opts, "--preview")
    obstacle = tmp_path / "PrajnaData" / "market_data" / "universe_sources" / opts[-1][:2]
    obstacle.parent.mkdir(exist_ok=True)
    obstacle.write_text("occupied")
    command = (*opts, "--execute", "--confirm-private-archive", plan["plan_id"])
    data_report(tmp_path, capsys, *command, code=2)
    obstacle.unlink()
    before = data_report(tmp_path, capsys, "storage", "space")
    assert before["pending_action_plans"] == [plan["plan_id"]] and not before["pending_share_plans"]
    assert len(before["receipt_versions"]) == 1
    _read(tmp_path, capsys, next(iter(before["receipt_versions"])), code=2)
    pub = data_report(tmp_path, capsys, *command)
    assert _read(tmp_path, capsys, pub["action_version"]) == pub
    assert not data_report(tmp_path, capsys, "storage", "space")["pending_action_plans"]


def _build(root, capsys, directory):
    return data_report(
        root, capsys, "build-daily", "--version", directory, "--symbols", "000066", "--fields",
        "close", "previous_close", "--start", "2026-11-25", "--end", "2026-11-26",
        "--as-of", "2026-11-28T16:00:00+08:00",
    )["build_id"]


def test_managed_terms_cannot_bypass_review_scope_at_any_commit_stage(tmp_path, capsys, monkeypatch):
    from prajna_core.adapters import legacy_v1

    directory = _directory(tmp_path, capsys)
    build = _build(tmp_path, capsys, directory)
    opts = _options(tmp_path, directory, _terms())
    preview = data_report(tmp_path, capsys, *opts, "--preview")
    original, key = tmp_path / "terms", opts[-1]
    lake = tmp_path / "PrajnaData" / "market_data"
    managed = lake / "universe_sources" / key[:2] / key
    external = tmp_path / "copy"
    external.write_bytes(original.read_bytes())

    def audit(path, *, code=2, assess=False, data_root=None):
        extra = ["--assess-use", "decision"] if assess else []
        if data_root is not None:
            extra.extend(["--data-root", data_root])
        report = data_report(tmp_path, capsys, "actions-daily", "--build", build, "--file", path,
                             "--sha256", sha256(path.read_bytes()).hexdigest(), "--basis", "total_return",
                             "--purpose", "decision", *extra, code=code)
        if code:
            assert report["status"] == "error" and not {"return", "decision_input", "assessments"} & report.keys()
        else:
            assert report["decision_input"] and report["return"] == "0"

    # A preview and a rejected approval cannot reserve evidence.
    command = (*opts, "--execute", "--confirm-private-archive", preview["plan_id"])
    data_report(tmp_path, capsys, *command[:-1], "0" * 64, code=2)
    audit(original, code=0)
    archive = legacy_v1.archive_raw

    def interrupt(lake, raw, path):
        if path.startswith("pack_receipts/") and json.loads(raw)["scope"] == "action_publication_v1":
            raise OSError("interruption immediately before commit")
        return archive(lake, raw, path)

    with monkeypatch.context() as patch:
        patch.setattr(legacy_v1, "archive_raw", interrupt)
        data_report(tmp_path, capsys, *command, code=2)
    assert managed.read_bytes() == original.read_bytes()
    assert data_report(tmp_path, capsys, "storage", "space")["pending_action_plans"] == [preview["plan_id"]]
    alias = tmp_path / "alias"
    alias.symlink_to(managed.parent, target_is_directory=True)
    link = tmp_path / "linked"
    for prepared in (True, False):
        audit(managed)
        audit(alias / key)
        link.hardlink_to(managed)
        audit(link)
        link.unlink()
        audit(external, assess=True)
        managed.unlink()
        audit(original)
        managed.write_bytes(original.read_bytes())
        published = data_report(tmp_path, capsys, *command)
        if prepared:
            assert not data_report(tmp_path, capsys, "storage", "space")["pending_action_plans"]
    assert _read(tmp_path, capsys, published["action_version"]) == published
    assert not published["decision_ready"]
    other = tmp_path / "different"
    other.write_text(json.dumps(dict(_terms(), source="different-fixture")))
    audit(other, code=0)
    copy = tmp_path / "migrated"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", copy)
    audit(external, data_root=copy)
    # The final receipt remains a witness even with both original and approval gone.
    approval = published["approval_id"]
    (lake / "pack_receipts" / approval[:2] / approval).unlink()
    managed.unlink()
    _read(tmp_path, capsys, published["action_version"], code=2)
    audit(external)


def test_pending_without_original_and_corrupt_receipts_cannot_clear_the_action_boundary(tmp_path, capsys):
    directory = _directory(tmp_path, capsys)
    build = _build(tmp_path, capsys, directory)
    opts = _options(tmp_path, directory, _terms())
    pub = _publish(tmp_path, capsys, opts)
    lake = tmp_path / "PrajnaData" / "market_data"
    key = pub["action_sha256"]
    (lake / "universe_sources" / key[:2] / key).unlink()
    for identity in (pub["action_version"], pub["approval_id"]):
        path = lake / "pack_receipts" / identity[:2] / identity
        path.write_bytes(b"{}")
    failed = data_report(tmp_path, capsys, "actions-daily", "--build", build, "--basis", "raw",
                         "--purpose", "decision", "--file", tmp_path / "terms", "--sha256", key, code=2)
    assert failed["status"] == "error" and "decision_input" not in failed


def test_action_and_filing_share_a_journal_not_an_independent_grant(tmp_path, capsys, monkeypatch):
    from prajna_core.adapters import legacy_v1

    day_version = _directory(tmp_path, capsys)
    build = _build(tmp_path, capsys, day_version)
    action = _options(tmp_path, day_version, _terms())
    filing = EXAMPLES / "indicators-filings-synthetic.json"
    meta = json.loads(filing.read_bytes())
    financial = ("init-packs", "--pack", "financial", "--local-filings", filing,
                 "--input-source", meta["source"], "--archive-reference", meta["license"]["reference"],
                 "--expect-data-kind", meta["data_kind"], "--sha256", sha256(filing.read_bytes()).hexdigest())
    state = ("storage", "space")
    requests = {}
    for family, args in (("action", action), ("filing", financial)):
        plan = data_report(tmp_path, capsys, *args, "--preview")
        requests[family] = (*args, "--execute", "--confirm-private-archive", plan["plan_id"])
    archive = legacy_v1.archive_raw
    interrupted = {"action_publication_v1", "filing_publication_v1"}

    def interrupt(lake, raw, path):
        if path.startswith("pack_receipts/") and json.loads(raw).get("scope") in interrupted:
            raise OSError("Synthetic interruption before final publication")
        return archive(lake, raw, path)

    def pending(*families):
        report = data_report(tmp_path, capsys, *state)
        for family in requests:
            assert report[f"pending_{family}_plans"] == ([requests[family][-1]] if family in families else [])

    terms = tmp_path / "terms"
    daily = _directory(tmp_path, capsys, "directory-synthetic.json")
    events = EXAMPLES / "capital-synthetic.json"
    legacy_action = ("actions-daily", "--build", build, "--file", terms, "--sha256", action[-1],
                     "--basis", "total_return", "--purpose", "decision")
    legacy_filing = ("indicators", "--version", daily, "--file", events,
                     "--sha256", sha256(events.read_bytes()).hexdigest(), "--date", "2024-04-29",
                     "--as-of", "2024-04-29T16:00:00+08:00", "--filings", filing,
                     "--filings-sha256", financial[-1], "--period", "2023-12-31")
    assert data_report(tmp_path, capsys, *legacy_action)["decision_input"]
    assert data_report(tmp_path, capsys, *legacy_filing)["symbols"]["600083"]["indicators"]["pe_annual"]["value"] == "-20"
    raw_root = tmp_path / "PrajnaData" / "market_data" / "universe_sources"
    with monkeypatch.context() as patch:
        patch.setattr(legacy_v1, "archive_raw", interrupt)
        for args in requests.values():
            data_report(tmp_path, capsys, *args, code=2)
        pending("action", "filing")
        for key in (action[-1], financial[-1]):
            (raw_root / key[:2] / key).unlink()
        # A shared reader must recognize the distinct pending scopes even
        # without either stored original. Detached exact inputs cannot bypass.
        data_report(tmp_path, capsys, *legacy_action, code=2)
        data_report(tmp_path, capsys, *legacy_filing, code=2)
    published_action = data_report(tmp_path, capsys, *requests["action"])
    pending("filing")
    assert not published_action["decision_ready"] and not published_action["implementation_verified"]
    assert not published_action["payment_verified"]
    assert _read(tmp_path, capsys, published_action["action_version"]) == published_action
    published_filing = data_report(tmp_path, capsys, *requests["filing"])
    pending()
    for required, wrong in (("action", published_filing["filing_version"]), ("filing", published_action["action_version"])):
        data_report(tmp_path, capsys, "diagnose", f"--{required}-version", wrong, "--purpose", "review", code=2)
    assert data_report(tmp_path, capsys, "diagnose", "--filing-version", published_filing["filing_version"],
                       "--purpose", "review")["publication"] == published_filing


def test_other_managed_archive_is_not_an_external_action_input(tmp_path, capsys):
    producer, consumer = tmp_path / "producer", tmp_path / "consumer"
    producer.mkdir()
    consumer.mkdir()
    original = _publish(producer, capsys, _options(producer, _directory(producer, capsys), _terms()))
    key = original["action_sha256"]
    other = tmp_path / "custom-data-root"
    data_report(producer, capsys, "storage", "migrate", "--to", other)
    archives = [(root / "market_data" / "universe_sources" / key[:2] / key)
                for root in (producer / "PrajnaData", other)]
    assert all(path.is_file() and sha256(path.read_bytes()).hexdigest() == key for path in archives)
    assert _read(producer, capsys, original["action_version"], "--data-root", other) == original

    directory = _directory(consumer, capsys)
    audit = ("actions-daily", "--build", _build(consumer, capsys, directory), "--basis", "total_return",
             "--purpose", "decision", "--sha256", key, "--file")
    external = _options(consumer, directory, _terms())
    external_path = consumer / "terms"
    assert data_report(consumer, capsys, *audit, external_path)["decision_input"]
    plan = data_report(consumer, capsys, *external, "--preview")
    confirm = ("--execute", "--confirm-private-archive", plan["plan_id"])
    before = data_report(consumer, capsys, "storage", "space")["snapshot_sha256"]
    for managed in archives:
        managed_input = (*external[:4], managed, *external[5:])
        for flags in (("--preview",), confirm):
            denied = data_report(consumer, capsys, *managed_input, *flags, code=2)
            assert "managed originals archive" in denied["error"]
        refused = data_report(consumer, capsys, *audit, managed, code=2)
        assert "managed originals archive" in refused["error"] and "decision_input" not in refused
    alias = consumer / "alias"
    alias.symlink_to(archives[-1].parent, target_is_directory=True)
    alias_input = (*external[:4], alias / key, *external[5:])
    data_report(consumer, capsys, *alias_input, "--preview", code=2)
    data_report(consumer, capsys, *audit, alias / key, code=2)
    assert data_report(consumer, capsys, "storage", "space")["snapshot_sha256"] == before

    # An independent unlinked path remains usable until a same-root typed
    # receipt binds its bytes. The other roots are not scanned by digest.
    result = data_report(consumer, capsys, *external, *confirm)
    assert _read(consumer, capsys, result["action_version"]) == result
    denied = data_report(consumer, capsys, *audit, external_path, code=2)
    assert "Managed action evidence" in denied["error"]
