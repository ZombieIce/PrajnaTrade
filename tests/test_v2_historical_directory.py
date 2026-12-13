"""Invented identities, dates, flags and bars: not the licensed full-market sample."""

import hashlib
import json

import pytest
from cli_helpers import data_report, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
SAMPLE = repo_root() / "examples/directory-synthetic.json"


def _import(tmp_path, capsys, package=None, expected=0):
    path = SAMPLE
    if package is not None:
        path = tmp_path / "source.json"
        path.write_text(json.dumps(package))
    return data_report(tmp_path, capsys, "import-daily", "--file", path,
                       "--sha256", hashlib.sha256(path.read_bytes()).hexdigest(), code=expected)


def _args(version, day, as_of=None):
    return ["--version", version, "--date", day,
            "--as-of", as_of or f"{day}T16:00:00+08:00"]


def _read(capsys, root, *args, expected=0):
    return data_report(root, capsys, "directory", *_args(*args), code=expected)


def test_historical_membership_is_not_a_current_roster_or_the_quote_union(tmp_path, capsys):
    version = _import(tmp_path, capsys)["version_id"]
    run = module_cli("prajna_core.data", "directory", *_args(version, "2024-04-29"),
                     cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr or run.stdout
    report = json.loads(run.stdout)
    assert report["data_kind"] == "synthetic" and report["scope"] == "historical_directory"
    assert report["version_id"] == version and report["full_market_verified"] is False
    assert [m["symbol"] for m in report["members"]] == ["000004", "600083"]
    assert report["members"][1]["st"] is False
    assert [m["symbol"] for m in report["retired"]] == ["000540"]
    assert "002001" not in run.stdout
    later = _read(capsys, tmp_path, version, "2024-05-06")
    assert [m["symbol"] for m in later["members"]] == ["000004", "002001", "600083"]
    assert later["members"][2]["st"] is True
    assert later["members"][0]["suspended"] is True
    assert later["members"][0]["delisting_period"] is True
    assert later["members"][1]["st"] is later["members"][1]["suspended"] is None
    assert later["members"][1]["delisting_period"] is None
    end = _read(capsys, tmp_path, version, "2024-05-07")
    assert [m["symbol"] for m in end["members"]] == ["002001", "600083"]


def test_delisting_notice_not_last_quote_or_trade_and_no_future_closure(tmp_path, capsys):
    version = _import(tmp_path, capsys)["version_id"]
    day = _read(capsys, tmp_path, version, "2024-04-30")
    stock = day["members"][0]
    assert stock["listing"] == "2024-04-26"
    assert stock["first_trade"] == stock["first_quote"] == "2024-04-29"
    assert stock["last_quote"] == "2024-04-30"
    assert stock["last_trade"] is stock["delisting"] is stock["delisting_announced_at"] is None
    assert stock["suspended"] is True and stock["quote_state"] == "zero_volume"
    assert day["members"][1]["st"] is None and day["members"][1]["suspended"] is True
    next_open = _read(capsys, tmp_path, version, "2024-05-06")["members"][0]
    assert next_open["delisting_announced_at"] == "2024-04-30"
    assert next_open["delisting"] == "2024-05-07"
    assert next_open["last_trade"] is None and next_open["quote_state"] == "missing"
    retired = _read(capsys, tmp_path, version, "2024-05-07")["retired"][0]
    assert retired["delisting"] == "2024-05-07" and retired["last_trade"] == "2024-04-29"
    assert retired["last_quote"] == "2024-04-30"


@pytest.mark.parametrize(("change", "error"), [
    ({"first_trade": "2024-04-25"}, "first_trade"),
    ({"first_trade": "2024-04-30"}, "trade order"),
    ({"first_trade": "2024-05-01"}, "first_trade"),
    ({"last_trade": "2024-05-07"}, "last_trade"),
    ({"last_trade": "2024-04-30"}, "trade conflicts"),
    ({"first_trade": None, "last_trade": "2024-04-26"}, "trade interval"),
    ({"last_trade": False}, "last_trade"),
    ({"listing_announced_at": "2024-05-09"}, "announcement"),
    ({"delisting_announced_at": "2024-05-09"}, "announcement"),
])
def test_reject_invalid_boundaries_without_inventing_trade_dates(tmp_path, capsys, change, error):
    package = json.loads(SAMPLE.read_text())
    package["securities"]["000004"].update(change)
    result = _import(tmp_path, capsys, package, 2)
    assert error in result["error"] and "version_id" not in result


def test_calendar_cutoff_and_role_fail_closed(tmp_path, capsys):
    version = _import(tmp_path, capsys)["version_id"]
    for day, as_of in [
        ("2024-05-01", None), ("2024-05-09", None),
        ("2024-04-29", "2024-04-29T15:30:59+08:00"),
        ("2024-04-29", "2024-04-28T19:00:00+08:00"),
        ("2024-04-29", "2024-05-07T19:00:00+08:00"),
    ]:
        result = _read(capsys, tmp_path, version, day, as_of, expected=2)
        assert "members" not in result
    args = ["directory", *_args(version, "2024-05-06")]
    for module, request in [
        ("prajna_core.discovery", args), ("prajna_core.data", [*args, "--date", "2024-05-07"]),
    ]:
        run = module_cli(module, *request, cwd=tmp_path, env=offline_env(tmp_path))
        assert run.returncode == 2 and "600083" not in run.stdout + run.stderr


def test_undated_missing_or_late_evidence_cannot_become_normal(tmp_path, capsys):
    data = json.loads(SAMPLE.read_text())
    data["securities"]["000540"]["delisting_announced_at"] = None
    data["securities"]["002001"]["listing_announced_at"] = "2024-05-06T16:01:00+08:00"
    data["status"][-2]["available_at"] = "2024-05-06T16:01:00+08:00"
    version = _import(tmp_path, capsys, data)["version_id"]
    before = _read(capsys, tmp_path, version, "2024-05-06", "2024-05-06T08:00:00Z")
    assert before["retired"] == []
    assert [(m["symbol"], m["reason"]) for m in before["unresolved"]] == [
        ("000540", "delisting_notice_unavailable"), ("002001", "listing_notice_unavailable"),
    ]
    assert "2024-05-06T16:01" not in json.dumps(before)
    stock = before["members"][-1]
    assert stock["st"] is stock["suspended"] is stock["delisting_period"] is None
    assert stock["status_available_at"] == {}
    assert before["unknown_count"] == {"st": 2, "suspended": 1, "delisting_period": 1}
    later = _read(capsys, tmp_path, version, "2024-05-06", "2024-05-06T16:01:00+08:00")
    assert later["members"][-1]["st"] is True
    assert later["member_count"] == 3 and later["members"][1]["symbol"] == "002001"


def test_daily_build_can_select_liquidation_status_not_the_directory(tmp_path, capsys):
    version = _import(tmp_path, capsys)["version_id"]
    build = data_report(tmp_path, capsys, "build-daily", "--version", version,
                        "--symbols", "000004", "--fields", "delisting_period",
                        "--start", "2024-04-29", "--end", "2024-05-06",
                        "--as-of", "2024-05-06T16:00:00+08:00")
    read = data_report(tmp_path, capsys, "read-build", "--build", build["build_id"])
    assert [r["delisting_period"] for r in read["rows"]["status"]] == [False, None, True]
    assert "listing_announced_at" not in json.dumps(read)
    assert read["rows"]["daily"] == [] and read["units"] == {"delisting_period": "flag"}
    ordinary = _import(tmp_path, capsys, json.loads((SAMPLE.parent / "daily-synthetic.json").read_text()))
    assert "historical" in _read(capsys, tmp_path, ordinary["version_id"], "2026-11-25", expected=2)["error"]
    data_report(tmp_path, capsys, "build-daily", "--version", ordinary["version_id"],
                "--symbols", "000066", "--fields", "delisting_period",
                "--start", "2026-11-25", "--end", "2026-11-26",
                "--as-of", "2026-11-26T16:00:00+08:00", code=2)


def test_declared_intervals_and_verified_notice_counts_are_separate(tmp_path, capsys):
    package = json.loads(SAMPLE.read_text())
    package["securities"]["600083"]["listing_announced_at"] = None
    package["daily"][0]["available_at"] = "2024-04-29T16:01:00+08:00"
    version = _import(tmp_path, capsys, package)["version_id"]
    report = _read(capsys, tmp_path, version, "2024-04-29")
    assert report["effective_count"] == 2 and report["member_count"] == 1
    assert report["unresolved"] == [{"symbol": "600083", "reason": "listing_notice_unavailable"}]
    stock, = report["members"]
    assert stock["first_trade"] is stock["first_quote"] is None
    assert stock["quote_state"] == "missing" and stock["suspended"] is False
    later = _read(capsys, tmp_path, version, "2024-04-29", "2024-04-29T16:01:00+08:00")
    assert later["members"][0]["first_trade"] == "2024-04-29"


def test_reject_survivor_roster_even_with_historical_bars(tmp_path, capsys):
    package = json.loads(SAMPLE.read_text())
    package["directory_basis"] = "currently_listed"
    assert "directory_basis" in _import(tmp_path, capsys, package, 2)["error"]
