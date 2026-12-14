"""Synthetic shares and bars, never the private 45-name reference."""

import json
from hashlib import sha256

import pytest
from cli_helpers import data_report, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXAMPLES = repo_root() / "examples"
SAMPLE = EXAMPLES / "capital-synthetic.json"


def _version(tmp_path, capsys, daily=None):
    path = EXAMPLES / "directory-synthetic.json"
    if daily is not None:
        path = tmp_path / "daily.json"
        path.write_text(json.dumps(daily))
    return data_report(tmp_path, capsys, "import-daily", "--file", path,
                       "--sha256", sha256(path.read_bytes()).hexdigest())["version_id"]


def _args(version, path=SAMPLE, day="2024-04-29"):
    return ["--version", version, "--file", path, "--sha256", sha256(path.read_bytes()).hexdigest(),
            "--date", day, "--as-of", day + "T16:00:00+08:00"]


def test_independent_share_bases_and_only_published_events(tmp_path, capsys):
    version = _version(tmp_path, capsys)
    result = module_cli("prajna_core.data", "capital", *_args(version), cwd=tmp_path, env=offline_env(tmp_path))
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["data_kind"] == "synthetic" and report["version_id"] == version
    assert report["units"]["total_market_cap"] == "CNY" and report["price_basis"] == "unadjusted"
    assert report["formal_validation_eligible"] is False
    assert sorted(report["symbols"]) == ["000004", "600083"]
    stock = report["symbols"]["600083"]
    assert stock["raw_close"] == "20" and stock["total_market_cap"] == "200020"
    assert stock["total_shares"] == 10001 and stock["circulating_a_shares"] == 8000
    assert stock["free_float_shares"] is None
    assert stock["reasons"]["free_float_shares"] == "unverified_free_float_definition"
    assert stock["events"]["free_float_shares"]["value"] == 7000
    assert report["symbols"]["000004"]["total_market_cap"] == "50000"
    assert "delayed" not in result.stdout


def _query(tmp_path, capsys, version, packet, day="2024-04-29", *extra, code=0):
    path = tmp_path / "shares.json"
    path.write_text(json.dumps(packet))
    return data_report(tmp_path, capsys, "capital", *_args(version, path, day), *extra, code=code)


def test_late_annual_report_and_later_corrections_cannot_rewrite_the_signal(tmp_path, capsys):
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    daily["securities"]["600083"]["listing"] = "2015-01-05"
    version = _version(tmp_path, capsys, daily)
    packet = json.loads(SAMPLE.read_text())
    original = dict(packet["events"][0], listing="2015-01-05", effective="2017-11-15",
                    published="2017-11-08", document="prior")
    annual = dict(original, effective="2023-12-31", basis="filing", document="annual",
                  value=40000, published="2024-04-30")
    packet["events"] = [
        dict(annual, version=2, document="corrected", published="2024-05-06T16:00:01+08:00", value=50000),
        dict(original, effective="2024-05-08", document="future", value=60000),
        dict(original, effective="2024-03-31", basis="retrospective", document="estimate",
             published=None, version=None, value=70000),
        original, annual,
    ]
    for day in ("2024-04-29", "2024-04-30", "2024-05-06", "2024-05-07"):
        stock = _query(tmp_path, capsys, version, packet, day)["symbols"]["600083"]
        assert stock["events"]["total_shares"]["document"] == {
            "2024-04-29": "prior", "2024-04-30": "prior", "2024-05-06": "annual", "2024-05-07": "corrected",
        }[day]
        if day != "2024-04-29":
            assert stock["raw_close"] is stock["total_market_cap"] is None


def _reported_packet():
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    package = json.loads((EXAMPLES / "init-packs/universe.json").read_text())
    package.update(calendar=daily["calendar"], collected_at=daily["collected_at"])
    package["securities"] = {
        symbol: {k: v for k, v in info.items() if k not in ("listing_announced_at", "first_trade", "last_trade")}
        for symbol, info in daily["securities"].items() if symbol in ("600083", "000004")
    }
    package["securities"]["000004"]["delisting_announced_at"] = None
    package["units"]["circulating_a_shares"] = "shares"
    package["observations"] = [
        {"symbol": symbol, "date": "2024-04-29", "field": field, "value": value,
         "available_at": "2024-04-30T09:00:00+08:00"}
        for symbol, field, value in [
            ("600083", "total_shares", 10001), ("600083", "total_market_cap", "200019.99"),
            ("600083", "circulating_a_shares", 9000), ("000004", "total_market_cap", "52000"),
        ]
    ]
    return package


def _reported(tmp_path, capsys):
    return _publish_reported(tmp_path, capsys, _reported_packet())


def _publish_reported(tmp_path, capsys, package):
    raw = json.dumps(package).encode()
    (tmp_path / "universe.json").write_bytes(raw)
    plan = json.loads((EXAMPLES / "init-packs/synthetic.json").read_text())
    pack = plan["packs"]["universe"][0]
    pack["sources"][0].update(sha256=sha256(raw).hexdigest(), bytes=len(raw))
    scope = {k: package[k] for k in ("schema", "data_kind", "calendar", "securities", "units")}
    pack["scope_sha256"] = sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps(plan))
    report = data_report(tmp_path, capsys, "init-packs", "--pack", "universe", "--catalog", catalog)
    return report["packs"]["universe"][0]["version_id"]


def test_reported_snapshot_is_only_an_explicit_separate_audit_not_a_backfill(tmp_path, capsys):
    version, reported = _version(tmp_path, capsys), _reported(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_text())
    packet["events"] = packet["events"][:3]
    report = _query(tmp_path, capsys, version, packet, "2024-04-29", "--reported-version", reported)
    assert report["symbols"]["000004"]["total_market_cap"] is None
    assert report["symbols"]["600083"]["total_market_cap"] == "200020"
    audit = report["review_only"]
    assert audit["version_id"] == reported and audit["decision_input"] is False
    assert audit["symbols"]["000004"]["total_market_cap"]["difference"] is None
    comparison = audit["symbols"]["600083"]
    assert comparison["total_shares"]["difference"] == "0"
    assert comparison["total_market_cap"]["difference"] == "0.01"
    assert comparison["circulating_a_shares"]["difference"] == "-1000"


def test_zero_total_and_incoherent_float_are_visible_but_not_usable(tmp_path, capsys):
    version = _version(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_text())
    packet["events"][1]["value"] = 11000
    packet["events"][3]["value"] = 0
    stocks = _query(tmp_path, capsys, version, packet)["symbols"]
    assert stocks["600083"]["total_market_cap"] == "200020"
    assert stocks["600083"]["circulating_a_shares"] is None
    assert stocks["600083"]["reasons"]["circulating_a_shares"] == "exceeds_total_shares"
    assert stocks["000004"]["events"]["total_shares"]["value"] == 0
    assert stocks["000004"]["total_market_cap"] is stocks["000004"]["total_shares"] is None
    assert stocks["000004"]["reasons"]["total_shares"] == "nonpositive_total_shares"


def test_declared_gap_counts_do_not_shrink_the_denominator(tmp_path, capsys):
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    daily["daily"][0]["available_at"] = "2024-04-29T16:00:01+08:00"
    daily["securities"]["600083"]["listing_announced_at"] = None
    version = _version(tmp_path, capsys, daily)
    packet = json.loads(SAMPLE.read_text())
    report = _query(tmp_path, capsys, version, packet)
    assert report["symbols"]["000004"]["raw_close"] is None
    assert report["unresolved_listings"] == ["600083"]
    assert report["effective_count"] == 2 and report["reconstructed_count"] == 0
    assert report["missing_market_cap"] == ["000004"]
    packet["collected_at"] = "2024-04-30T17:00:00+08:00"
    stale = _query(tmp_path, capsys, version, packet, "2024-05-06")
    assert stale["symbols"]["000004"]["total_shares"] is None
    assert stale["symbols"]["000004"]["reasons"]["total_shares"] == "stale_event_snapshot"


def test_unverified_backfill_not_a_share_event_and_no_lookahead(tmp_path, capsys):
    version = _version(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_text())
    packet["events"] = [
        dict(packet["events"][0], basis="retrospective", version=None, published=None),
        dict(packet["events"][3], published="2024-04-29T08:00:00Z", received_at=None),
    ]
    report = _query(tmp_path, capsys, version, packet)
    assert report["symbols"]["600083"]["total_market_cap"] is None
    assert report["symbols"]["000004"]["total_market_cap"] == "50000"
    assert report["excluded_basis"] == ["retrospective"]
    assert "new-listing" not in json.dumps(report)
    packet["events"][0]["received_at"] = "2026-01-01T00:00:00Z"
    _query(tmp_path, capsys, version, packet, code=2)


def test_35_reported_gaps_and_ten_controls_by_public_cli_synthetic(tmp_path, capsys):
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    packet = json.loads(SAMPLE.read_text())
    package = json.loads((EXAMPLES / "init-packs/universe.json").read_text())
    package.update(calendar=daily["calendar"], collected_at=daily["collected_at"], observations=[], securities={})
    identity = daily["securities"]["600083"]
    price, status, change = daily["daily"][1], daily["status"][1], packet["events"][0]
    daily.update(securities={}, daily=[], status=[])
    packet["events"] = []
    for index in range(45):
        symbol = f"601{index:03}"
        daily["securities"][symbol] = identity
        daily["daily"].append(dict(price, symbol=symbol))
        daily["status"].append(dict(status, symbol=symbol))
        packet["events"].extend([
            dict(change, symbol=symbol, value=100 + index),
            dict(change, symbol=symbol, published="2024-04-30", version=2, document="later", value=1000),
        ])
        if index < 10:
            package["securities"][symbol] = {k: v for k, v in identity.items()
                                             if k not in ("listing_announced_at", "first_trade", "last_trade")}
            for field, value in (("total_shares", 100 + index), ("total_market_cap", str(2000 + 20 * index))):
                package["observations"].append(dict(symbol=symbol, date="2024-04-29", field=field,
                                                    value=value, available_at="2024-04-29T16:00:00+08:00"))
    version = _version(tmp_path, capsys, daily)
    reported = _publish_reported(tmp_path, capsys, package)
    report = _query(tmp_path, capsys, version, packet, "2024-04-29", "--reported-version", reported)
    assert report["reconstructed_count"] == 45 and report["symbols"]["601044"]["total_market_cap"] == "2880"
    audit = report["review_only"]
    assert audit["caps_without_reference"] == 35
    assert audit["exact_cap_matches"] == 10 and audit["exact_total_share_matches"] == 10
    assert "later" not in json.dumps(report)


def test_capital_is_operator_only_and_never_reads_managed_files_as_events(tmp_path, capsys):
    version = _version(tmp_path, capsys)
    private = tmp_path / "PrajnaData" / "other.json"
    private.write_bytes(SAMPLE.read_bytes())
    error = data_report(tmp_path, capsys, "capital", *_args(version, private), code=2)
    assert "managed" in error["error"]
    for module, extra in (("prajna_core.discovery", []), ("prajna_core.data", ["--version", version])):
        result = module_cli(module, "capital", *_args(version), *extra, cwd=tmp_path, env=offline_env(tmp_path))
        assert result.returncode == 2 and "600083" not in result.stdout + result.stderr


@pytest.mark.parametrize("change", [
    {"listing": "2010-01-01"}, {"field": "float_shares"}, {"value": True}, {"value": 1.0},
    {"version": 2}, {"published": "2024-02-30"}, {"received_at": "2024-04-25T10:00:00+08:00"},
    {"basis": "filing", "published": "2024-04-29"}, {"basis": "estimate"}, {"published": None},
])
def test_reject_ambiguous_or_unproven_sources(tmp_path, capsys, change):
    version = _version(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_text())
    packet["events"][0].update(change)
    assert "symbols" not in _query(tmp_path, capsys, version, packet, code=2)


def test_pinned_units_permissions_and_ambiguous_chains(tmp_path, capsys):
    version = _version(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_text())
    for invalid in (
        dict(packet, data_kind="real"), dict(packet, license=dict(packet["license"], scope="unknown")),
        dict(packet, units=dict(packet["units"], total_shares="lots")),
        dict(packet, events=[*packet["events"], packet["events"][0]]),
        dict(packet, events=[*packet["events"], dict(packet["events"][0], version=2, document="same-day")]),
    ):
        _query(tmp_path, capsys, version, invalid, code=2)
    args = _args(version)
    args[5] = "0" * 64
    assert "digest" in data_report(tmp_path, capsys, "capital", *args, code=2)["error"]
    for closed in ("2024-05-01", "2024-05-09"):
        _query(tmp_path, capsys, version, packet, closed, code=2)


def test_raw_close_exact_through_full_catalog_precision(tmp_path, capsys):
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    price = "0.123456789012"
    daily["daily"][1].update(open=price, low=price, close=price, high=price, amount="24.6913578024")
    version = _version(tmp_path, capsys, daily)
    packet = json.loads(SAMPLE.read_text())
    packet["events"][0]["value"] = 9223372036854775807
    report = _query(tmp_path, capsys, version, packet)
    assert report["symbols"]["600083"]["total_market_cap"] == "1138687895533160744.889361032684"


def _event_options(version, path):
    options = ["init-packs", "--pack", "universe", "--local-share-events", path,
               "--directory-version", version, "--sha256", sha256(path.read_bytes()).hexdigest(),
               "--input-source", "prajna-invented-events", "--archive-reference", "fixture-v1",
               "--expect-data-kind", "synthetic"]
    return options


def test_publish_events_separately_from_optional_report_and_reopen_without_input(tmp_path, capsys):
    version, reported = _version(tmp_path, capsys), _reported(tmp_path, capsys)
    path = tmp_path / "events"
    path.write_bytes(SAMPLE.read_bytes())
    options = _event_options(version, path)
    preview = data_report(tmp_path, capsys, *options, "--preview")
    assert preview["status"] == "planned" and preview["requests"] == 0
    assert preview["plan"]["directory_version"] == version
    assert preview["plan"]["source"] == "prajna-invented-events"
    assert "event_version" not in preview and "10001" not in json.dumps(preview)
    approval = ["--execute", "--confirm-private-archive", preview["plan_id"]]
    result = data_report(tmp_path, capsys, *options, *approval)
    assert result["status"] == "recorded" and result["data_kind"] == "synthetic"
    assert result["original_events"] == 5 and result["revisions"] == 0
    assert result["event_coverage_verified"] is False and result["decision_ready"] is False
    assert result["event_version"] not in {reported, version}
    assert data_report(tmp_path, capsys, *options, *approval) == result
    path.unlink()
    again = data_report(tmp_path, capsys, "init-packs", "--pack", "universe",
                        "--event-version", result["event_version"], "--offline")
    assert "reported_reference" not in again and again["event_version"] == result["event_version"]
    paired = data_report(tmp_path, capsys, "init-packs", "--pack", "universe",
                         "--event-version", result["event_version"], "--offline", "--reported-version", reported)
    assert paired.pop("reported_reference")["version_id"] == reported
    assert paired == result


@pytest.mark.parametrize("case", ["bad_digest", "unlicensed", "wrong_origin", "wrong_kind", "wrong_listing",
                                  "retrospective_only", "missing_original", "wrong_basis", "bad_grant"])
def test_event_publication_rejects_unverified_input_without_archiving(tmp_path, capsys, case):
    version = _version(tmp_path, capsys)
    path = tmp_path / "events"
    packet = json.loads(SAMPLE.read_text())
    if case == "unlicensed":
        packet["license"]["scope"] = "inspect_only"
    elif case == "wrong_listing":
        packet["events"][0]["listing"] = "2023-01-01"
    elif case == "retrospective_only":
        packet["events"] = [{**packet["events"][0], "basis": "retrospective", "version": None, "published": None}]
    elif case == "missing_original":
        packet["events"][0]["version"] = 2
    elif case == "wrong_basis":
        packet = json.loads((EXAMPLES / "init-packs/universe.json").read_text())
    path.write_text(json.dumps(packet))
    options = _event_options(version, path)
    if case == "bad_digest":
        options[options.index("--sha256") + 1] = "0" * 64
    elif case == "wrong_origin":
        options[options.index("--input-source") + 1] = "different"
    elif case == "wrong_kind":
        options[options.index("--expect-data-kind") + 1] = "real"
    store = tmp_path / "PrajnaData"
    before = set(store.rglob("*"))
    if case == "bad_grant":
        data_report(tmp_path, capsys, *options, "--execute", "--confirm-private-archive", "a" * 64, code=2)
    else:
        data_report(tmp_path, capsys, *options, "--preview", code=2)
    assert set(store.rglob("*")) == before


def test_original_correction_and_reference_digest_independent(tmp_path, capsys):
    from prajna_core.data.share_publication import read_share_publication

    version = _version(tmp_path, capsys)
    path = tmp_path / "events"
    packet = json.loads(SAMPLE.read_text())
    packet["events"].append(dict(packet["events"][0], version=2, value=10004,
                                 published="2024-04-30", document="amended"))
    path.write_text(json.dumps(packet))
    opts = _event_options(version, path)
    preview = data_report(tmp_path, capsys, *opts, "--preview")
    created = data_report(tmp_path, capsys, *opts, "--execute", "--confirm-private-archive", preview["plan_id"])
    root = tmp_path / "PrajnaData"
    report, original = read_share_publication(root, created["event_version"])
    assert original == packet and report["revisions"] == 1
    assert "10004" not in json.dumps(report) and "amended" not in json.dumps(report)
    verify = ("init-packs", "--pack", "universe", "--event-version", created["event_version"], "--offline")
    data_report(tmp_path, capsys, *verify, "--reported-version", version, code=2)
    reference = _reported(tmp_path, capsys)
    paired = data_report(tmp_path, capsys, *verify, "--reported-version", reference)
    assert paired["event_version"] == created["event_version"]
    from prajna_core.data.market_versions import read_version_manifest

    manifest = read_version_manifest(root, reference)
    pin = next(part["sha256"] for part in manifest["partitions"] if part["table"] == "observations")
    (root / "market_data" / "daily_parquet" / pin[:2] / pin).write_bytes(b"corrupt")
    data_report(tmp_path, capsys, *verify, "--reported-version", reference, code=2)
    assert data_report(tmp_path, capsys, *verify) == created
    source = created["event_sha256"]
    (root / "market_data" / "universe_sources" / source[:2] / source).write_bytes(b"corrupt")
    data_report(tmp_path, capsys, *verify, code=2)


def _pin_events(root, capsys):
    options = _event_options(_version(root, capsys), SAMPLE)
    plan = data_report(root, capsys, *options, "--preview")
    return data_report(root, capsys, *options, "--execute", "--confirm-private-archive", plan["plan_id"])


def test_versioned_event_diagnostics_never_project_a_pit_series(tmp_path, capsys):
    pinned = _pin_events(tmp_path, capsys)
    args = ("diagnose", "--event-version", pinned["event_version"], "--fields", "total_shares",
            "free_float_shares", "--symbols", "600083", "--start", "2024-04-29", "--end", "2024-04-30")
    report = data_report(tmp_path, capsys, *args, "--purpose", "review")
    assert report["publication"]["schema"] == "cn-share-events-v1"
    assert report["quality_scope"] == "original_event_evidence_only"
    assert report["data_kind"] == "synthetic" and not report["decision_ready"]
    fields = report["symbols"]["600083"]
    original, following = fields["total_shares"]["by_date"].values()
    assert original["quality"] == "PASS" and original["available_at"] == pinned["collected_at"]
    assert following["availability"] == "UNAVAILABLE" and fields["free_float_shares"]["availability"] == "RESERVED"
    assert "10001" not in json.dumps(report) and "new-listing" not in json.dumps(report)
    decision = data_report(tmp_path, capsys, *args)
    item = decision["symbols"]["600083"]["total_shares"]
    assert item["quality"] == "BLOCKED" and item["reason"] == "original_event_only"
    assert item["available_through"] is None
    data_report(tmp_path, capsys, "diagnose", "--event-version", pinned["directory_version"],
                "--fields", "total_shares", "--symbols", "600083", code=2)


def test_share_version_storage_graph_keeps_original_and_directory(tmp_path, capsys):
    pinned = _pin_events(tmp_path, capsys)
    report = data_report(tmp_path, capsys, "storage", "space")
    assert report["receipt_versions"][pinned["event_version"]] == [pinned["directory_version"]]
    target = tmp_path / "copy"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", target)
    copy = data_report(tmp_path, capsys, "init-packs", "--data-root", target, "--pack", "universe",
                       "--event-version", pinned["event_version"], "--offline")
    assert copy == pinned
    sha = pinned["event_sha256"]
    (target / "market_data" / "universe_sources" / sha[:2] / sha).unlink()
    data_report(tmp_path, capsys, "storage", "space", "--data-root", target, code=2)


def _report_options(version, path):
    return ["init-packs", "--pack", "universe", "--local-share-report", path,
            "--directory-version", version, "--sha256", sha256(path.read_bytes()).hexdigest(),
            "--input-source", "synthetic-universe", "--archive-reference", "fixture-v1",
            "--expect-data-kind", "synthetic"]


def test_local_report_needs_no_catalog_and_only_generates_a_reported_version(tmp_path, capsys):
    original = _pin_events(tmp_path, capsys)
    path = tmp_path / "local-report"
    path.write_text(json.dumps(_reported_packet()))
    args = _report_options(original["directory_version"], path)
    plan = data_report(tmp_path, capsys, *args, "--preview")
    assert plan["scope"] == "share_report_publication_v1" and plan["requests"] == 0
    data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", original["plan_id"], code=2)
    report = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"])
    assert report["basis"] == "reported_snapshot" and "event_version" not in report
    assert not report["decision_input"] and report["source_assurance"] == "declaration_only"
    paired = data_report(tmp_path, capsys, "init-packs", "--pack", "universe", "--offline",
                         "--event-version", original["event_version"], "--reported-version", report["version_id"])
    assert paired["reported_reference"]["decision_input"] is False
    assert paired["event_version"] == original["event_version"]
    stats = data_report(tmp_path, capsys, "diagnose", "--version", report["version_id"],
                       "--fields", "total_shares", "--symbols", "600083", "--purpose", "decision")
    assert stats["symbols"]["600083"]["total_shares"]["reason"] == "reported_snapshot_only"
    data_report(tmp_path, capsys, "init-packs", "--pack", "universe", "--offline",
                "--event-version", report["version_id"], code=2)


@pytest.mark.parametrize("change", ["wrong_symbol", "wrong_source", "wrong_license", "future", "units", "basis"])
def test_report_permission_and_scope_checked_before_publication(tmp_path, capsys, change):
    version = _version(tmp_path, capsys)
    report = _reported_packet()
    if change == "wrong_symbol":
        report["securities"]["600083"]["listing"] = "2022-11-15"
    elif change == "wrong_source":
        report["source"] = "different-vendor"
    elif change == "wrong_license":
        report["license"]["reference"] = "other-grant"
    elif change == "future":
        report["observations"][0]["available_at"] = "2026-04-30T09:00:00+08:00"
    elif change == "units":
        report["units"]["total_shares"] = "lots"
    else:
        report["price_basis"] = "reconstructed"
    path = tmp_path / "report"
    path.write_text(json.dumps(report))
    store = tmp_path / "PrajnaData"
    before = set(store.rglob("*"))
    data_report(tmp_path, capsys, *_report_options(version, path), "--preview", code=2)
    assert set(store.rglob("*")) == before


def _replay(packet, source):
    # Deliberately relabel invented inputs to test policy; not provider evidence.
    return dict(packet, data_kind="replay", source=source, license=dict(packet["license"], reference="archive-id"))


def _catalog_path(root, name, packet):
    from prajna_core.contracts.schema import digest

    raw = json.dumps(packet).encode()
    (root / "packet").write_bytes(raw)
    scope = {k: packet[k] for k in ("schema", "data_kind", "calendar", "securities", "units")}
    source = {"source": packet["source"], "file": "packet", "bytes": len(raw), "sha256": sha256(raw).hexdigest()}
    plan = {"schema": "pack-plan-v1", "data_kind": packet["data_kind"],
            "packs": {name: [{"scope_sha256": digest(scope), "sources": [source]}]}}
    path = root / "plan"
    path.write_text(json.dumps(plan))
    return path


def _catalog_version(root, capsys, name, packet):
    path = _catalog_path(root, name, packet)
    report = data_report(root, capsys, "init-packs", "--pack", name, "--catalog", path)
    version = report["packs"][name][0]["version_id"]
    assert data_report(root, capsys, "version", "--version", version)["status"] == "recorded"
    return version


@pytest.mark.parametrize("pack", ["daily", "universe"])
@pytest.mark.parametrize("invalid", ["reserved", "fixture_license", "placeholder", "future", "quarantined", None])
def test_previous_versions_do_not_bypass_share_origin_checks(tmp_path, capsys, pack, invalid):
    daily = _replay(json.loads((EXAMPLES / "directory-synthetic.json").read_text()), "archive-directory")
    report = _replay(_reported_packet(), "archive-report")
    suspect = daily if pack == "daily" else report
    if invalid == "reserved":
        suspect["source"] = "Prajna-Invented-Intervals" if pack == "daily" else "Synthetic-Universe"
    elif invalid == "fixture_license":
        suspect["license"]["reference"] = "Fixture-v1"
    elif invalid == "placeholder":
        suspect["license"]["reference"] = "unverified"
    elif invalid == "future":
        suspect["collected_at"] = "9998-01-01T12:00:00+08:00"
    elif invalid == "quarantined":
        suspect["source"] = "quarantined"
    version = _catalog_version(tmp_path, capsys, "daily", daily)
    path = tmp_path / "notices"
    path.write_text(json.dumps(_replay(json.loads(SAMPLE.read_text()), "archive-notices")))
    opts = [*_event_options(version, path)[:-6], "--input-source", "archive-notices",
            "--archive-reference", "archive-id", "--expect-data-kind", "replay"]
    if invalid and pack == "daily":
        data_report(tmp_path, capsys, *opts, "--preview", code=2)
        return
    plan = data_report(tmp_path, capsys, *opts, "--preview")
    event = data_report(tmp_path, capsys, *opts, "--execute", "--confirm-private-archive", plan["plan_id"])
    stored = _catalog_version(tmp_path, capsys, "universe", report)
    args = ("init-packs", "--pack", "universe", "--event-version", event["event_version"], "--offline")
    result = data_report(tmp_path, capsys, *args, "--reported-version", stored, code=2 if invalid else 0)
    if not invalid:
        assert result["reported_reference"]["decision_input"] is False
    assert data_report(tmp_path, capsys, *args) == event


@pytest.mark.parametrize("kind", ["report", "event"])
def test_unwritable_receipts_cannot_publish_a_new_share_version(tmp_path, capsys, kind):
    version = _version(tmp_path, capsys)
    lake = tmp_path / "PrajnaData" / "market_data"
    path = tmp_path / "packet"
    path.write_text(json.dumps(_reported_packet()))
    opts = _report_options(version, path) if kind == "report" else _event_options(version, SAMPLE)
    plan = data_report(tmp_path, capsys, *opts, "--preview")
    execute = [*opts, "--execute", "--confirm-private-archive", plan["plan_id"]]
    blocker = lake / "pack_receipts"
    blocker.write_text("occupied")
    before = set(lake.rglob("*"))
    data_report(tmp_path, capsys, *execute, code=2)
    assert set(lake.rglob("*")) == before
    blocker.unlink()
    result = data_report(tmp_path, capsys, *execute)
    assert result["status"] == "recorded" and data_report(tmp_path, capsys, *execute) == result


@pytest.mark.parametrize("kind", ["report", "event"])
def test_interrupted_share_publication_stays_pending_until_final_marker(tmp_path, capsys, kind):
    version = _version(tmp_path, capsys)
    lake = tmp_path / "PrajnaData" / "market_data"
    path = tmp_path / "packet"
    path.write_text(json.dumps(_reported_packet()))
    opts = _report_options(version, path) if kind == "report" else _event_options(version, SAMPLE)
    plan = data_report(tmp_path, capsys, *opts, "--preview")
    execute = [*opts, "--execute", "--confirm-private-archive", plan["plan_id"]]
    # Interrupt a payload write, after recording the operator's exact authorization.
    group = "daily_sources" if kind == "report" else "universe_sources"
    shard = lake / group / plan["plan"]["sha256"][:2]
    shard.parent.mkdir(exist_ok=True)
    shard.write_text("occupied")
    data_report(tmp_path, capsys, *execute, code=2)
    shard.unlink()
    stats = data_report(tmp_path, capsys, "storage", "space")
    assert stats["pending_share_plans"] == [plan["plan_id"]]
    assert set(stats["version_inputs"]) == {version}
    assert data_report(tmp_path, capsys, "version", "--version", version)["status"] == "recorded"
    result = data_report(tmp_path, capsys, *execute)
    assert data_report(tmp_path, capsys, "storage", "space")["pending_share_plans"] == []
    approval = result["approval_id"]
    receipt = lake / "pack_receipts" / approval[:2] / approval
    receipt.write_bytes(b"damaged")
    if kind == "report":
        data_report(tmp_path, capsys, "version", "--version", result["version_id"], code=2)
    else:
        data_report(tmp_path, capsys, "init-packs", "--pack", "universe", "--event-version", result["event_version"],
                    "--offline", code=2)
    data_report(tmp_path, capsys, *execute, code=2)


@pytest.mark.parametrize("damage", ["manifest", "source", "partition"])
def test_bound_report_requires_own_directory_even_with_equivalent_event_dimensions(tmp_path, capsys, damage):
    original = _pin_events(tmp_path, capsys)
    legacy = _reported(tmp_path, capsys)
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    daily["daily"][0]["turnover"] = "0.011"
    other = _version(tmp_path, capsys, daily)
    assert other != original["directory_version"]
    report = tmp_path / "local-report"
    report.write_text(json.dumps(_reported_packet()))
    opts = _report_options(other, report)
    plan = data_report(tmp_path, capsys, *opts, "--preview")
    record = data_report(tmp_path, capsys, *opts, "--execute", "--confirm-private-archive", plan["plan_id"])
    bound = record["version_id"]
    check = ("init-packs", "--pack", "universe", "--offline", "--event-version", original["event_version"])
    inspect = ("diagnose", "--version", bound, "--symbols", "600083", "--fields", "total_shares")
    assert data_report(tmp_path, capsys, *check, "--reported-version", bound)["event_version"] == original["event_version"]
    assert data_report(tmp_path, capsys, *inspect)["version_id"] == bound
    lake = tmp_path / "PrajnaData" / "market_data"
    manifest = lake / "daily_versions" / other[:2] / other
    info = json.loads(manifest.read_text())
    if damage == "manifest":
        manifest.unlink()
    elif damage == "source":
        source = info["package_sha256"]
        (lake / "daily_sources" / source[:2] / source).write_bytes(b"corrupt")
    else:
        part = next(p["sha256"] for p in info["partitions"] if p["table"] == "daily" and p["date"] == "2024-04-29")
        (lake / "daily_parquet" / part[:2] / part).unlink()
    data_report(tmp_path, capsys, "version", "--version", bound, code=2)
    data_report(tmp_path, capsys, *inspect, code=2)
    data_report(tmp_path, capsys, *check, "--reported-version", bound, code=2)
    assert data_report(tmp_path, capsys, *check) == original
    assert data_report(tmp_path, capsys, *check, "--reported-version", legacy)["reported_reference"]["version_id"] == legacy
    assert data_report(tmp_path, capsys, "version", "--version", legacy)["status"] == "recorded"


def test_generic_update_cannot_strip_a_bound_report_approval(tmp_path, capsys):
    original = _pin_events(tmp_path, capsys)
    report = _reported_packet()
    report["observations"].append(dict(report["observations"][0], date="2024-04-30", value=10002))
    legacy = _catalog_version(tmp_path, capsys, "universe", report)
    path = tmp_path / "packet"
    opts = _report_options(original["directory_version"], path)
    plan = data_report(tmp_path, capsys, *opts, "--preview")
    first = data_report(tmp_path, capsys, *opts, "--execute", "--confirm-private-archive", plan["plan_id"])
    bound = first["version_id"]
    assert bound != legacy

    # Same bytes at both bases; revise only the second day so a composite
    # would otherwise inherit the first day's partition without its approval.
    report["collected_at"] = "2024-05-09T17:00:00+08:00"
    report["observations"][-1].update(available_at="2024-05-09T10:00:00+08:00", value=10003)
    catalog = _catalog_path(tmp_path, "universe", report)
    command = ("update-packs", "--pack", "universe", "--as-of", report["collected_at"], "--base")
    recheck = ("--recheck", "2024-04-30", "2024-04-30")
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    for options in (recheck, ("--enqueue",), ("--monthly",), ("--schedule-at", report["collected_at"])):
        denied = data_report(tmp_path, capsys, *command, bound, "--catalog", catalog, *options, code=2)
        assert "--local-share-report" in denied["error"] and "version_id" not in denied
    denied = data_report(tmp_path, capsys, *command, bound, "--catalog", tmp_path / "absent", code=2)
    assert "--local-share-report" in denied["error"]
    assert not data_report(tmp_path, capsys, "update-jobs", "list")["subscriptions"]
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before

    legacy_update = data_report(tmp_path, capsys, *command, legacy, "--catalog", catalog, *recheck)
    assert legacy_update["change_count"] == 1 and legacy_update["version_id"] != legacy
    revised = _report_options(original["directory_version"], path)
    plan = data_report(tmp_path, capsys, *revised, "--preview")
    second = data_report(tmp_path, capsys, *revised, "--execute", "--confirm-private-archive", plan["plan_id"])
    assert second["approval_id"] != first["approval_id"] and second["version_id"] != bound
    pair = ("init-packs", "--pack", "universe", "--offline", "--event-version", original["event_version"],
            "--reported-version")
    assert data_report(tmp_path, capsys, *pair, bound)["reported_reference"]["version_id"] == bound
    pin = first["approval_id"]
    (tmp_path / "PrajnaData" / "market_data" / "pack_receipts" / pin[:2] / pin).unlink()
    data_report(tmp_path, capsys, *pair, bound, code=2)
    data_report(tmp_path, capsys, "diagnose", "--version", bound, "--symbols", "600083",
                "--fields", "total_shares", code=2)
    for version in (second["version_id"], legacy, legacy_update["version_id"]):
        assert data_report(tmp_path, capsys, *pair, version)["reported_reference"]["version_id"] == version


def test_short_lived_share_commands_do_not_start_parallel_parquet_reads(tmp_path, capsys, monkeypatch):
    """Arrow 26 on macOS may stall at process exit even after writing valid CLI JSON."""
    import pyarrow.parquet as pq

    original = pq.ParquetFile.read
    modes = []

    def observed_read(reader, *args, **kwargs):
        modes.append(kwargs.get("use_threads", True))
        return original(reader, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read", observed_read)
    event = _pin_events(tmp_path, capsys)
    path = tmp_path / "report"
    path.write_text(json.dumps(_reported_packet()))
    opts = _report_options(event["directory_version"], path)
    plan = data_report(tmp_path, capsys, *opts, "--preview")
    publication = data_report(tmp_path, capsys, *opts, "--execute", "--confirm-private-archive", plan["plan_id"])
    bound = publication["version_id"]
    pair = data_report(tmp_path, capsys, "init-packs", "--pack", "universe", "--offline",
                       "--event-version", event["event_version"], "--reported-version", bound)
    assert pair["reported_reference"]["version_id"] == bound
    for flag, pin in (("--event-version", event["event_version"]), ("--version", bound)):
        info = data_report(tmp_path, capsys, "diagnose", flag, pin, "--fields", "total_shares",
                           "--symbols", "600083", "--purpose", "review")
        assert info["data_kind"] == "synthetic"
    legacy = _reported(tmp_path, capsys)
    data_report(tmp_path, capsys, "init-packs", "--pack", "universe", "--offline",
                "--event-version", event["event_version"], "--reported-version", legacy)
    assert modes and not any(modes)
