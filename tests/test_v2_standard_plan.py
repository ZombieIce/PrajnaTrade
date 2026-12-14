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
