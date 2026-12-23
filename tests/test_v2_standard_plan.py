"""Governed Standard front door: one scoped plan, no hidden provider work."""

import json
from hashlib import sha256

import pytest
from cli_helpers import data_report, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXAMPLES = repo_root() / "examples"
DAYS = ("2024-04-29", "2024-04-30")
RANGE = ("--start", DAYS[0], "--end", DAYS[-1])
FIXTURE_GRANTS = ("--stock-archive-reference", "fixture-v1", "--etf-archive-reference", "fixture-v1")


@pytest.fixture(autouse=True)
def disallow_source_workers(monkeypatch):
    from prajna_core.data import acquisition

    def prohibited(*_args, **_kwargs):
        pytest.fail("A prepared Standard scope must never make a provider request")

    monkeypatch.setattr(acquisition, "collect_sdk", prohibited)


def _stock_day_packet():
    def table(field_string, data):
        return {"fields": field_string.split(","), "rows": data, "error_code": "0"}

    return {
        "calendar": table("calendar_date,is_trading_day", [[d, "1"] for d in DAYS]),
        "directory": table("code,code_name,ipoDate,outDate,type,status",
                           [["sh.600083", "Invented retired", "2010-01-05", "2024-05-07", "1", "0"]]),
        "bars": {day: table(
            "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,"
            "pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST",
            [[day, "sh.600083", "10", "11", "8", "9", "9", "100", "950", "3", "0.25", "1",
              "", "", "", "", "", "0"]],
        ) for day in DAYS},
    }


@pytest.fixture
def captures(tmp_path):
    stock = tmp_path / "invented-stock"
    stock.write_text(json.dumps(_stock_day_packet()))
    etf = tmp_path / "invented-prices"
    etf.write_bytes((EXAMPLES / "sdk-daily-synthetic.json").read_bytes())
    paths = stock, etf
    hashes = [sha256(p.read_bytes()).hexdigest() for p in paths]
    args = ("init-packs", "--standard-source", "synthetic-baostock-sdk", *RANGE,
            "--etf-symbols", "513300", "511260", "518880", "--synthetic-sha256", *hashes)
    return args, paths


def test_standard_plan_estimates_native_roles_and_never_requests_or_writes(tmp_path, capsys):
    args = ("init-packs", "--standard-source", "baostock-public-daily", *RANGE,
            "--etf-symbols", "513300", "511260", "518880")
    report = data_report(tmp_path, capsys, *args, "--preview")
    assert report["status"] == "planned" and report["requests"] == 0 and report["data_kind"] == "real"
    assert report["plan"]["scope"] == "standard_acquisition_plan_v1"
    assert report["plan"]["etf_symbols"] == ["511260", "513300", "518880"]
    assert report["plan"]["limits"] == {"max_seconds": 180, "max_data_queries": 64, "concurrency": 1}
    assert report["estimate"]["native_max_data_queries"] == 52
    assert report["plan"]["components"]["daily"]["upstream"] == "all_security_directory_and_daily_all_a"
    assert report["plan"]["components"]["etf"]["upstream"] == "exact_etfs"
    assert report["plan"]["components"]["etf"]["archive"] is None
    assert not report["real_coordinated_execution_supported"] and not report["standard_handoff_issued"]
    assert not (tmp_path / "PrajnaData").exists()


def test_one_confirmed_fixture_plan_gives_independent_exact_packs_and_offline_replay(tmp_path, capsys, captures):
    args, paths = captures
    preview = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, "--preview")
    pins = ("--confirm-private-archive", preview["plan_id"])
    execute = (*args, *FIXTURE_GRANTS, *pins, "--execute", "--synthetic-sdk", *paths)
    result = data_report(tmp_path, capsys, *execute, code=3)
    assert result["status"] == "partial" and result["requests"] == 0 and not result["standard_handoff_issued"]
    assert result["packages"]["share_events"]["reason"] == "independent_share_event_evidence_required"
    assert result["packages"]["share_report"]["reason"] == "separate_reported_share_reference_required"
    stock, etf = (result["packages"][name] for name in ("daily", "etf"))
    assert stock["available_through"] == etf["available_through"] == DAYS[-1]
    assert stock["status"] == "completed" and etf["status"] == "recorded"
    assert etf["securities"]["513300"]["missing_dates"] == []
    for path in paths:
        path.unlink()
    rerun = data_report(tmp_path, capsys, *execute, code=3)
    assert rerun["packages"]["daily"]["collection_id"] == stock["collection_id"]
    assert rerun["packages"]["etf"]["version_id"] == etf["version_id"] and rerun["requests"] == 0
    after = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    offline = ("--offline", "--stock-collection", stock["collection_id"], "--etf-price-version", etf["version_id"])
    replay = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *pins, *offline, code=3)
    assert replay["packages"]["daily"]["collection_id"] == stock["collection_id"]
    assert replay["packages"]["etf"]["version_id"] == etf["version_id"]
    assert replay["requests"] == 0 and not replay["decision_ready"]
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == after


def test_no_authorization_cannot_borrow_another_pack_or_widen_plan(tmp_path, capsys, captures):
    args, paths = captures
    only_etf = ("--etf-archive-reference", "fixture-v1")
    preview = data_report(tmp_path, capsys, *args, *only_etf, "--preview")
    bound = ("--confirm-private-archive", preview["plan_id"])
    # Turning on the other pack requires a new plan even for the same fixture grant.
    data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *bound, "--execute", "--synthetic-sdk", *paths, code=2)
    data_report(tmp_path, capsys, *args, *only_etf, *bound, "--query-budget", "65",
                "--execute", "--synthetic-sdk", *paths, code=2)
    assert not (tmp_path / "PrajnaData").exists()
    paths[0].unlink()
    result = data_report(tmp_path, capsys, *args, *only_etf, *bound, "--execute", "--synthetic-sdk", *paths, code=3)
    assert result["packages"]["daily"]["reason"] == "archive_permission_required"
    assert result["packages"]["etf"]["status"] == "recorded" and not result["standard_handoff_issued"]


def test_real_execute_replays_no_provider_or_implicit_equivalent(tmp_path, capsys):
    args = ("init-packs", "--standard-source", "baostock-public-daily", *RANGE, "--etf-symbols", "511260",
            "--stock-archive-reference", "test-planning-only-stock", "--etf-archive-reference", "test-planning-only-etf")
    plan = data_report(tmp_path, capsys, *args, "--preview")
    result = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"], code=3)
    assert result["packages"]["daily"]["reason"] == "real_shared_budget_execution_unavailable"
    assert result["packages"]["etf"]["reason"] == "real_shared_budget_execution_unavailable"
    assert result["requests"] == 0 and not (tmp_path / "PrajnaData").exists()


def test_exact_offline_invalid_input_does_not_hide_healthy_sibling_or_repair(tmp_path, capsys, captures):
    args, paths = captures
    preview = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, "--preview")
    pins = ("--confirm-private-archive", preview["plan_id"])
    result = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *pins, "--execute", "--synthetic-sdk", *paths, code=3)
    stock = result["packages"]["daily"]["collection_id"]
    etf = result["packages"]["etf"]["version_id"]
    original = data_report(tmp_path, capsys, "version", "--version", etf)["acquisition"]["capture_sha256"]
    corrupt = tmp_path / "PrajnaData/market_data/daily_sources" / original[:2] / original
    actual = corrupt.read_bytes()
    corrupt.unlink()
    result = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *pins, "--offline",
                         "--stock-collection", stock, "--etf-price-version", etf, code=3)
    assert result["packages"]["daily"]["collection_id"] == stock
    assert result["packages"]["etf"]["reason"] == "exact_reference_not_verified"
    assert result["requests"] == 0 and not corrupt.exists()
    corrupt.write_bytes(actual)
    snapshot = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    wrong = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *pins, "--offline",
                        "--stock-collection", stock, "--etf-price-version", stock, code=3)
    assert wrong["packages"]["daily"]["collection_id"] == stock
    assert wrong["packages"]["etf"]["reason"] == "exact_reference_not_verified"
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == snapshot


@pytest.mark.parametrize("mismatch", ["grant", "span", "etf_selection"])
def test_standard_checks_caller_scope_and_grants_before_opening_archive_payload(
        tmp_path, capsys, captures, monkeypatch, mismatch):
    from prajna_core.data import acquisition, capture_validation, market_versions

    args, paths = captures
    options = (*args, *FIXTURE_GRANTS)
    plan = data_report(tmp_path, capsys, *options, "--preview")
    saved = data_report(tmp_path, capsys, *options, "--execute", "--confirm-private-archive", plan["plan_id"],
                        "--synthetic-sdk", *paths, code=3)
    ids = ("--stock-collection", saved["packages"]["daily"]["collection_id"],
           "--etf-price-version", saved["packages"]["etf"]["version_id"])
    changes = list(options)
    if mismatch == "grant":
        for flag in ("--stock-archive-reference", "--etf-archive-reference"):
            changes[changes.index(flag) + 1] = "FIXTURE-V1"
    elif mismatch == "span":
        changes[changes.index("--end") + 1] = "2024-04-29"
    else:
        changes.remove("518880")
    seen = []
    read, verify, checked = acquisition.archived_pack, market_versions._verify, market_versions._checked

    def trace_source(root, fingerprint):
        seen.append(("read", fingerprint))
        return read(root, fingerprint)

    def trace_payload(lake, group, fingerprint):
        seen.append((group, fingerprint))
        return verify(lake, group, fingerprint)

    def trace_partition(lake, group, fingerprint):
        if group in ("daily_sources", "daily_parquet", "daily_clocks"):
            seen.append((group, fingerprint))
        return checked(lake, group, fingerprint)

    revised = data_report(tmp_path, capsys, *changes, "--preview")
    with monkeypatch.context() as patch:
        patch.setattr(acquisition, "archived_pack", trace_source)
        patch.setattr(capture_validation, "archived_pack", trace_source)
        patch.setattr(market_versions, "_verify", trace_payload)
        patch.setattr(market_versions, "_checked", trace_partition)
        result = data_report(tmp_path, capsys, *changes, "--offline", "--confirm-private-archive", revised["plan_id"],
                             *ids, code=3)
    assert result["requests"] == 0
    assert result["packages"]["etf"]["reason"] == "exact_reference_not_verified"
    if mismatch == "etf_selection":
        assert result["packages"]["daily"]["collection_id"] == ids[1]
        assert [fingerprint for kind, fingerprint in seen if kind == "read"] == [sha256(paths[0].read_bytes()).hexdigest()]
        # The mismatched ETF must not be verified at the raw-object layer either.
        assert sha256(paths[1].read_bytes()).hexdigest() not in [fingerprint for _, fingerprint in seen]
    else:
        assert result["packages"]["daily"]["reason"] == "exact_reference_not_verified"
        assert not seen


@pytest.mark.parametrize("flags", [("--query-budget", "0"), ("--source-time-budget", "181"),
                                   ("--stock-archive-reference", "fixture-v1"), ("--profile", "full")])
def test_kind_and_limit_conflicts_fail_before_any_plan_or_write(tmp_path, capsys, flags):
    args = ("init-packs", "--standard-source", "baostock-public-daily", *RANGE, "--etf-symbols", "511260")
    result = data_report(tmp_path, capsys, *args, *flags, "--preview", code=2)
    assert result["status"] == "error" and "plan_id" not in result
    assert not (tmp_path / "PrajnaData").exists()


def test_other_init_origins_do_not_accept_prepared_standard_authority(tmp_path, capsys):
    catalog = EXAMPLES / "init-packs/synthetic.json"
    result = data_report(tmp_path, capsys, "init-packs", "--catalog", catalog, "--preview", "--query-budget", "41",
                         code=2)
    assert result["status"] == "error"
    data_report(tmp_path, capsys, "init-packs", "--catalog", catalog, "--preview")
    assert not (tmp_path / "PrajnaData").exists()


def test_fixture_rejection_keeps_other_package_and_replays_only_corrected_input(tmp_path, capsys, captures):
    args, paths = captures
    plan = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, "--preview")
    inputs = (*args, *FIXTURE_GRANTS, "--confirm-private-archive", plan["plan_id"], "--execute",
              "--synthetic-sdk", *paths)
    original = paths[0].read_bytes()
    paths[0].write_bytes(b"wrong-fixture")
    deferred = data_report(tmp_path, capsys, *inputs, code=3)
    assert deferred["packages"]["daily"]["reason"] == "fixture_rejected"
    first = deferred["packages"]["etf"]["version_id"]
    paths[0].write_bytes(original)
    paths[1].unlink()
    recovered = data_report(tmp_path, capsys, *inputs, code=3)
    assert recovered["packages"]["daily"]["collection_id"]
    assert recovered["packages"]["etf"]["version_id"] == first
    assert recovered["requests"] == 0 and not recovered["standard_handoff_issued"]


@pytest.mark.parametrize(("blocked_package", "microsecond", "shared_prefix"), [
    pytest.param("daily", 0, False, id="daily"),
    pytest.param("etf", 0, False, id="etf"),
    pytest.param("daily", 497, True, id="daily-shared-prefix"),
    pytest.param("etf", 132, True, id="etf-shared-prefix"),
])
def test_package_archive_path_failure_does_not_skip_or_drop_healthy_sibling(
    tmp_path, capsys, captures, monkeypatch, blocked_package, microsecond, shared_prefix,
):
    from datetime import datetime

    from prajna_core.data import acquisition

    # Collection time contributes to the normalized object's hash. These fixture
    # instants put it inside or outside the other package's raw capture shard.
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2025, 1, 15, 18, microsecond=microsecond, tzinfo=tz)

    monkeypatch.setattr(acquisition, "datetime", FixedClock)
    args, paths = captures
    plan = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, "--preview")
    auth = ("--confirm-private-archive", plan["plan_id"])
    assert not (tmp_path / "PrajnaData").exists()
    parents = ["PrajnaData", "market_data", "daily_sources"]
    directory = tmp_path
    for component in parents:
        directory /= component
        directory.mkdir(mode=0o700)
    hashes = [sha256(file.read_bytes()).hexdigest() for file in paths]
    assert hashes[0][:2] != hashes[1][:2]
    blocked_hash = hashes[0] if blocked_package == "daily" else hashes[1]
    # Refuse only this capture: an invalid object, not an invalid shared shard.
    conflict = directory / blocked_hash[:2] / blocked_hash
    conflict.parent.mkdir(mode=0o700)
    conflict.mkdir(mode=0o700)
    witness = conflict / "witness"
    witness.write_text("not a file and never reusable")
    result = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *auth, "--execute",
                         "--synthetic-sdk", *paths, code=3)
    blocked = result["packages"][blocked_package]
    assert blocked["reason"] == "package_archive_unavailable" and not result["standard_handoff_issued"]
    assert blocked["recovery"] == "inspect_or_restore_exact_archive_evidence"
    assert not {"collection_id", "version_id"} & blocked.keys()
    assert "Path conflict" not in str(result) and "Expected a private" not in str(result)
    assert str(directory) not in str(result) and blocked_hash not in str(result)
    assert witness.read_text() == "not a file and never reusable"
    other = "etf" if blocked_package == "daily" else "daily"
    field = "version_id" if other == "etf" else "collection_id"
    pinned = result["packages"][other][field]
    version = pinned if other == "etf" else result["packages"]["daily"]["shards"][0]["version_id"]
    normalized = data_report(tmp_path, capsys, "version", "--version", version)["package_sha256"]
    assert (normalized[:2] == blocked_hash[:2]) is shared_prefix
    assert sha256((directory / normalized[:2] / normalized).read_bytes()).hexdigest() == normalized
    switch = "--etf-price-version" if other == "etf" else "--stock-collection"
    replay = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *auth, "--offline", switch, pinned, code=3)
    assert replay["packages"][other][field] == pinned
    assert replay["packages"][blocked_package]["reason"] == "exact_reference_required"
    assert result["requests"] == replay["requests"] == 0


def test_package_archive_write_fault_is_bounded_but_programmer_assertion_is_not(tmp_path, capsys, captures, monkeypatch):
    from prajna_core.adapters import legacy_v1

    args, paths = captures
    plan = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, "--preview")
    auth = ("--confirm-private-archive", plan["plan_id"])
    raw_hash = sha256(paths[0].read_bytes()).hexdigest()
    write = legacy_v1.archive_raw

    def blocked(lake, raw, key):
        if key.startswith("daily_sources/") and key.endswith(raw_hash):
            raise PermissionError("do not expose this private writable directory")
        return write(lake, raw, key)

    with monkeypatch.context() as patch:
        patch.setattr(legacy_v1, "archive_raw", blocked)
        result = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *auth, "--execute",
                             "--synthetic-sdk", *paths, code=3)
    assert result["packages"]["daily"]["reason"] == "package_archive_unavailable"
    assert result["packages"]["etf"]["status"] == "recorded"
    assert "private writable directory" not in str(result)
    # A prepared-but-broken publication stays bound. Normal recovery must not start a replacement transfer.
    again = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *auth, "--execute", "--synthetic-sdk", *paths, code=3)
    assert again["packages"]["daily"]["reason"] == "publication_incomplete"
    assert again["packages"]["etf"]["version_id"] == result["packages"]["etf"]["version_id"]

    other = tmp_path / "assertion-case"
    other.mkdir()

    def programmer_error(*_args):
        raise AssertionError("do not hide programmer failure")

    monkeypatch.setattr(legacy_v1, "archive_raw", programmer_error)
    with pytest.raises(AssertionError, match="do not hide programmer failure"):
        data_report(other, capsys, *args, *FIXTURE_GRANTS, *auth, "--execute", "--synthetic-sdk", *paths)


@pytest.mark.parametrize("blocked_package", ["daily", "etf"])
def test_corrupt_existing_package_bytes_do_not_skip_sibling_or_overwrite_the_witness(
    tmp_path, capsys, captures, blocked_package,
):
    args, paths = captures
    preview = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, "--preview")
    confirm = ("--confirm-private-archive", preview["plan_id"])
    execute = (*args, *FIXTURE_GRANTS, *confirm, "--execute", "--synthetic-sdk", *paths)
    root = tmp_path
    raw = paths[0 if blocked_package == "daily" else 1].read_bytes()
    fingerprint = sha256(raw).hexdigest()
    for name in ("PrajnaData", "market_data", "daily_sources", fingerprint[:2]):
        root /= name
        root.mkdir(mode=0o700)
    target = root / fingerprint
    corrupt = b"x" + raw[1:]
    assert len(corrupt) == len(raw) and corrupt != raw
    target.write_bytes(corrupt)
    original_stamp = target.stat().st_mtime_ns
    result = data_report(tmp_path, capsys, *execute, code=3)
    failed = result["packages"][blocked_package]
    assert failed["reason"] == "package_archive_integrity_conflict"
    assert failed["recovery"] == "inspect_or_restore_exact_archive_evidence"
    assert not {"version_id", "collection_id"} & failed.keys()
    assert fingerprint not in str(result) and "Raw evidence hash mismatch" not in str(result)
    assert target.read_bytes() == corrupt and target.stat().st_mtime_ns == original_stamp
    good = "etf" if blocked_package == "daily" else "daily"
    key = "version_id" if good == "etf" else "collection_id"
    identity = result["packages"][good][key]
    switched = "--etf-price-version" if good == "etf" else "--stock-collection"
    exact = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *confirm, "--offline", switched, identity, code=3)
    assert exact["packages"][good][key] == identity
    # The operator restoring original capture bytes alone cannot create the
    # missing market version manifest behind an already-durable witness.
    target.write_bytes(raw)
    checked = data_report(tmp_path, capsys, *execute, code=3)
    assert checked["packages"][blocked_package]["reason"] == "publication_incomplete"
    assert checked["packages"][good][key] == identity


def test_committed_source_requires_exact_valid_evidence_after_corruption(tmp_path, capsys, captures):
    args, paths = captures
    preview = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, "--preview")
    arm = ("--confirm-private-archive", preview["plan_id"])
    ready = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *arm, "--execute", "--synthetic-sdk", *paths, code=3)
    stock, etf = ready["packages"]["daily"]["collection_id"], ready["packages"]["etf"]["version_id"]
    etf_capture = sha256(paths[1].read_bytes()).hexdigest()
    share = tmp_path / "verified-copy"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", share)
    target = tmp_path / "PrajnaData/market_data/daily_sources" / etf_capture[:2] / etf_capture
    raw = target.read_bytes()
    bad = b"0" + raw[1:]
    target.write_bytes(bad)
    args = (*args, *FIXTURE_GRANTS, *arm, "--offline", "--stock-collection", stock, "--etf-price-version", etf)
    partial = data_report(tmp_path, capsys, *args, code=3)
    assert partial["packages"]["daily"]["collection_id"] == stock
    assert partial["packages"]["etf"]["reason"] == "exact_reference_not_verified"
    restored = data_report(tmp_path, capsys, *args, "--data-root", share, code=3)
    assert restored["packages"]["daily"]["collection_id"] == stock
    assert restored["packages"]["etf"]["version_id"] == etf
    assert target.read_bytes() == bad  # A healthy exact copy never silently repairs another root.


def test_unwitnessed_legacy_value_error_is_not_relabelled_as_object_integrity(tmp_path, monkeypatch):
    from prajna_core.adapters import legacy_v1
    from prajna_core.data import market_versions

    def unexpected(_lake, _raw, path):
        raise ValueError(f"Raw evidence hash mismatch at {path}.")

    monkeypatch.setattr(legacy_v1, "archive_raw", unexpected)
    with pytest.raises(ValueError, match="Raw evidence hash mismatch") as seen:
        market_versions.archive_pack_receipt(tmp_path / "PrajnaData", {"status": "synthetic-test"})
    assert type(seen.value) is ValueError


def standalone_package(which, paths):
    raw = paths[0 if which == "daily" else 1]
    fingerprint = sha256(raw.read_bytes()).hexdigest()
    if which == "daily":
        options = ("init-packs", "--source", "synthetic-baostock-sdk", "--market", "cn_main_board", "--pack", "daily")
    else:
        options = ("minimal-etf", "--symbol", "511260", "--symbol", "513300", "--symbol", "518880")
    return (*options, *RANGE, "--synthetic-sha256", fingerprint), raw


@pytest.mark.parametrize("contended", ["daily", "etf"])
def test_concurrent_native_winner_is_not_adopted_and_sibling_can_complete(
    tmp_path, capsys, captures, monkeypatch, contended,
):
    from datetime import datetime, timedelta

    from prajna_core.data import acquisition

    args, paths = captures
    native, file = standalone_package(contended, paths)
    native_plan = data_report(tmp_path, capsys, *native, "--preview")
    outer_plan = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, "--preview")
    bound = ("--confirm-private-archive", outer_plan["plan_id"])
    execute = (*args, *FIXTURE_GRANTS, *bound, "--execute", "--synthetic-sdk", *paths)
    original = acquisition.import_pack
    published = {}
    overlap = False

    class FreshClock(datetime):
        turns = 0

        @classmethod
        def now(cls, tz=None):
            cls.turns += 1
            return datetime(2024, 5, 10, 18, tzinfo=tz) + timedelta(seconds=cls.turns)

    def interleave(*positional, **options):
        nonlocal overlap
        if options["name"] == contended and not overlap:
            assert not published
            # The aggregate has checked cache and normalized. A different approved
            # native publication commits now, before it acquires the write lock.
            overlap = True
            published.update(data_report(
                tmp_path, capsys, *native, "--execute", "--synthetic-sdk", file,
                "--archive-reference", "fixture-v1", "--confirm-private-archive", native_plan["plan_id"]
            ))
        return original(*positional, **options)

    monkeypatch.setattr(acquisition, "datetime", FreshClock)
    monkeypatch.setattr(acquisition, "import_pack", interleave)
    result = data_report(tmp_path, capsys, *execute, code=3)
    assert overlap and published["requests"] == result["requests"] == 0
    failed = result["packages"][contended]
    assert failed["reason"] == "package_acquisition_conflict"
    assert failed["recovery"] == "verify_committed_acquisition_with_exact_pins"
    assert not {"collection_id", "version_id"} & failed.keys() and not result["standard_handoff_issued"]
    assert "Concurrent acquisition published" not in str(result)
    sibling = "daily" if contended == "etf" else "etf"
    records = {**result["packages"], contended: published}
    stock_id, fund_id = records["daily"]["collection_id"], records["etf"]["version_id"]
    assert records[sibling]["status"] in {"completed", "recorded"}

    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    for stored in paths:
        stored.unlink()
    verified = data_report(tmp_path, capsys, *args, *FIXTURE_GRANTS, *bound,
                           "--stock-collection", stock_id, "--etf-price-version", fund_id, "--offline", code=3)
    assert verified["packages"]["daily"]["collection_id"] == stock_id
    assert verified["packages"]["etf"]["version_id"] == fund_id
    assert verified["requests"] == 0
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
