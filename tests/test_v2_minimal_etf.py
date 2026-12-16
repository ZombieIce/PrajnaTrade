"""Synthetic public Minimal ETF acquisition, import and pinned operator coverage."""

import hashlib
import json

import pytest
from cli_helpers import assert_hex, data_report, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

SAMPLE = repo_root() / "examples/minimal-etf-synthetic.json"
THREE = ("511260", "513300", "518880")
WINDOW = ("--start", "2024-04-29", "--end", "2024-04-30")


def _symbols(symbols=THREE):
    return [arg for s in symbols for arg in ("--symbol", s)]


def _request(root, symbols=THREE):
    return ["minimal-etf", "--workspace", str(root), *_symbols(symbols)]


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


def test_minimal_short_lived_commands_read_parquet_serially(tmp_path, capsys, monkeypatch):
    import pyarrow.parquet as pq

    # Decode the synthetic partitions normally while observing the Arrow boundary.
    # Checking JSON alone would miss an intermittent shutdown hang.
    modes = []
    read = pq.ParquetFile.read

    def observed(file, *args, **kwargs):
        modes.append(kwargs.get("use_threads", True))
        return read(file, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read", observed)
    command = ["minimal-etf", *_symbols()]
    first = data_report(tmp_path, capsys, *command, *_file(SAMPLE))
    assert modes and all(mode is False for mode in modes)
    modes.clear()
    pinned = data_report(tmp_path, capsys, *command, "--version", first["version_id"])
    assert modes and all(mode is False for mode in modes)
    assert pinned == first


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


def test_minimal_preview_from_empty_workspace_is_the_exact_etf_plan(tmp_path, capsys):
    report = data_report(tmp_path, capsys, "minimal-etf", *_symbols(), *WINDOW, "--preview")
    producer = data_report(tmp_path, capsys, "acquire-daily", "--asset", "etf", "--profile", "minimal",
                           "--symbols", *THREE, *WINDOW, "--preview")
    assert report["scope"] == "minimal_etf"
    assert report["plan_id"] == producer["plan_id"]
    assert report["plan"]["upstream"] == "exact_etfs" and report["plan"]["market"] is None
    assert report["plan"]["codes"] == ["sh.511260", "sh.513300", "sh.518880"]
    assert report["estimate"]["queries"] == 7 and report["requests"] == 0
    assert not (tmp_path / "PrajnaData").exists()


def _capture(tmp_path):
    tables = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_text())
    bars = tables["bars"]
    bars["sh.511260"]["rows"][1][7:9] = ["0", "0"]
    bars["sh.513300"]["rows"].pop(0)
    bars["sh.518880"]["rows"][1][2:] = ["", "", "", "", "9", "0", "0", "3", "0"]
    packet = tmp_path / "invented.json"
    packet.write_text(json.dumps(tables))
    return packet


def _sample_query(packet):
    return ["minimal-etf", *_symbols(), *WINDOW, "--synthetic-sha256", hashlib.sha256(packet.read_bytes()).hexdigest()]


def test_installed_minimal_initializes_only_selected_funds_and_reuses_without_input(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    packet = _capture(tmp_path)
    env = {**os.environ, **offline_env(tmp_path)}
    entry = Path(sys.executable).with_name("prajna-data")
    query = [*WINDOW, "--synthetic-sha256", hashlib.sha256(packet.read_bytes()).hexdigest()]

    def installed(*options):
        run = subprocess.run(
            [entry, *_request(tmp_path), *options], cwd=tmp_path, env=env,
            capture_output=True, text=True, timeout=60,
        )
        assert run.returncode == 0, run.stdout or run.stderr
        return json.loads(run.stdout)

    preview = installed(*query, "--preview")
    pins = ["--archive-reference", "fixture-v1", "--confirm-private-archive", preview["plan_id"]]
    first = installed(*query, *pins, "--execute", "--synthetic-sdk", packet)
    assert first["scope"] == "minimal_etf" and not first["reused"]
    assert first["data_kind"] == "synthetic" and first["source_assurance"] == "synthetic_capture"
    assert first["units"]["etf_volume"] == "units" and first["units"]["etf_close"] == "CNY/unit"
    assert first["price_basis"] == "unadjusted" and first["formal_validation_eligible"] is False
    assert_hex(first["version_id"])
    assert_hex(first["receipt_id"])
    funds = first["securities"]
    assert set(funds) == set(THREE)
    assert funds["511260"]["zero_volume_dates"] == ["2024-04-30"]
    assert funds["511260"]["missing_dates"] == []
    assert funds["513300"]["first_quote"] == "2024-04-30"
    assert funds["513300"]["missing_dates"] == ["2024-04-29"]
    assert funds["518880"]["last_quote"] == "2024-04-29"
    assert funds["518880"]["missing_dates"] == funds["518880"]["suspended_dates"] == ["2024-04-30"]
    assert funds["518880"]["zero_volume_dates"] == []
    packet.unlink()
    replay = installed(*query, *pins, "--offline")
    assert replay["requests"] == 0 and replay["reused"]
    assert replay["version_id"] == first["version_id"]
    assert replay["securities"] == installed("--version", first["version_id"])["securities"] == funds


def test_minimal_transient_gaps_are_not_a_publication_or_an_offline_cache(tmp_path, capsys):
    packet = _capture(tmp_path)
    query = _sample_query(packet)
    transient = data_report(tmp_path, capsys, *query, "--execute", "--synthetic-sdk", packet, code=3)
    assert transient["reason"] == "archive_permission_required" and transient["retention"] == "none"
    assert transient["securities"]["511260"]["zero_volume_dates"] == ["2024-04-30"]
    assert transient["securities"]["513300"]["missing_dates"] == ["2024-04-29"]
    assert transient["securities"]["518880"] == {
        "first_quote": "2024-04-29", "last_quote": "2024-04-29",
        "zero_volume_dates": [], "missing_dates": ["2024-04-30"], "suspended_dates": ["2024-04-30"],
    }
    assert transient["units"]["etf_volume"] == "units"
    assert not set(transient) & {"version_id", "package_sha256", "capture_sha256", "receipt_id", "license"}
    miss = data_report(tmp_path, capsys, *query, "--offline", code=3)
    assert miss["reason"] == "no_authorized_exact_handoff" and miss["requests"] == 0
    assert "securities" not in miss and not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("extra", [
    ("--symbol", "511260"), ("--symbol", "600000"), ("--source", "other"),
    ("--sha256", "a" * 64), ("--expect-data-kind", "real"), ("--license-reference", "other"),
])
def test_minimal_plan_rejects_ambiguous_symbol_or_file_options(tmp_path, capsys, extra):
    rejection = data_report(tmp_path, capsys, "minimal-etf", *_symbols(), *WINDOW, "--preview", *extra, code=2)
    assert rejection["error"] == "plan_rejected"
    assert not (tmp_path / "PrajnaData").exists()


def test_minimal_local_options_do_not_silently_ignore_online_scope(tmp_path, capsys):
    for inputs in (_file(SAMPLE), ["--version", "a" * 64]):
        rejection = data_report(tmp_path, capsys, "minimal-etf", *_symbols(), *inputs, *WINDOW, code=2)
        assert "Do not combine" in rejection["error"]
    assert not (tmp_path / "PrajnaData").exists()


def test_minimal_plan_must_match_grant_before_publication_and_offline_reuse(tmp_path, capsys):
    packet = _capture(tmp_path)
    query = _sample_query(packet)
    plan = data_report(tmp_path, capsys, *query, "--preview")
    pins = ["--archive-reference", "fixture-v1", "--confirm-private-archive", plan["plan_id"]]
    for mode in ("--offline", "--execute"):
        rejected = data_report(tmp_path, capsys, *query, *pins[:-1], "a" * 64, mode, code=2)
        assert rejected["error"] == "permission_rejected"
    assert not (tmp_path / "PrajnaData").exists()
    published = data_report(tmp_path, capsys, *query, *pins, "--execute", "--synthetic-sdk", packet)
    version = published["version_id"]
    diagnosed = data_report(tmp_path, capsys, "diagnose", "--version", version, "--symbols", "511260",
                            "--fields", "etf_close", "--purpose", "decision")
    assert diagnosed["publication"]["source_assurance"] == "synthetic_capture"
    assert diagnosed["publication"]["collected_at"] == published["collected_at"]
    # Break the archived upstream capture; a fresh copy is still available, but must not be used.
    key = published["capture_sha256"]
    (tmp_path / "PrajnaData" / "market_data" / "daily_sources" / key[:2] / key).write_bytes(b"damaged")
    for options in (("--offline",), ("--execute", "--synthetic-sdk", packet)):
        failed = data_report(tmp_path, capsys, *query, *pins, *options, code=2)
        assert failed["error"] == "archive_rejected" and "securities" not in failed


def test_minimal_empty_etfs_with_permission_remain_unpublished(tmp_path, capsys):
    packet = _capture(tmp_path)
    tables = json.loads(packet.read_text())
    for bars in tables["bars"].values():
        bars["rows"] = []
    packet.write_text(json.dumps(tables))
    query = _sample_query(packet)
    plan = data_report(tmp_path, capsys, *query, "--preview")
    report = data_report(tmp_path, capsys, *query, "--archive-reference", "fixture-v1",
                         "--confirm-private-archive", plan["plan_id"], "--execute", "--synthetic-sdk", packet, code=3)
    assert report["reason"] == "no_publishable_daily_rows" and "version_id" not in report
    assert set(report["securities"]) == set(THREE)
    for security in report["securities"].values():
        assert security["first_quote"] is security["last_quote"] is None
        assert security["missing_dates"] == ["2024-04-29", "2024-04-30"]
        assert not security["zero_volume_dates"]
    assert not (tmp_path / "PrajnaData").exists()


def test_minimal_no_retry_preview_lowers_only_execution_budget(tmp_path, capsys):
    options = ["minimal-etf", *_symbols(), *WINDOW, "--preview"]
    normal = data_report(tmp_path, capsys, *options)
    once = data_report(tmp_path, capsys, *options, "--no-retry")
    assert normal["estimate"]["attempt_limit"] == 2
    assert once["estimate"] == {**normal["estimate"], "attempt_limit": 1}
    assert once["estimate"]["queries"] == 7 and once["estimate"]["seconds_per_attempt"] == 35
    assert once["plan"] == normal["plan"] and once["plan_id"] == normal["plan_id"]
    assert once["requests"] == 0 and once["retention"] == "none"
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("failure", ["timeout", "disconnected", "eof"])
@pytest.mark.parametrize("once", [False, True])
def test_minimal_no_retry_caps_worker_starts_and_skips_backoff(tmp_path, capsys, monkeypatch, failure, once):
    import subprocess
    import time

    starts, sleeps = [], []

    def failed(argv, *, input, timeout, **kwargs):
        starts.append((json.loads(input)["plan"]["codes"], timeout))
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, timeout)
        header = {"error": "disconnected", "requests": 1}
        if failure == "eof":
            header["transport_disconnected"] = True
        return subprocess.CompletedProcess(argv, 0, json.dumps(header).encode() + b"\n", stderr=b"")

    monkeypatch.setattr(subprocess, "run", failed)
    monkeypatch.setattr(time, "sleep", sleeps.append)
    policy = ["--no-retry"] if once else []
    result = data_report(tmp_path, capsys, "minimal-etf", *_symbols(), *WINDOW, "--execute", *policy, code=3)
    attempts = 1 if once else 2
    assert starts == [(["sh.511260", "sh.513300", "sh.518880"], 35)] * attempts
    assert sleeps == ([] if once else [1])
    assert result["attempts"] == result["estimate"]["attempt_limit"] == attempts
    reason = "timeout" if failure == "timeout" else "disconnected"
    assert result["reason"] == reason and result["status"] == "partial"
    assert result["requests"] == (None if failure == "timeout" else attempts)
    assert [item["outcome"] for item in result["source_progress"]] == [reason] * attempts
    assert not {"securities", "coverage", "version_id", "receipt_id"} & result.keys()
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("options", [
    ("--version", "a" * 64), ("--file", str(SAMPLE), "--sha256", "a" * 64),
    (*WINDOW, "--offline"), (*WINDOW, "--check-isolation"),
    (*WINDOW, "--preview", "--synthetic-sha256", "a" * 64),
    (*WINDOW, "--execute", "--synthetic-sha256", "a" * 64, "--synthetic-sdk", str(SAMPLE)),
])
def test_no_retry_rejects_non_source_modes_before_io(tmp_path, capsys, monkeypatch, options):
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected worker"))
    result = data_report(tmp_path, capsys, "minimal-etf", *_symbols(), "--no-retry", *options, code=2)
    if options[0] in ("--version", "--file"):
        assert "Do not combine" in result["error"]
    else:
        assert result["error"] == "plan_rejected"
    assert not (tmp_path / "PrajnaData").exists()


def test_no_retry_does_not_change_generic_mainboard_acquisition(tmp_path, capsys):
    from prajna_core.data.cli import main

    board = ["acquire-daily", "--asset", "stock", "--market", "cn_main_board", "--profile", "standard",
             *WINDOW, "--preview"]
    report = data_report(tmp_path, capsys, *board)
    assert report["estimate"]["attempt_limit"] == 2 and report["estimate"]["command_budget_seconds"] == 180
    with pytest.raises(SystemExit) as error:
        main([*board, "--workspace", str(tmp_path), "--no-retry"])
    assert error.value.code == 2 and "--no-retry" in capsys.readouterr().err


def test_no_retry_does_not_authorize_retention_or_weaken_scope_binding(tmp_path, capsys, monkeypatch):
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected worker"))
    request = ["minimal-etf", *_symbols(), *WINDOW, "--no-retry"]
    plan = data_report(tmp_path, capsys, *request, "--preview")
    for invalid in (
        ["--confirm-private-archive", plan["plan_id"]],
        ["--archive-reference", "fixture-v1", "--confirm-private-archive", plan["plan_id"]],
        ["--archive-reference", "unverified", "--confirm-private-archive", "a" * 64],
    ):
        result = data_report(tmp_path, capsys, *request, "--execute", *invalid, code=2)
        assert result["error"] == "permission_rejected"
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("mode", ["--offline", "--execute"])
def test_quarantined_grant_stops_before_cache_lookup_or_collection(tmp_path, capsys, monkeypatch, mode):
    from prajna_core.data import acquisition

    def denied(*args, **kwargs):
        pytest.fail("Quarantined grant reached market storage or collector")

    monkeypatch.setattr(acquisition, "acquired_version", denied)
    monkeypatch.setattr(acquisition, "collect_sdk", denied)
    request = ["minimal-etf", *_symbols(), *WINDOW]
    plan = data_report(tmp_path, capsys, *request, "--preview")
    rejected = data_report(tmp_path, capsys, *request, mode, "--archive-reference", "QuArAnTiNeD",
                           "--confirm-private-archive", plan["plan_id"], code=2)
    assert rejected["error"] == "permission_rejected"
    assert not (tmp_path / "PrajnaData").exists()
