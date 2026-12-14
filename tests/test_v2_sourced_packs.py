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
