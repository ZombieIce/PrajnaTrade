"""Synthetic public Minimal ETF import and pinned operator reads only."""

import hashlib
import json

import pytest
from cli_helpers import assert_hex, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

SAMPLE = repo_root() / "examples/minimal-etf-synthetic.json"
THREE = ("511260", "513300", "518880")


def _request(root, symbols=THREE):
    return ["minimal-etf", "--workspace", str(root), *(arg for s in symbols for arg in ("--symbol", s))]


def _file(path):
    return ["--file", str(path), "--sha256", hashlib.sha256(path.read_bytes()).hexdigest()]


def test_three_etfs_gap_on_whole_pool_absence_and_offline_reuse(tmp_path):
    path = tmp_path / "local.json"
    path.write_bytes(SAMPLE.read_bytes())
    env = offline_env(tmp_path)
    argv = _request(tmp_path)
    run = module_cli("prajna_core.data", *argv, *_file(path), env=env, cwd=tmp_path)
    assert run.returncode == 0, run.stdout or run.stderr
    report = json.loads(run.stdout)
    assert report["scope"] == "minimal_etf" and report["data_kind"] == "synthetic"
    assert not report["formal_validation_eligible"]
    assert report["source"] == "synthetic-etf" and report["package_sha256"] == _file(path)[-1]
    assert report["units"]["etf_volume"] == "units" and report["units"]["etf_close"] == "CNY/unit"
    assert report["price_basis"] == "unadjusted"
    assert_hex(report["version_id"])
    funds = report["securities"]
    assert set(funds) == set(THREE)
    d24, d25, d26, d27 = ("2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27")
    for symbol, first, last, missing in [
        ("511260", d24, d27, [d26]), ("513300", d25, d25, [d24, d26, d27]), ("518880", d27, d27, [d25, d26]),
    ]:
        item = funds[symbol]
        assert (item["first_quote"], item["last_quote"]) == (first, last)
        assert item["latest_settled_session"] == d27
        assert item["missing_dates"] == missing
        assert item["zero_volume_dates"] == ([d25] if symbol == "511260" else [])
        assert item["suspended_dates"] == ([d26] if symbol == "513300" else [])
    path.unlink()
    read = module_cli("prajna_core.data", *argv, "--version", report["version_id"], env=env, cwd=tmp_path)
    assert read.returncode == 0, read.stdout or read.stderr
    assert run.stdout == read.stdout


def test_only_requested_etfs_can_be_archived_and_offline_selection_must_exist(tmp_path, capsys):
    from prajna_core.data.cli import main

    one = _request(tmp_path, ["513300"])
    for args in [one, _request(tmp_path, [*THREE, "159612"]), _request(tmp_path, [*THREE, "513300"])]:
        assert main([*args, *_file(SAMPLE)]) == 2
        assert "ETF" in json.loads(capsys.readouterr().out)["error"]
    control = _request(tmp_path / "control")
    assert main([*control, *_file(SAMPLE)]) == 0
    version = json.loads(capsys.readouterr().out)["version_id"]
    assert main([*one, "--version", version]) == 2  # rejected requests did not publish the package
    capsys.readouterr()
    assert main([*_request(tmp_path / "control", ["513300"]), "--version", version]) == 0
    assert set(json.loads(capsys.readouterr().out)["securities"]) == {"513300"}
    assert main([*_request(tmp_path / "control", ["159612"]), "--version", version]) == 2
    assert "159612" in json.loads(capsys.readouterr().out)["error"]

    mixed = repo_root() / "examples/daily-synthetic.json"
    assert main([*_request(tmp_path, ["000066", "513300"]), *_file(mixed)]) == 2
    assert "ETF" in json.loads(capsys.readouterr().out)["error"]


def test_other_source_cannot_fill_gaps_and_incomplete_calendar_disclosed(tmp_path, capsys):
    from prajna_core.data.cli import main

    request = _request(tmp_path, ["511260"])
    path = tmp_path / "one.json"
    package = json.loads(SAMPLE.read_text())
    package["securities"] = {"511260": package["securities"]["511260"]}
    package["securities"]["511260"].update(listing="2026-11-20", delisting="2026-11-27")
    package["status"] = package["status"][:1]
    snapshots = []
    for name, row in [("source-a", package["daily"][0]), ("source-b", package["daily"][2])]:
        package.update(source=name, daily=[row])
        path.write_text(json.dumps(package))
        assert main([*request, *_file(path)]) == 0
        snapshots.append(json.loads(capsys.readouterr().out))
    assert snapshots[0]["version_id"] != snapshots[1]["version_id"]
    for result, missing in zip(snapshots, ["2026-11-25", "2026-11-24"], strict=True):
        assert main([*request, "--version", result["version_id"]]) == 0
        assert json.loads(capsys.readouterr().out) == result
        security = result["securities"]["511260"]
        assert security["missing_dates"] == [missing, "2026-11-26"]
        assert security["calendar_starts_after_listing"] is True
    assert snapshots[1]["securities"]["511260"]["first_quote"] == "2026-11-25"
    assert snapshots[1]["securities"]["511260"]["zero_volume_dates"] == ["2026-11-25"]


def test_unsettled_bar_not_mistaken_for_settled_coverage_and_absent_etf_not_dropped(tmp_path, capsys):
    from prajna_core.data.cli import main

    package = json.loads(SAMPLE.read_text())
    single = package["daily"][3]
    single.update(date="2026-11-30", available_at="2026-11-30T15:30:00+08:00", volume=0, amount="0")
    package["daily"] = [single]
    path = tmp_path / "pending.json"
    path.write_text(json.dumps(package))
    assert main([*_request(tmp_path), *_file(path)]) == 0
    funds = json.loads(capsys.readouterr().out)["securities"]
    assert set(funds) == set(THREE)
    assert funds["511260"]["first_quote"] is None and funds["511260"]["last_quote"] is None
    assert len(funds["511260"]["missing_dates"]) == 4
    assert funds["518880"]["first_quote"] == "2026-11-30"
    assert funds["518880"]["last_settled_quote"] is None
    assert funds["518880"]["zero_volume_dates"] == ["2026-11-30"]
    assert len(funds["518880"]["missing_dates"]) == 3


def test_only_one_declared_source_and_no_discovery_route(tmp_path):
    env = offline_env(tmp_path)
    argv = _request(tmp_path)
    for args in [
        [*_file(SAMPLE), "--file", SAMPLE],
        [*_file(SAMPLE), "--sha256", _file(SAMPLE)[-1]],
        [*_file(SAMPLE), "--version", "a" * 64],
        ["--version", "a" * 64, "--version", "b" * 64],
        ["--file", SAMPLE],
        ["--version", "a" * 64, "--sha256", "b" * 64],
    ]:
        run = module_cli("prajna_core.data", *argv, *args, env=env, cwd=tmp_path)
        assert run.returncode == 2 and "Traceback" not in run.stderr
        assert "--" in (run.stdout or run.stderr)
    run = module_cli("prajna_core.discovery", *argv, *_file(SAMPLE), env=env, cwd=tmp_path)
    assert run.returncode == 2


def test_reject_unverified_sources_units_and_prices_before_publication(tmp_path, capsys):
    from prajna_core.data.cli import main

    path = tmp_path / "bad.json"
    argv = _request(tmp_path)
    for target, key, value, reason in [
        ("units", "etf_volume", "lots", "units"),
        ("units", "etf_close", "CNY/share", "units"),
        ("daily", "volume", 1, "amount"),  # lots passed off as units: 100x implied price
        ("daily", "close", "101.000", "OHLC"),
        ("daily", "source", "other", "fields"),
        ("header", "price_basis", "adjusted", "price_basis"),
    ]:
        package = json.loads(SAMPLE.read_text())
        {"units": package["units"], "daily": package["daily"][0], "header": package}[target][key] = value
        path.write_text(json.dumps(package))
        assert main([*argv, *_file(path)]) == 2
        rejection = json.loads(capsys.readouterr().out)
        assert reason in rejection["error"] and "version_id" not in rejection
        assert_hex(rejection["rejection_id"])


def test_shenzhen_uses_its_own_sessions_not_shanghai(tmp_path, capsys):
    from prajna_core.data.cli import main

    package = json.loads(SAMPLE.read_text().replace("518880", "159612"))
    package["securities"]["159612"]["exchange"] = "SZSE"
    package["calendar"]["2026-11-26"] = ["SSE"]
    path = tmp_path / "both.json"
    path.write_text(json.dumps(package))
    assert main([*_request(tmp_path, ["511260", "513300", "159612"]), *_file(path)]) == 0
    funds = json.loads(capsys.readouterr().out)["securities"]
    assert funds["159612"]["missing_dates"] == ["2026-11-25"]
    assert funds["511260"]["missing_dates"] == ["2026-11-26"]


def test_minimal_file_checks_the_same_local_origin_but_version_never_accepts_new_pins(tmp_path, capsys):
    from prajna_core.data.cli import main

    request = _request(tmp_path)
    pins = ["--expect-data-kind", "synthetic", "--source", "synthetic-etf", "--license-reference", "fixture-v1"]
    assert main([*request, *_file(SAMPLE), *pins]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["source_assurance"] == "declaration_only"
    assert main([*request, "--version", result["version_id"], *pins]) == 2
    assert "--file" in json.loads(capsys.readouterr().out)["error"]
    assert main([*request, *_file(SAMPLE), *pins[:-1], "another"]) == 2
    assert "--license-reference" in json.loads(capsys.readouterr().out)["error"]
