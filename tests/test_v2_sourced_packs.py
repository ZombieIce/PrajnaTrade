"""The operator plans and verifies a range; no external source or provider data."""

import pytest
from cli_helpers import assert_hex, data_report

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
BOARD = ("--market", "cn_main_board", "--pack", "daily")
RANGE = ("--start", "2024-04-29", "--end", "2024-05-08")


def test_preview_is_ordered_and_bounded_without_a_catalog(tmp_path, capsys):
    args = (*BOARD, "--source", "baostock-public-daily", *RANGE, "--preview")
    report = data_report(tmp_path, capsys, "init-packs", *args)
    assert report["status"] == "planned" and report["requests"] == 0
    assert report["data_kind"] == "real" and report["retention"] == "none"
    assert report["estimate"]["shards"] == 2 and report["estimate"]["concurrency"] == 1
    assert report["estimate"]["max_pages"] == 88
    assert report["estimate"]["source_budget_seconds"] == 360
    assert_hex(report["plan_id"])
    assert report == data_report(tmp_path, capsys, "init-packs", *args)
    for shard, start, end in zip(
        report["plan"]["shards"], ("2024-04-29", "2024-05-04"),
        ("2024-05-03", "2024-05-08"), strict=True,
    ):
        expected = data_report(
            tmp_path, capsys, "acquire-daily", "--asset", "stock", "--profile", "standard",
            "--market", "cn_main_board", "--start", start, "--end", end, "--preview",
        )
        assert shard == {"interval": {"start": start, "end": end}, "plan_id": expected["plan_id"]}
    assert not (tmp_path / "PrajnaData").exists()


def _tables(days, sessions):
    def table(fields, rows):
        return {"fields": fields.split(","), "rows": rows, "error_code": "0"}

    codes = ["sh.600083", "sz.000066"]
    return {
        "calendar": table("calendar_date,is_trading_day", [[d, str(int(d in sessions))] for d in days]),
        "directory": table(
            "code,code_name,ipoDate,outDate,type,status",
            [[codes[0], "Old", "2010-01-05", "2025-06-09", "1", "0"],
             [codes[1], "Main", "2010-01-05", "", "1", "1"]],
        ),
        "bars": {d: table(
            "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,"
            "pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST",
            [[d, c, "10", "11", "8", "9", "9", "100", "950", "3", "0.25", "1",
              "", "", "", "", "", "0"] for c in codes],
        ) for d in sessions},
    }


def _may():
    days = ["2024-04-29", "2024-04-30", *[f"2024-05-0{i}" for i in range(1, 9)]]
    return [_tables(days[:5], days[:2]), _tables(days[5:], days[7:])]


def _prepare(root, capsys, tables):
    import json
    from hashlib import sha256

    files = []
    for i, obj in enumerate(tables):
        path = root / f"invented-{i}"
        path.write_text(json.dumps(obj))
        files.append(path)
    args = (*BOARD, *RANGE, "--source", "synthetic-baostock-sdk", "--synthetic-sha256",
            *(sha256(path.read_bytes()).hexdigest() for path in files))
    plan = data_report(root, capsys, "init-packs", *args, "--preview")
    auth = ("--archive-reference", "fixture-v1", "--confirm-private-archive", plan["plan_id"])
    return args, auth, files


def test_licensed_shards_retained_in_date_order_with_offline_reuse(tmp_path, capsys):
    from prajna_core.data.market_versions import read_pack_receipt

    args, auth, files = _prepare(tmp_path, capsys, _may())
    report = data_report(tmp_path, capsys, "init-packs", *args, *auth, "--execute", "--synthetic-sdk", *files)
    assert report["status"] == "completed" and not report["formal_validation_eligible"]
    assert report["requests"] == 0 and report["data_kind"] == "synthetic"
    assert report["first_observation"] == "2024-04-29"
    assert report["available_through"] == "2024-05-08"
    assert report["missing_sessions"] == 0
    assert_hex(report["collection_id"])
    bundle = read_pack_receipt(tmp_path / "PrajnaData", report["collection_id"])
    assert bundle["plan_id"] == auth[-1] and bundle["data_kind"] == "synthetic"
    assert bundle["retention"]["reference"] == "fixture-v1"
    for item, pin, spec, count in zip(
        report["packs"]["daily"], bundle["packs"]["daily"], report["plan"]["shards"], [4, 6], strict=True,
    ):
        assert pin["version_id"] == item["version_id"] and not item["reused"]
        assert item["coverage"]["counts"]["daily"] == count
        version = data_report(tmp_path, capsys, "version", "--version", pin["version_id"])
        assert version["acquisition"]["plan_id"] == spec["plan_id"] == pin["plan_id"]
        assert version["acquisition"]["plan"]["interval"] == spec["interval"]
        diagnosis = data_report(tmp_path, capsys, "diagnose", "--version", pin["version_id"],
                                "--symbols", "600083", "--fields", "close")
        assert diagnosis["publication"]["source_assurance"] == "synthetic_capture"
    for path in files:
        path.unlink()
    replay = data_report(tmp_path, capsys, "init-packs", *args, *auth, "--offline")
    assert replay["requests"] == 0 and replay["collection_id"] == report["collection_id"]
    assert all(s["reused"] for s in replay["packs"]["daily"])


def _partial(root, capsys, tables):
    args, auth, files = _prepare(root, capsys, tables)
    return data_report(root, capsys, "init-packs", *args, *auth, "--execute", "--synthetic-sdk", *files, code=3)


@pytest.mark.parametrize("change", ["missing_member", "different_listing", "unexplained_gap", "closed"])
def test_never_fabricate_a_complete_range(tmp_path, capsys, change):
    packets = _may()
    second = packets[1]
    if change == "missing_member":
        second["directory"]["rows"].pop()
        for table in second["bars"].values():
            table["rows"].pop()
    elif change == "different_listing":
        second["directory"]["rows"][0][2] = "2010-01-06"
    elif change == "unexplained_gap":
        second["bars"]["2024-05-06"]["rows"].pop()
    else:
        second["bars"] = {}
        for row in second["calendar"]["rows"]:
            row[1] = "0"
    report = _partial(tmp_path, capsys, packets)
    assert report["status"] == "partial" and "collection_id" not in report
    assert_hex(report["packs"]["daily"][0]["version_id"])
    if change == "closed":
        assert report["reason"] == "no_publishable_daily_rows"
        assert "version_id" not in report["packs"]["daily"][1]
    elif change == "unexplained_gap":
        assert report["reason"] == "missing_daily_observations"
        assert report["missing_sessions"] == 1
    else:
        assert report["reason"] == "directory_conflict"


@pytest.mark.parametrize(("volume", "amount"), [("", ""), ("0", "0")])
def test_status_only_halt_pins_only_a_partial_reference_set(tmp_path, capsys, volume, amount):
    from prajna_core.data.market_versions import read_pack_receipt

    packets = _may()
    halt = packets[0]["bars"]["2024-04-30"]["rows"][0]
    halt[2:12] = ["9"] * 4 + ["8", volume, amount, "3", "", "0"]
    report = _partial(tmp_path, capsys, packets)
    assert report["missing_sessions"] == 1 and report["status"] == "partial"
    assert report["reason"] == "status_only_halts"
    receipt = read_pack_receipt(tmp_path / "PrajnaData", report["collection_id"])
    assert receipt["status"] == "partial" and receipt["status_only_halts"] == 1
    assert receipt["observation_coverage"] == "partial"
    assert not receipt["formal_validation_eligible"] and not receipt["decision_ready"]


def test_exact_collection_reader_checks_order_binding_and_halt_policy(tmp_path, capsys):
    from prajna_core.data.market_versions import archive_pack_receipt
    from prajna_core.data.sourced_packs import read_daily_range
    from prajna_core.workspace.roots import resolve_workspace

    roots = resolve_workspace(tmp_path)
    packets = _may()
    packets[1]["bars"]["2024-05-07"]["rows"][0][2:12] = ["9"] * 4 + ["8", "", "", "3", "", "0"]
    report = _partial(tmp_path, capsys, packets)
    key = report["collection_id"]
    with pytest.raises(ValueError):
        read_daily_range(roots, key)
    receipt = read_daily_range(roots, key, allow_partial=True)
    assert receipt["status"] == "partial"
    forged = archive_pack_receipt(roots.data, {**receipt, "status": "completed", "missing_sessions": 0})
    with pytest.raises(ValueError):
        read_daily_range(roots, forged)
    receipt["packs"]["daily"].reverse()
    swapped = archive_pack_receipt(roots.data, receipt)
    with pytest.raises(ValueError):
        read_daily_range(roots, swapped, allow_partial=True)
    capture = report["packs"]["daily"][1]["capture_sha256"]
    (roots.data / "market_data" / "daily_sources" / capture[:2] / capture).write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        read_daily_range(roots, key, allow_partial=True)


@pytest.mark.parametrize("case", ["too_long", "overflow", "mixed", "missing", "repeated", "profile", "ambiguous", "timeout"])
def test_invalid_range_is_rejected_before_io(tmp_path, capsys, case):
    board = BOARD
    interval = RANGE
    tail = ("--source", "baostock-public-daily", "--preview")
    if case == "too_long":
        interval = ("--start", "2024-01-01", "--end", "2024-02-10")
    elif case == "overflow":
        interval = ("--start", "9999-12-31", "--end", "9999-12-31")
    elif case == "mixed":
        tail += ("--synthetic-sha256", "c" * 64, "d" * 64)
    elif case == "missing":
        tail = ("--source", "synthetic-baostock-sdk", "--synthetic-sha256", "c" * 64, "--preview")
    elif case == "repeated":
        board += ("--pack", "daily")
    elif case == "profile":
        board = (*BOARD[:2], "--profile", "standard")
    elif case == "ambiguous":
        tail = tail[:-1]
    else:
        tail += ("--timeout", "1")
    err = data_report(tmp_path, capsys, "init-packs", *board, *interval, *tail, code=2)
    assert err["error"] == "plan_rejected"
    assert not (tmp_path / "PrajnaData").exists()


def test_no_grant_no_seed_wrong_grant_and_changed_scope_do_not_publish(tmp_path, capsys):
    args, auth, files = _prepare(tmp_path, capsys, _may())
    for approval in ((), (*auth[:-1], "a" * 64), (auth[0], "not-fixture", *auth[2:])):
        err = data_report(tmp_path, capsys, "init-packs", *args, "--execute", "--synthetic-sdk", *files,
                          *approval, code=2)
        assert err["error"] == "permission_rejected"
    err = data_report(tmp_path, capsys, "init-packs", *args[:-2], args[-1], args[-2], *auth,
                      "--execute", "--synthetic-sdk", *files, code=2)
    assert err["error"] == "permission_rejected"
    refused = data_report(tmp_path, capsys, "init-packs", *args, *auth, "--offline", code=3)
    assert refused["reason"] == "no_authorized_exact_handoff" and "collection_id" not in refused
    assert not (tmp_path / "PrajnaData").exists()


def test_wrong_second_digest_preserves_first_version_for_recovery(tmp_path, capsys):
    args, auth, files = _prepare(tmp_path, capsys, _may())
    valid = files[1].read_bytes()
    files[1].write_bytes(b"DO_NOT_ECHO")
    cmd = ("init-packs", *args, *auth, "--execute", "--synthetic-sdk", *files)
    err = data_report(tmp_path, capsys, *cmd, code=2)
    assert err["error"] == "fixture_rejected" and "DO_NOT_ECHO" not in str(err)
    files[1].write_bytes(valid)
    recovered = data_report(tmp_path, capsys, *cmd)
    assert [item["reused"] for item in recovered["packs"]["daily"]] == [True, False]


def test_directory_lifetimes_not_static_membership_and_short_tail(tmp_path, capsys):
    from prajna_core.data.sourced_packs import read_daily_range
    from prajna_core.workspace.roots import resolve_workspace

    packets = _may()
    for packet in packets:
        packet["directory"]["rows"][0][3] = "2024-04-30"
        packet["directory"]["rows"][1][2] = "2024-05-06"
    # Keep one other member present across both shards.
    for packet in packets:
        packet["directory"]["rows"].append(["sz.000005", "Always", "2010-01-05", "", "1", "1"])
        for day, table in packet["bars"].items():
            extra = table["rows"][0].copy()
            extra[1] = "sz.000005"
            table["rows"] = [extra] + [r for r in table["rows"] if (
                (r[1] == "sh.600083" and day < "2024-04-30")
                or (r[1] == "sz.000066" and day >= "2024-05-06")
            )]
    args, auth, files = _prepare(tmp_path, capsys, packets)
    report = data_report(tmp_path, capsys, "init-packs", *args, *auth, "--execute", "--synthetic-sdk", *files)
    assert [s["coverage"]["counts"]["securities"] for s in report["packs"]["daily"]] == [2, 2]
    roots = resolve_workspace(tmp_path)
    before = set(roots.data.rglob("*"))
    receipt = read_daily_range(roots, report["collection_id"])
    assert receipt["status"] == "completed" and receipt["observation_coverage"] == "reported_directory"
    assert set(roots.data.rglob("*")) == before

    short = data_report(tmp_path, capsys, "init-packs", *BOARD, "--source", "baostock-public-daily",
                        "--start", "2024-04-29", "--end", "2024-05-06", "--preview")
    assert short["plan"]["shards"][-1]["interval"] == {"start": "2024-05-04", "end": "2024-05-06"}


@pytest.mark.parametrize("change", ["missing_listing", "missing_delisting", "divergent_listing", "divergent_delisting"])
def test_each_full_capture_must_agree_over_whole_range(tmp_path, capsys, change):
    packets = _may()
    if "listing" in change and "delisting" not in change:
        # A listing known only to the first shard would be filtered out of
        # that shard's normalized securities and missing from the second.
        packets[0]["directory"]["rows"].append(["sz.000005", "New", "2024-05-06", "", "1", "1"])
        if change == "divergent_listing":
            packets[1]["directory"]["rows"].append(["sz.000005", "New", "2024-05-09", "", "1", "1"])
    else:
        packets[1]["directory"]["rows"].append(
            ["sz.000005", "Old", "2018-01-02", "2024-04-30", "1", "0"]
        )
        if change == "divergent_delisting":
            packets[0]["directory"]["rows"].append(
                ["sz.000005", "Old", "2018-01-02", "2024-04-29", "1", "0"]
            )
    args, auth, files = _prepare(tmp_path, capsys, packets)
    for command in (("--execute", "--synthetic-sdk", *files), ("--offline",)):
        result = data_report(tmp_path, capsys, "init-packs", *args, *auth, *command, code=3)
        assert result["reason"] == "directory_conflict" and "collection_id" not in result


@pytest.mark.parametrize("zero", [False, True])
@pytest.mark.parametrize("volume", ["", "0"])
def test_halt_reference_crosses_closed_dates_and_nontrading_bars(tmp_path, capsys, zero, volume):
    packets = _may()
    if zero:
        # A genuine zero-volume observation does not replace the last trade.
        packets[0]["bars"]["2024-04-30"]["rows"][0][2:12] = ["10"] * 4 + ["9", "0", "0", "3", "", "1"]
    halt = packets[1]["bars"]["2024-05-06"]["rows"][0]
    halt[2:12] = ["10"] * 4 + ["9", volume, "0", "3", "", "0"]
    args, auth, files = _prepare(tmp_path, capsys, packets)
    for command in (("--execute", "--synthetic-sdk", *files), ("--offline",)):
        result = data_report(tmp_path, capsys, "init-packs", *args, *auth, *command, code=3)
        assert result["reason"] == "suspension_conflict" and "collection_id" not in result


def test_unreported_open_date_breaks_continuity_but_not_a_valid_range(tmp_path, capsys):
    packets = _may()
    packets[0]["bars"]["2024-04-30"]["rows"].pop(0)
    packets[1]["bars"]["2024-05-06"]["rows"][0][2:12] = ["10"] * 4 + ["9", "", "", "3", "", "0"]
    result = _partial(tmp_path, capsys, packets)
    assert result["reason"] == "missing_daily_observations"
    assert "collection_id" not in result


def test_verified_range_keeps_shard_and_cross_boundary_counts_separate(tmp_path, capsys):
    from prajna_core.data.sourced_packs import read_daily_range
    from prajna_core.workspace.roots import resolve_workspace

    packets = _may()
    packets[1]["bars"]["2024-05-06"]["rows"][0][2:12] = ["9"] * 4 + ["9", "", "", "3", "", "0"]
    report = _partial(tmp_path, capsys, packets)
    assert report["packs"]["daily"][1]["coverage"]["unverified_halt_reference_rows"] == 1
    assert report["range_unverified_halt_reference_rows"] == 0
    assert_hex(report["range_directory_sha256"])
    verified = read_daily_range(resolve_workspace(tmp_path), report["collection_id"], allow_partial=True)
    assert verified["range_directory_sha256"] == report["range_directory_sha256"]
    assert verified["range_unverified_halt_reference_rows"] == 0


def _board_versions(root, capsys, tables=None, *, partial=False):
    args, auth, files = _prepare(root, capsys, tables or _may())
    report = data_report(root, capsys, "init-packs", *args, *auth, "--execute", "--synthetic-sdk",
                         *files, code=3 if partial else 0)
    return report["collection_id"], [r["version_id"] for r in report["packs"]["daily"]]


def _share_input(root, capsys, directory, index, *, report=False, value=15000):
    import json
    from hashlib import sha256

    from cli_helpers import repo_root

    examples = repo_root() / "examples"
    day = ("2024-04-29", "2024-05-06")[index]
    if report:
        packet = json.loads((examples / "init-packs/universe.json").read_text())
        packet["calendar"] = {day: ["SSE", "SZSE"]}
        packet["securities"]["000066"]["listing"] = "2010-01-05"
        packet["observations"] = [dict(packet["observations"][0], date=day, value=value)]
        packet["units"] = {"total_shares": "shares"}
    else:
        packet = json.loads((examples / "capital-synthetic.json").read_text())
        packet["events"] = [dict(packet["events"][0], symbol="000066", listing="2010-01-05",
                                 effective=day, value=value)]
    path = root / "local"
    path.write_text(json.dumps(packet))
    flag = "--local-share-report" if report else "--local-share-events"
    opts = ("init-packs", "--pack", "universe", flag, path, "--input-source", packet["source"],
            "--sha256", sha256(path.read_bytes()).hexdigest(), "--directory-version", directory,
            "--archive-reference", "fixture-v1", "--expect-data-kind", "synthetic")
    plan = data_report(root, capsys, *opts, "--preview")
    publication = data_report(root, capsys, *opts, "--execute", "--confirm-private-archive", plan["plan_id"])
    return publication["version_id" if report else "event_version"]


def _read_bundle(root, capsys, key, *args, code=3):
    return data_report(root, capsys, "init-packs", "--profile", "standard", "--standard-version", key,
                       "--offline", *args, code=code)


def _publish_bundle(root, capsys, *options):
    plan = data_report(root, capsys, "init-packs", *options, "--preview")
    assert plan["requests"] == 0 and plan["status"] == "planned" and "standard_version" not in plan
    return data_report(root, capsys, "init-packs", *options, "--execute",
                       "--confirm-private-archive", plan["plan_id"], code=3)


def test_standard_composes_pinned_shards_without_publishing_new_market_data(tmp_path, capsys):
    from prajna_core.workspace.roots import resolve_workspace

    key, versions = _board_versions(tmp_path, capsys)
    events = [_share_input(tmp_path, capsys, v, i) for i, v in enumerate(versions)]
    report = _share_input(tmp_path, capsys, versions[1], 1, report=True)
    opts = ("--daily-collection", key, "--share-report-versions", report, "--share-event-versions")
    root = tmp_path / "PrajnaData" / "market_data"
    before = set(root.rglob("*"))
    out = _publish_bundle(tmp_path, capsys, *opts, *reversed(events))
    assert out["status"] == "partial" and out["data_kind"] == "synthetic"
    assert not out["formal_validation_eligible"] and not out["decision_ready"] and not out["profile_complete"]
    assert "etf" in out["missing_components"] and out["reliable_start"] is None
    assert not out["historical_coverage_verified"] and out["requests"] == 0
    first, second = out["plan"]["shards"]
    assert [s["directory_version"] for s in (first, second)] == versions
    assert [s["events"]["event_version"] for s in (first, second)] == events
    assert first["report"] is None and "missing_report" in first["gaps"]
    assert second["report"]["version_id"] == report and not second["report"]["decision_input"]
    assert second["report"]["missing_fields"] == ["circulating_a_shares", "total_market_cap"]
    assert second["report"]["missing_total_share_identities"] == 1
    assert second["events"]["missing_total_share_identities"] == 1
    assert out["plan"]["share_counts"] == "inventory_only"
    assert "'value':" not in str(out) and "new-listing" not in str(out)
    version = out["standard_version"]
    assert_hex(version)
    assert {p for p in set(root.rglob("*")) - before if p.is_file()} == {root / "pack_receipts" / version[:2] / version}
    assert _publish_bundle(tmp_path, capsys, *opts, *events) == out
    from prajna_core.data.standard_references import read_standard_references

    with pytest.raises(ValueError):
        read_standard_references(resolve_workspace(tmp_path), version)
    state = {p: p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()}
    assert _read_bundle(tmp_path, capsys, version) == out
    assert state == {p: p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()}
    copy = tmp_path / "copy"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", copy)
    assert _read_bundle(tmp_path, capsys, version, "--data-root", copy) == out


def test_standard_approval_cannot_cover_a_different_child_range_or_selection(tmp_path, capsys):
    key, versions = _board_versions(tmp_path, capsys)
    first = _share_input(tmp_path, capsys, versions[0], 0)
    amended = _share_input(tmp_path, capsys, versions[0], 0, value=101)
    other = _may()
    for part in other:
        part["directory"]["rows"][0][2] = "2010-01-06"
    different, other_versions = _board_versions(tmp_path, capsys, other)
    foreign = _share_input(tmp_path, capsys, other_versions[0], 0, report=True)
    prefix = ("init-packs", "--daily-collection", key)
    events = ("--share-event-versions", first)
    plan = data_report(tmp_path, capsys, *prefix, *events, "--preview")
    approve = ("--execute", "--confirm-private-archive", plan["plan_id"])
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    for options in (
        (*events, first, "--preview"), (*events, amended, "--preview"),
        (*events, "--share-report-versions", foreign, "--preview"),
        ("--share-report-versions", versions[1], "--preview"),
        (*events, "--profile", "full", "--preview"), ("--archive-reference", "fixture-v1", "--preview"),
        (*events, "--execute"), ("--share-event-versions", amended, *approve), approve,
    ):
        data_report(tmp_path, capsys, *prefix, *options, code=2)
    data_report(tmp_path, capsys, "init-packs", "--daily-collection", different, *events, "--preview", code=2)
    data_report(tmp_path, capsys, "init-packs", "--daily-collection", different, "--share-report-versions",
                foreign, *approve, code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before


@pytest.mark.parametrize("failure", ["directory", "report", "event", "range"])
def test_standard_rechecks_exact_child_graph_and_does_not_repair(tmp_path, capsys, failure):
    key, versions = _board_versions(tmp_path, capsys)
    event = _share_input(tmp_path, capsys, versions[0], 0)
    report = _share_input(tmp_path, capsys, versions[0], 0, report=True)
    opts = ("--daily-collection", key, "--share-event-versions", event, "--share-report-versions", report)
    result = _publish_bundle(tmp_path, capsys, *opts)
    category, digest = {
        "directory": ("daily_versions", versions[1]), "report": ("daily_versions", report),
        "event": ("pack_receipts", event), "range": ("pack_receipts", key),
    }[failure]
    lake = tmp_path / "PrajnaData" / "market_data"
    file = lake / category / digest[:2] / digest
    raw = file.read_bytes()
    file.unlink()
    _read_bundle(tmp_path, capsys, result["standard_version"], code=2)
    data_report(tmp_path, capsys, "init-packs", *opts, "--execute",
                "--confirm-private-archive", result["plan_id"], code=2)
    assert not file.exists()
    data_report(tmp_path, capsys, "storage", "space", code=2)
    file.write_bytes(raw)
    assert _read_bundle(tmp_path, capsys, result["standard_version"]) == result


def test_standard_preserves_halts_and_absent_sources_and_never_promotes_partial_evidence(tmp_path, capsys):
    from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt

    tables = _may()
    tables[1]["bars"]["2024-05-07"]["rows"][0][2:12] = ["9"] * 4 + ["8", "", "", "3", "", "0"]
    key, _ = _board_versions(tmp_path, capsys, tables, partial=True)
    result = _publish_bundle(tmp_path, capsys, "--daily-collection", key)
    assert result["plan"]["status_only_halts"] == result["plan"]["missing_sessions"] == 1
    assert result["plan"]["observation_coverage"] == "partial"
    assert set(result["missing_components"]) == {"etf", "events", "report"}
    assert _read_bundle(tmp_path, capsys, result["standard_version"]) == result
    store = tmp_path / "PrajnaData"
    stored = read_pack_receipt(store, result["standard_version"])
    forged = archive_pack_receipt(store, {**stored, "status": "completed", "decision_ready": True})
    _read_bundle(tmp_path, capsys, forged, code=2)
    stored["plan"]["shards"].reverse()
    reordered = archive_pack_receipt(store, stored)
    _read_bundle(tmp_path, capsys, reordered, code=2)


def test_standard_rejects_the_same_report_bytes_without_the_bound_approval(tmp_path, capsys):
    import json
    from hashlib import sha256

    from prajna_core.contracts.schema import digest

    key, versions = _board_versions(tmp_path, capsys)
    bound = _share_input(tmp_path, capsys, versions[0], 0, report=True)
    raw = (tmp_path / "local").read_bytes()
    packet = json.loads(raw)
    scope = {k: packet[k] for k in ("schema", "data_kind", "calendar", "securities", "units")}
    source = {"source": packet["source"], "file": "local", "bytes": len(raw), "sha256": sha256(raw).hexdigest()}
    catalog = tmp_path / "catalog"
    catalog.write_text(json.dumps({
        "schema": "pack-plan-v1", "data_kind": "synthetic",
        "packs": {"universe": [{"scope_sha256": digest(scope), "sources": [source]}]},
    }))
    old = data_report(tmp_path, capsys, "init-packs", "--catalog", catalog, "--pack", "universe")
    legacy = old["packs"]["universe"][0]["version_id"]
    assert legacy != bound
    opts = ("init-packs", "--daily-collection", key, "--preview", "--share-report-versions")
    assert data_report(tmp_path, capsys, *opts, bound)["status"] == "planned"
    data_report(tmp_path, capsys, *opts, legacy, code=2)
    assert data_report(tmp_path, capsys, "version", "--version", legacy)["status"] == "recorded"


def test_standard_partial_read_keeps_short_projections_serial(tmp_path, capsys, monkeypatch):
    import pyarrow.parquet as pq

    tables = _may()
    tables[1]["bars"]["2024-05-07"]["rows"][0][2:12] = ["9"] * 4 + ["8", "", "", "3", "", "0"]
    key, versions = _board_versions(tmp_path, capsys, tables, partial=True)
    report = _share_input(tmp_path, capsys, versions[0], 0, report=True)
    event = _share_input(tmp_path, capsys, versions[1], 1)
    original = pq.ParquetFile.read
    modes = []

    def observed_read(reader, *args, **kwargs):
        modes.append(kwargs.get("use_threads", True))
        return original(reader, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read", observed_read)
    out = _publish_bundle(tmp_path, capsys, "--daily-collection", key, "--share-report-versions", report,
                          "--share-event-versions", event)
    assert _read_bundle(tmp_path, capsys, out["standard_version"]) == out
    assert modes and not any(modes)


def _approved_window(root, capsys, tables, *, partial=False):
    import json
    from hashlib import sha256

    files = []
    for index, packet in enumerate(tables):
        f = root / f"window-{index}"
        f.write_text(json.dumps(packet))
        files.append(f)
    options = ("init-packs", *BOARD, "--source", "synthetic-baostock-sdk",
               "--start", tables[0]["calendar"]["rows"][0][0], "--end", tables[-1]["calendar"]["rows"][-1][0],
               "--synthetic-sha256", *(sha256(f.read_bytes()).hexdigest() for f in files))
    preview = data_report(root, capsys, *options, "--preview")
    report = data_report(root, capsys, *options, "--execute", "--archive-reference", "fixture-v1",
                         "--confirm-private-archive", preview["plan_id"], "--synthetic-sdk", *files,
                         code=3 if partial else 0)
    for f in files:
        f.unlink()
    return _publish_bundle(root, capsys, "--daily-collection", report["collection_id"])["standard_version"]


def test_historical_windows_keep_known_closures_and_missing_status_only_bars_separate(tmp_path, capsys):
    from prajna_core.workspace.roots import resolve_workspace

    one, two = _may()
    two["bars"]["2024-05-06"]["rows"][0][2:12] = ["9"] * 4 + ["9", "", "", "3", "", "0"]
    a = _approved_window(tmp_path, capsys, [one])
    b = _approved_window(tmp_path, capsys, [two], partial=True)
    report = _publish_bundle(tmp_path, capsys, "--standard-windows", b, a)
    assert not report["decision_ready"] and not report["profile_complete"] and report["reliable_start"] is None
    assert not report["formal_validation_eligible"] and report["requests"] == 0
    assert report["status"] == "partial"
    plan = report["plan"]
    assert plan["first_observation"] == "2024-04-29" and plan["available_through"] == "2024-05-08"
    assert plan["uncovered_intervals"] == []
    assert plan["closed_dates"] == [f"2024-05-0{i}" for i in range(1, 6)]
    assert plan["status_only_by_date"] == {"2024-05-06": 1}
    assert plan["range_unverified_halt_reference_rows"] == 0
    assert plan["open_sessions"] == 5 and plan["missing_sessions"] == 1
    assert [w["standard_version"] for w in plan["windows"]] == [a, b]
    assert _publish_bundle(tmp_path, capsys, "--standard-windows", a, b) == report
    pin = report["history_version"]
    from prajna_core.data.standard_history import read_standard_history

    with pytest.raises(ValueError):
        read_standard_history(resolve_workspace(tmp_path), pin)
    assert read_standard_history(resolve_workspace(tmp_path), pin, allow_partial=True) == report


def test_resume_approved_windows_only_rechecks_all_receipts_and_preserves_old_holes(tmp_path, capsys):
    a, b = (_approved_window(tmp_path, capsys, [t]) for t in _may())
    c = _approved_window(tmp_path, capsys, [_tables(["2024-05-09"], ["2024-05-09"])])
    unfilled = _publish_bundle(tmp_path, capsys, "--standard-windows", a, c)
    assert unfilled["plan"]["uncovered_intervals"] == [{"start": "2024-05-04", "end": "2024-05-08"}]
    assert "2024-05-04" not in unfilled["plan"]["closed_dates"]
    extra = ("--standard-windows", b, "--resume-history", unfilled["history_version"])
    data_report(tmp_path, capsys, "init-packs", *extra, "--execute", "--confirm-private-archive",
                unfilled["plan_id"], code=2)
    filled = _publish_bundle(tmp_path, capsys, *extra)
    assert filled["plan"]["uncovered_intervals"] == []
    assert _publish_bundle(tmp_path, capsys, "--standard-windows", c, b, a) == filled
    old = ("init-packs", "--history-version", unfilled["history_version"], "--offline")
    new = ("init-packs", "--history-version", filled["history_version"], "--offline")
    assert data_report(tmp_path, capsys, *old, code=3) == unfilled
    assert data_report(tmp_path, capsys, *new, code=3) == filled
    data_report(tmp_path, capsys, "storage", "migrate", "--to", tmp_path / "copy")
    f = tmp_path / "PrajnaData" / "market_data" / "pack_receipts" / b[:2] / b
    f.unlink()
    data_report(tmp_path, capsys, *new, code=2)
    data_report(tmp_path, capsys, "storage", "space", code=2)
    assert not f.exists() and data_report(tmp_path, capsys, *old, code=3) == unfilled
    assert data_report(tmp_path, capsys, *new, "--data-root", tmp_path / "copy", code=3) == filled


@pytest.mark.parametrize("conflict", ["late_listing", "halt", "overlap"])
def test_conflicting_adjacent_windows_cannot_publish(tmp_path, capsys, conflict):
    one, two = _may()
    if conflict == "halt":
        two["bars"]["2024-05-06"]["rows"][0][2:12] = ["8"] * 4 + ["9", "", "", "3", "", "0"]
    elif conflict == "late_listing":
        two["directory"]["rows"][0][2] = "2024-05-06"
        one["directory"]["rows"].pop(0)
        for t in one["bars"].values():
            t["rows"].pop(0)
    a = _approved_window(tmp_path, capsys, [one])
    b = _approved_window(tmp_path, capsys, [one, two] if conflict == "overlap" else [two], partial=conflict == "halt")
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    data_report(tmp_path, capsys, "init-packs", "--standard-windows", a, b, "--preview", code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before


def test_history_beyond_one_request_is_a_read_only_reuse_not_a_larger_acquisition(tmp_path, capsys):
    from datetime import date, timedelta

    origin = date(2024, 3, 4)
    windows = []
    for index in range(9):
        days = [origin + timedelta(days=5 * index + offset) for offset in range(5)]
        windows.append(_tables([d.isoformat() for d in days], [d.isoformat() for d in days if d.weekday() < 5]))
    a = _approved_window(tmp_path, capsys, windows[:8])
    b = _approved_window(tmp_path, capsys, windows[8:])
    before = data_report(tmp_path, capsys, "storage", "space")
    history = _publish_bundle(tmp_path, capsys, "--standard-windows", a, b)
    assert history["plan"]["interval"] == {"start": "2024-03-04", "end": "2024-04-17"}
    assert history["plan"]["first_observation"] == "2024-03-04"
    assert history["plan"]["available_through"] == "2024-04-17"
    assert history["plan"]["open_sessions"] == 33
    after = data_report(tmp_path, capsys, "storage", "space")
    assert before["version_inputs"] == after["version_inputs"]
    assert after["receipt_versions"].keys() - before["receipt_versions"].keys() == {history["history_version"]}
    data_report(tmp_path, capsys, "init-packs", *BOARD, "--source", "baostock-public-daily",
                "--start", "2024-03-04", "--end", "2024-04-17", "--preview", code=2)


def test_unknown_calendar_resets_the_prior_trade_without_implying_a_holiday(tmp_path, capsys):
    a = _approved_window(tmp_path, capsys, [_tables(["2024-04-29"], ["2024-04-29"])])
    two = _may()[1]
    two["bars"]["2024-05-06"]["rows"][0][2:12] = ["8"] * 4 + ["9", "", "", "3", "", "0"]
    b = _approved_window(tmp_path, capsys, [two], partial=True)
    report = _publish_bundle(tmp_path, capsys, "--standard-windows", a, b)
    assert report["plan"]["range_unverified_halt_reference_rows"] == 1
    assert report["plan"]["uncovered_intervals"] == [{"start": "2024-04-30", "end": "2024-05-03"}]
    assert report["plan"]["closed_dates"] == ["2024-05-04", "2024-05-05"]
    assert report["plan"]["status_only_by_date"] == {"2024-05-06": 1}
    assert report["plan"]["open_sessions"] == 4


def test_history_rejects_unapproved_nested_or_out_of_scope_replays(tmp_path, capsys):
    from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt

    a, b = (_approved_window(tmp_path, capsys, [t]) for t in _may())
    opts = ("--standard-windows", a, b)
    history = _publish_bundle(tmp_path, capsys, *opts)
    key = history["history_version"]
    root = tmp_path / "PrajnaData"
    raw = read_pack_receipt(root, key)
    invalid = archive_pack_receipt(root, {**raw, "status": "completed"})
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    for flags in (
        (*opts, "--execute"), (*opts, "--offline"), (*opts, "--profile", "full", "--preview"),
        (*opts, "--preview", "--share-report-versions", a),
        ("--standard-windows", a, a, "--preview"), ("--standard-windows", *[f"{i:064x}" for i in range(33)], "--preview"),
        ("--standard-windows", a, key, "--preview"), ("--history-version", invalid, "--offline"),
        ("--history-version", key, "--offline", "--resume-history", key),
        ("--standard-windows", a, "--resume-history", key, "--preview"),
        ("--standard-version", key, "--offline"),
    ):
        data_report(tmp_path, capsys, "init-packs", *flags, code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before


def test_membership_receipts_coexist_with_approved_standard_windows(tmp_path, capsys):
    from hashlib import sha256

    from cli_helpers import repo_root

    a, b = (_approved_window(tmp_path, capsys, [t]) for t in _may())
    history = _publish_bundle(tmp_path, capsys, "--standard-windows", a, b)
    read_history = ("init-packs", "--history-version", history["history_version"], "--offline")

    fixture = repo_root() / "examples/membership-synthetic.json"
    raw = fixture.read_bytes()
    source_id = sha256(raw).hexdigest()
    imported = data_report(tmp_path, capsys, "import-membership", "--file", fixture, "--sha256", source_id)
    assert imported["snapshot_id"] == source_id
    options = ("init-packs", "--pack", "index", "--membership-snapshot", source_id, "--input-source",
               imported["source"], "--archive-reference", imported["license"]["reference"],
               "--expect-data-kind", imported["data_kind"])
    plan = data_report(tmp_path, capsys, *options, "--preview")
    receipt = data_report(tmp_path, capsys, *options, "--execute", "--confirm-private-archive", plan["plan_id"])
    version = receipt["membership_version"]
    read_index = ("init-packs", "--pack", "index", "--membership-version", version, "--offline")
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    for flags in (
        (*options, "--resume-history", history["history_version"], "--preview"),
        (*options, "--share-report-versions", a, "--preview"),
        ("init-packs", "--standard-windows", a, version, "--preview"),
        ("init-packs", "--standard-version", version, "--offline"),
    ):
        data_report(tmp_path, capsys, *flags, code=2)
    assert data_report(tmp_path, capsys, *read_history, code=3) == history
    assert data_report(tmp_path, capsys, *read_index) == receipt
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
    copy = tmp_path / "copy"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", copy)
    # Losing the shared roster original must not affect an unrelated Standard
    # window, but must be reported by storage maintenance as a dangling pin.
    lake = tmp_path / "PrajnaData" / "market_data"
    roster = lake / "universe_sources" / source_id[:2] / source_id
    roster.unlink()
    data_report(tmp_path, capsys, *read_index, code=2)
    assert data_report(tmp_path, capsys, *read_history, code=3) == history
    data_report(tmp_path, capsys, "storage", "space", code=2)
    roster.write_bytes(raw)
    # The reverse failure is independent as well; migration preserves both.
    (lake / "pack_receipts" / a[:2] / a).unlink()
    data_report(tmp_path, capsys, *read_history, code=2)
    assert data_report(tmp_path, capsys, *read_index) == receipt
    assert data_report(tmp_path, capsys, *read_history, "--data-root", copy, code=3) == history
    assert data_report(tmp_path, capsys, *read_index, "--data-root", copy) == receipt
