"""#223: four independent packages through the offline data operator."""
import json
from hashlib import sha256

import pytest
from cli_helpers import data_report, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

SAMPLE = repo_root() / "examples/field-diagnostics-synthetic.json"


def test_catalog_never_promises_coverage_or_fetches_reserved_fields(tmp_path):
    run = module_cli("prajna_core.data", "diagnose", cwd=tmp_path)
    assert run.returncode == 0, run.stderr or run.stdout
    report = json.loads(run.stdout)
    assert report["scope"] == "field_catalog"
    assert report["packages"] == {
        "daily": "日频基础", "universe": "市值与股票池", "financial": "财务与估值", "etf": "ETF",
    }
    fields = report["fields"]
    assert fields["close"]["package"] == "daily"
    assert fields["close"]["unit"] == "CNY/share"
    assert fields["total_market_cap"]["package"] == "universe"
    assert fields["total_market_cap"]["kind"] == "derived"
    assert "decision" not in fields["net_profit"]["uses"]
    assert fields["net_profit"]["package"] == "financial"
    assert fields["etf_nav"]["package"] == "etf"
    for key in ("free_float_shares", "etf_shares", "pit_adjusted_close", "financial_revision_chain"):
        assert fields[key]["reserved_reason"]
    assert all("availability" not in field for field in fields.values())
    assert not list(tmp_path.iterdir())


def test_coverage_cutoff_and_quality_do_not_propagate_between_packages(tmp_path):
    run = module_cli(
        "prajna_core.data", "diagnose", "--sample", SAMPLE, "--symbols", "600083", "513300",
        "--fields", "close", "volume", "total_shares", "net_profit", "free_float_shares", "etf_close",
        "--purpose", "decision", cwd=tmp_path, env=offline_env(tmp_path),
    )
    assert run.returncode == 0, run.stderr or run.stdout
    report = json.loads(run.stdout)
    assert (report["scope"], report["data_kind"]) == ("field_diagnostics", "synthetic")
    assert report["query_interval"] == {"start": "2026-11-25", "end": "2026-11-29"}
    assert report["latest_settled_by_exchange"]["SSE"] == "2026-11-27"
    assert not report["formal_validation_eligible"]
    stock = report["symbols"]["600083"]
    assert report["symbols"]["513300"]["etf_close"]["quality"] == "PASS"
    assert report["symbols"]["513300"]["close"]["quality"] == "BLOCKED"
    assert stock["close"]["availability"] == "READY" and stock["close"]["quality"] == "PASS"
    assert stock["volume"]["availability"] == "PARTIAL"
    assert stock["volume"]["missing_dates"] == ["2026-11-26"]
    assert stock["volume"]["available_through"] == "2026-11-27"
    assert stock["volume"]["quality"] == "WARNING"
    assert stock["total_shares"]["availability"] == "STALE"
    assert stock["total_shares"]["available_through"] == "2026-11-26"
    assert stock["net_profit"]["availability"] == "UNAVAILABLE"
    assert stock["net_profit"]["reason"] == "source_timeout"
    assert stock["free_float_shares"]["availability"] == "RESERVED"
    assert stock["free_float_shares"]["available_through"] is None
    for key in ("net_profit", "free_float_shares"):
        assert stock[key]["quality"] == "BLOCKED"
        assert stock[key]["impact"] and stock[key]["recovery"]
    assert [path.name for path in tmp_path.iterdir()] == ["sitecustomize.py"]


def test_ready_coverage_does_not_clear_late_or_retrospective_decision_inputs(tmp_path):
    data = json.loads(SAMPLE.read_text())
    etf = data["securities"]["513300"]["fields"]
    etf["etf_nav"] = {
        "source": "synthetic-nav", "unit": "CNY/unit",
        "observations": {"2026-11-27": {"value": 1, "available_at": "2026-11-27T15:00:00+08:00"}},
    }
    etf["etf_close"]["observations"]["2026-11-27"]["available_at"] = "2026-11-27T07:31:01Z"
    sample = tmp_path / "late.json"
    sample.write_text(json.dumps(data))
    reports = {}
    for purpose in ("decision", "review"):
        run = module_cli(
            "prajna_core.data", "diagnose", "--sample", sample, "--package", "etf", "--symbols", "513300",
            "--start", "2026-11-27", "--end", "2026-11-27", "--purpose", purpose, cwd=tmp_path,
        )
        assert run.returncode == 0, run.stderr or run.stdout
        report = json.loads(run.stdout)
        assert report["purpose"] == purpose and "close" not in report["fields"]
        reports[purpose] = report["symbols"]["513300"]
    late = reports["decision"]["etf_close"]
    assert late["availability"] == "READY"
    assert late["checks"]["time_leakage"] == late["quality"] == "BLOCKED"
    assert late["affected_dates"] == ["2026-11-27"] and late["available_through"] is None
    assert reports["decision"]["etf_nav"]["quality"] == "BLOCKED"
    assert reports["decision"]["etf_nav"]["reason"] == "unsupported_purpose"
    assert reports["review"]["etf_close"]["quality"] == reports["review"]["etf_nav"]["quality"] == "PASS"
    assert reports["review"]["etf_nav"]["available_through"] == "2026-11-27"


def test_bad_units_source_conflict_and_bad_values_are_field_local_even_with_complete_dates(tmp_path):
    data = json.loads(SAMPLE.read_text())
    stock = data["securities"]["600083"]["fields"]
    stock["volume"]["unit"] = "lots"
    stock["amount"] = None
    stock["open"] = json.loads(json.dumps(stock["close"]))
    stock["open"]["observations"]["2026-11-26"]["value"] = -1
    stock["low"] = json.loads(json.dumps(stock["close"]))
    stock["low"]["observations"]["2026-11-27"]["reference"] = {"source": "synthetic-2", "value": 13}
    stock["high"] = json.loads(json.dumps(stock["close"]))
    del stock["high"]["observations"]["2026-11-25"]["available_at"]
    stock["free_float_shares"] = stock["open"]
    sample = tmp_path / "conflict.json"
    sample.write_text(json.dumps(data))
    run = module_cli(
        "prajna_core.data", "diagnose", "--sample", sample, "--symbols", "600083",
        cwd=tmp_path, env=offline_env(tmp_path),
    )
    assert run.returncode == 0, run.stderr or run.stdout
    result = json.loads(run.stdout)["symbols"]["600083"]
    assert result["free_float_shares"]["availability"] == "RESERVED"
    assert result["free_float_shares"]["source"] is None
    assert result["close"]["checks"] == {
        "structure": "PASS", "cross_source": None, "time_leakage": "PASS",
        "market_plausibility": "PASS", "history_completeness": "PASS",
    }
    for key, check in (
        ("volume", "structure"), ("amount", "structure"), ("open", "market_plausibility"),
        ("low", "cross_source"), ("high", "time_leakage"),
    ):
        assert result[key]["checks"][check] == result[key]["quality"] == "BLOCKED"
    assert result["low"]["available_through"] == "2026-11-26"
    assert result["open"]["affected_dates"] == ["2026-11-26"]


def test_no_backfilling_prelisting_or_unsettled_days(tmp_path):
    data = json.loads(SAMPLE.read_text())
    data["as_of"] = "2026-11-27T15:30:59+08:00"
    stock = data["securities"]["600083"]
    stock["listing"] = "2026-11-26"
    del stock["fields"]["close"]["observations"]["2026-11-25"]
    sample = tmp_path / "narrow.json"
    sample.write_text(json.dumps(data))
    run = module_cli(
        "prajna_core.data", "diagnose", "--sample", sample, "--symbols", "600083",
        "--fields", "close", cwd=tmp_path,
    )
    assert run.returncode == 0, run.stderr or run.stdout
    report = json.loads(run.stdout)
    assert report["latest_settled_by_exchange"]["SSE"] == "2026-11-26"
    close = report["symbols"]["600083"]["close"]
    assert report["assessed_sessions"]["600083"] == ["2026-11-26"]
    assert close["available_through"] == "2026-11-26"
    assert not close["missing_dates"]


def test_invalid_queries_do_not_silently_narrow_or_publish_coverage(tmp_path):
    for args in (
        ("--fields", "unknown"), ("--fields", "close", "--package", "etf"),
        ("--symbols", "513300", "999999"), ("--start", "2026-11-25"),
        ("--start", "2026-11-20", "--end", "2026-11-27"),
    ):
        run = module_cli("prajna_core.data", "diagnose", "--sample", SAMPLE, *args, cwd=tmp_path)
        assert run.returncode == 2, run.stdout
        error = json.loads(run.stdout)
        assert error["stage"] == "diagnose" and "symbols" not in error
    forbidden = module_cli("prajna_core.discovery", "diagnose", "--sample", SAMPLE, cwd=tmp_path)
    assert forbidden.returncode == 2 and not forbidden.stdout


def test_unverifiable_evidence_never_produces_a_report(tmp_path):
    sample = tmp_path / "bad.json"
    for change in ({"data_kind": "real"}, {"as_of": "0001-01-01T00:00:00Z"}, {"as_of": "2026-11-29"}):
        data = json.loads(SAMPLE.read_text())
        sample.write_text(json.dumps(data | change))
        run = module_cli("prajna_core.data", "diagnose", "--sample", sample, cwd=tmp_path)
        assert run.returncode == 2, run.stderr
        assert json.loads(run.stdout)["status"] == "error"


def test_diagnostic_rejects_future_daily_values_dated_before_the_session(tmp_path):
    data = json.loads(SAMPLE.read_text())
    stock = data["securities"]["600083"]["fields"]
    day = "2026-11-27"
    for key, unit in (("close", "CNY/share"), ("open", "CNY/share"),
                      ("previous_close", "CNY/share"), ("total_shares", "shares")):
        stock[key] = {
            "source": "synthetic-source", "unit": unit,
            "observations": {day: {"value": 10, "available_at": "2026-11-26T09:00:00+08:00"}},
        }
    stock["volume"]["observations"][day]["available_at"] = "2026-11-27T06:59:59Z"
    data["securities"]["513300"]["fields"]["etf_close"]["observations"][day]["available_at"] = "2026-11-27T07:00:00Z"
    path = tmp_path / "clock.json"
    path.write_text(json.dumps(data))
    run = module_cli("prajna_core.data", "diagnose", "--sample", path, "--purpose", "decision",
                     "--start", day, "--end", day, cwd=tmp_path)
    assert run.returncode == 0, run.stderr
    symbols = json.loads(run.stdout)["symbols"]
    for key in ("close", "open", "volume"):
        result = symbols["600083"][key]
        assert result["quality"] == result["checks"]["time_leakage"] == "BLOCKED"
        assert result["affected_dates"] == [day] and result["available_through"] is None
    assert symbols["513300"]["etf_close"]["quality"] == "PASS"
    for key in ("total_shares", "previous_close"):
        assert symbols["600083"][key]["quality"] == "PASS"


def test_published_version_is_pinned_and_scoped_to_one_use_offline(tmp_path, capsys):
    path = repo_root() / "examples/daily-synthetic.json"
    fingerprint = sha256(path.read_bytes()).hexdigest()
    receipt = data_report(tmp_path, capsys, "import-daily", "--file", path, "--sha256", fingerprint)
    version = receipt["version_id"]
    args = (
        "diagnose", "--workspace", tmp_path, "--version", version, "--symbols", "000066", "513300",
        "--fields", "close", "volume", "st", "previous_close", "suspended", "etf_close",
        "free_float_shares", "net_profit", "--purpose", "decision",
    )
    run = module_cli("prajna_core.data", *args, cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr or run.stdout
    report = json.loads(run.stdout)
    assert report["schema"] == "cn-field-diagnostics-v1"
    assert (report["version_id"], report["data_kind"]) == (version, "synthetic")
    assert not report["formal_validation_eligible"]
    assert report["publication"]["schema"] == "cn-daily-v1"
    assert report["publication"]["package_sha256"] == fingerprint
    assert report["publication"]["license"]["scope"] == "private_research_and_archive"
    assert report["as_of"] == "2026-11-28T09:00:00+08:00"
    stock = report["symbols"]["000066"]
    assert stock["close"]["source"] == "prajna-synthetic-fixture"
    assert stock["close"]["available_through"] == stock["volume"]["available_through"] == "2026-11-26"
    assert stock["close"]["availability"] == "STALE"
    assert stock["close"]["quality"] == "WARNING"
    assert stock["previous_close"]["availability"] == "PARTIAL"
    assert stock["previous_close"]["missing_dates"] == ["2026-11-25", "2026-11-27"]
    assert stock["net_profit"]["availability"] == "UNAVAILABLE"
    assert stock["free_float_shares"]["availability"] == "RESERVED"
    assert stock["etf_close"]["reason"] == "incompatible_security_type"
    etf = report["symbols"]["513300"]
    assert etf["suspended"]["available_through"] == "2026-11-26"
    assert etf["etf_close"]["available_through"] == "2026-11-25"
    assert etf["close"]["reason"] == "incompatible_security_type"
    assert "11.99" not in run.stdout
    forbidden = module_cli("prajna_core.discovery", *args, cwd=tmp_path)
    assert forbidden.returncode == 2 and not forbidden.stdout


def test_each_day_has_its_own_checks_and_cutoff_not_the_range_verdict(tmp_path, capsys):
    payload = json.loads((repo_root() / "examples/daily-synthetic.json").read_text())
    payload["daily"][2]["available_at"] = "2026-11-26T15:31:01+08:00"
    payload["securities"]["513300"]["delisting"] = "2026-11-27"
    path = tmp_path / "daily.json"
    path.write_text(json.dumps(payload))
    receipt = data_report(tmp_path, capsys, "import-daily", "--file", path,
                          "--sha256", sha256(path.read_bytes()).hexdigest())
    args = ("diagnose", "--version", receipt["version_id"], "--symbols", "000066", "513300",
            "--fields", "close", "st", "calendar", "security", "free_float_shares")
    report = data_report(tmp_path, capsys, *args)
    assert report["assessed_sessions"]["513300"] == ["2026-11-25", "2026-11-26"]
    stock = report["symbols"]["000066"]
    assert stock["close"]["available_through"] == "2026-11-25"
    days = stock["close"]["by_date"]
    assert days["2026-11-25"]["quality"] == "PASS"
    late = days["2026-11-26"]
    assert late["cutoff"] == "2026-11-26T15:31:00+08:00"
    assert late["availability"] == "READY" and late["quality"] == "BLOCKED"
    assert late["impact"] == "do_not_use" and late["recovery"] == "restore_timely_evidence"
    assert late["checks"] == {
        "structure": "PASS", "market_plausibility": "PASS", "time_leakage": "BLOCKED",
        "history_completeness": "PASS", "cross_source": None,
    }
    assert stock["st"]["by_date"]["2026-11-26"]["quality"] == "PASS"
    assert stock["free_float_shares"]["by_date"]["2026-11-26"]["availability"] == "RESERVED"
    missing = days["2026-11-27"]
    assert missing["availability"] == "UNAVAILABLE" and missing["reason"] == "missing_sessions"
    assert missing["checks"]["history_completeness"] == missing["quality"] == "BLOCKED"
    review = data_report(tmp_path, capsys, *args, "--purpose", "review")["symbols"]["000066"]
    assert review["close"]["by_date"]["2026-11-26"]["quality"] == "PASS"
    for field in ("calendar", "security"):
        assert stock[field]["availability"] == "READY" and stock[field]["quality"] == "BLOCKED"
        assert review[field]["quality"] == "PASS"


def test_reported_versions_do_not_become_reconstructed_or_tradable(tmp_path, capsys):
    catalog = repo_root() / "examples/init-packs/synthetic.json"
    packs = data_report(tmp_path, capsys, "init-packs", "--catalog", catalog, "--profile", "full")["packs"]
    for name, field in (("universe", "total_market_cap"), ("financial", "net_profit"),
                        ("industry", "industry"), ("index", "index_members"),
                        ("actions", "dividend"), ("nav", "etf_nav")):
        version = packs[name][0]["version_id"]
        symbol = "513300" if name == "nav" else "000066"
        args = ("diagnose", "--version", version, "--symbols", symbol, "--fields", field,
                "--start", "2026-11-25", "--end", "2026-11-25")
        report = data_report(tmp_path, capsys, *args, "--purpose", "review")
        assert report["publication"]["schema"] == "cn-fields-v1"
        assert report["publication"]["price_basis"] == "reported_snapshot"
        assert report["publication"]["pack"] == name
        row = report["symbols"][symbol][field]
        assert (row["availability"], row["quality"]) == ("READY", "PASS")
        assert row["checks"]["cross_source"] is None
        denied = data_report(tmp_path, capsys, *args)["symbols"][symbol][field]
        assert denied["reason"] == "reported_snapshot_only"
        assert denied["quality"] == "BLOCKED" and denied["available_through"] is None


def test_diagnostic_rejects_ambiguous_unpinned_or_damaged_evidence(tmp_path, capsys):
    path = repo_root() / "examples/daily-synthetic.json"
    fingerprint = sha256(path.read_bytes()).hexdigest()
    receipt = data_report(tmp_path, capsys, "import-daily", "--file", path, "--sha256", fingerprint)
    version = receipt["version_id"]
    for options in (("--sample", SAMPLE), ("--version", "0" * 64)):
        run = module_cli("prajna_core.data", "diagnose", "--workspace", tmp_path, "--symbols", "000066",
                         "--version", version, *options, cwd=tmp_path)
        assert run.returncode == 2 and not run.stdout
    for options in ((), ("--symbols", "000066", "600083"), ("--symbols", "000066", "--start", "2026-11-25"),
                    ("--symbols", "000066", "--start", "2026-11-25", "--end", "2026-11-29")):
        error = data_report(tmp_path, capsys, "diagnose", "--version", version, *options, code=2)
        assert error["stage"] == "diagnose" and "symbols" not in error
    args = ("diagnose", "--symbols", "000066", "--fields", "close", "--version")
    assert "symbols" not in data_report(tmp_path, capsys, *args, "0" * 64, code=2)
    archive = next(p for p in tmp_path.rglob("*") if p.is_file() and sha256(p.read_bytes()).hexdigest() == fingerprint)
    archive.write_bytes(b"corrupted")
    error = data_report(tmp_path, capsys, *args, version, code=2)
    assert "Hash mismatch" in error["error"] and "symbols" not in error
