"""#223: four independent packages through the offline data operator."""
import json

import pytest
from cli_helpers import module_cli, offline_env, repo_root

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
