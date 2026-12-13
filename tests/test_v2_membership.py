"""Invented rosters; even 300, 50 and 500 are fixture sizes, not source verification."""

import hashlib
import json

import pytest
from cli_helpers import data_report, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXAMPLES = repo_root() / "examples"
DAYS = ("2024-04-29", "2024-04-30", "2024-05-06")


def _publish(root, capsys, command, path, code=0):
    return data_report(root, capsys, command, "--file", path,
                       "--sha256", hashlib.sha256(path.read_bytes()).hexdigest(), code=code)


def _pins(root, capsys, package=None):
    directory = _publish(root, capsys, "import-daily", EXAMPLES / "directory-synthetic.json")
    path = EXAMPLES / "membership-synthetic.json"
    if package is not None:
        path = root / "source.json"
        path.write_text(json.dumps(package))
    history = _publish(root, capsys, "import-membership", path)
    assert history["scope"] == "membership_snapshots" and history["data_kind"] == "synthetic"
    return ["--version", directory["version_id"], "--snapshots", history["snapshot_id"]]


def _read(root, capsys, pins, series, day, *extra, clock="16:00:00"):
    return data_report(root, capsys, "membership", *pins, "--series", series,
                       "--date", day, "--as-of", f"{day}T{clock}+08:00", *extra)


def _dated_directory(root, capsys, day):
    package = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    package["collected_at"] = f"{day}T19:00:00+08:00"
    package["calendar"] = {day: ["SSE", "SZSE"]}
    item = package["securities"]["600083"]
    item.update(listing=day, listing_announced_at="2009-12-30", first_trade=day)
    package["securities"] = {"600083": item}
    for name in ("daily", "status"):
        row = next(r for r in package[name] if r["symbol"] == "600083")
        package[name] = [{**row, "date": day, "available_at": f"{day}T15:31:00+08:00"}]
    path = root / "directory.json"
    path.write_text(json.dumps(package))
    return _publish(root, capsys, "import-daily", path)["version_id"]


def test_three_rosters_at_three_dates_keep_the_actual_source_update(tmp_path, capsys):
    dates = {"2010-01-04": "2010-01-04", "2024-04-29": "2024-04-29", "2024-12-31": "2024-12-30"}
    sizes = {"hs300": 300, "sz50": 50, "zz500": 500}
    package = {
        "schema": "cn-membership-v1", "data_kind": "synthetic", "source": "invented",
        "license": {"reference": "fixture", "scope": "private_research_and_archive"},
        "collected_at": "2025-01-02T17:00:00+08:00", "snapshots": [],
    }
    for series, size in sizes.items():
        for day, update in dates.items():
            package["snapshots"].append({
                "series": series, "query_date": day, "update_date": update,
                "effective_date": update, "available_at": f"{day}T15:31:00+08:00",
                "members": ["600083", *[str(688000 + i) for i in range(1, size)]],
            })
    path = tmp_path / "three.json"
    path.write_text(json.dumps(package))
    snapshot = _publish(tmp_path, capsys, "import-membership", path)["snapshot_id"]
    for day, expected in dates.items():
        pins = ["--version", _dated_directory(tmp_path, capsys, day), "--snapshots", snapshot]
        for series, size in sizes.items():
            report = _read(tmp_path, capsys, pins, series, day)
            assert report["data_kind"] == "synthetic" and report["formal_validation_eligible"] is False
            assert report["query_date"] == day and report["update_date"] == expected
            assert report["source_count"] == size
            assert report["members"] == [{"symbol": "600083"}]
            assert report["member_count"] == 1 and report["excluded_count"] == size - 1
            assert report["full_index_verified"] is False
            assert report["reserved"]["index_weights"]["status"] == "RESERVED"
            assert report["reserved"]["exact_effective_time"]["status"] == "RESERVED"


def test_membership_fences_review_unknowns_dates_and_exact_boundaries(tmp_path, capsys):
    pins = _pins(tmp_path, capsys)
    early = _read(tmp_path, capsys, pins, "hs300", DAYS[0], clock="15:59:59")
    assert early["coverage"] == "UNAVAILABLE" and early["quality"] == "BLOCKED"
    assert early["source_count"] is None and not early["members"]
    assert "600083" not in json.dumps(early)
    first = _read(tmp_path, capsys, pins, "hs300", DAYS[0])
    assert first["excluded_count"] == 3 and first["outside_main_board_count"] == 2
    assert first["unmatched_main_count"] == 1 and first["coverage"] == "PARTIAL"
    assert first["quality"] == "WARNING" and first["evidence_level"] == "L3"
    # A date-only disclosure cannot inform a decision on that day.
    assert not _read(tmp_path, capsys, pins, "zz500", DAYS[1])["members"]
    carried = _read(tmp_path, capsys, pins, "zz500", DAYS[2], "--max-age-days", "6")
    assert carried["members"] == [{"symbol": "000004"}] and carried["age_days"] == 6
    assert carried["coverage"] == "STALE" and carried["quality"] == "WARNING"
    assert not _read(tmp_path, capsys, pins, "zz500", DAYS[2], "--max-age-days", "5")["members"]
    # Do not use a later query for its earlier source update; do not use a known future change.
    for day in DAYS[1:]:
        before = _read(tmp_path, capsys, pins, "hs300", day, "--max-age-days", "10")
        assert before["query_date"] == DAYS[0] and "002001" not in json.dumps(before)
    after = _read(tmp_path, capsys, pins, "hs300", "2024-05-07", "--max-age-days", "1")
    assert after["update_date"] == DAYS[1] and after["members"] == [{"symbol": "002001"}]
    assert not _read(tmp_path, capsys, pins, "sz50", DAYS[2])["members"]
    assert not _read(tmp_path, capsys, pins, "sz50", DAYS[1], "--purpose", "review")["members"]
    review = _read(tmp_path, capsys, pins, "sz50", DAYS[2], "--purpose", "review")
    assert review["members"] == [{"symbol": "600083"}]
    assert review["effective_date"] is review["available_at"] is None
    assert review["purpose"] == "review" and review["decision_eligible"] is False


def test_industry_uses_latest_whole_period_not_latest_per_stock(tmp_path, capsys):
    pins = _pins(tmp_path, capsys)
    before = _read(tmp_path, capsys, pins, "industry", DAYS[0], "--max-age-days", "365")
    assert before["coverage"] == "UNAVAILABLE" and not before["members"]
    earlier = _read(tmp_path, capsys, pins, "industry", DAYS[2], "--max-age-days", "6")
    assert earlier["taxonomy_version"] == "v1" and earlier["missing_count"] == 1
    assert earlier["missing_symbols"] == ["002001"] and "新行业" not in str(earlier)
    assert earlier["members"] == [{"symbol": "000004", "industry": "旧行业"},
                                  {"symbol": "600083", "industry": "旧行业"}]
    report = _read(tmp_path, capsys, pins, "industry", DAYS[2], clock="16:01:00")
    assert report["coverage"] == "PARTIAL" and report["missing_symbols"] == ["000004", "002001"]
    assert report["taxonomy"] == "invented" and report["taxonomy_version"] is None
    assert report["members"] == [{"symbol": "600083", "industry": "新行业"}]
    assert report["reserved"]["taxonomy_version"]["status"] == "RESERVED"
    assert report["quality"] == "WARNING" and "旧行业" not in str(report)


@pytest.mark.parametrize("change", [
    {"members": ["000004", "000004"]}, {"members": ["000004", "518880"]},
    {"update_date": "2024-04-30"}, {"available_at": "2024-05-09T00:00:00+08:00"},
    {"weights": [1]}, {"effective_date": "unknown"}, {"series": "current"},
    {"query_date": "2024-05-06"}, {"members": [600083]},
])
def test_malformed_snapshots_are_not_published(tmp_path, capsys, change):
    data = json.loads((EXAMPLES / "membership-synthetic.json").read_text())
    data["snapshots"][0].update(change)
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(data))
    rejected = _publish(tmp_path, capsys, "import-membership", path, code=2)
    assert "snapshot_id" not in rejected


def test_older_source_period_cannot_replace_a_newer_one(tmp_path, capsys):
    data = json.loads((EXAMPLES / "membership-synthetic.json").read_text())
    data["snapshots"][1]["update_date"] = "2024-04-25"
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(data))
    rejected = _publish(tmp_path, capsys, "import-membership", path, code=2)
    assert "update_date" in rejected["error"]


def test_operator_pins_license_and_replay_without_implicit_upgrade(tmp_path, capsys):
    pins = _pins(tmp_path, capsys)
    original = _read(tmp_path, capsys, pins, "hs300", DAYS[0])
    package = json.loads((EXAMPLES / "membership-synthetic.json").read_text())
    package["snapshots"][0]["members"] = ["000004"]
    revised = _pins(tmp_path, capsys, package)
    assert revised != pins
    assert _read(tmp_path, capsys, revised, "hs300", DAYS[0])["source_count"] == 1
    assert _read(tmp_path, capsys, pins, "hs300", DAYS[0]) == original
    path = tmp_path / "source.json"
    data_report(tmp_path, capsys, "import-membership", "--file", path, "--sha256", pins[-1], code=2)
    package["license"]["scope"] = "display_only"
    path.write_text(json.dumps(package))
    rejected = _publish(tmp_path, capsys, "import-membership", path, code=2)
    assert "license" in rejected["error"] and "snapshot_id" not in rejected


def test_operator_only_and_fail_closed_queries(tmp_path, capsys):
    pins = _pins(tmp_path, capsys)
    args = ["membership", *pins, "--series", "hs300", "--date", DAYS[0], "--as-of", f"{DAYS[0]}T16:00:00+08:00"]
    run = module_cli("prajna_core.data", *args, cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0 and json.loads(run.stdout)["member_count"] == 2
    for module, command in (
        ("prajna_core.discovery", args), ("prajna_core.data", [*args, "--date", DAYS[2]]),
        ("prajna_core.data", [*args, "--max-age-days", "-1"]),
        ("prajna_core.data", [*args[:4], "0" * 64, *args[5:]]),
        ("prajna_core.data", [*args[:-1], f"{DAYS[1]}T16:00:00+08:00"]),
    ):
        run = module_cli(module, *command, cwd=tmp_path, env=offline_env(tmp_path))
        assert run.returncode == 2 and "600083" not in run.stdout + run.stderr
