"""Safety and accounting at the installed Standard entry, without real source execution."""

from types import SimpleNamespace

import pytest
from cli_helpers import data_report
from test_v2_shared_source_budget import FixtureLoopback, fixture_source, lake_files
from test_v2_standard_plan import FIXTURE_GRANTS, RANGE
from test_v2_standard_plan import captures as captures

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def _deny(*_args, **_kwargs):
    raise AssertionError("Unexpected provider, worker, or transport authorization")


def _bounds(requests=22, seconds=12):
    return "--query-budget", str(requests), "--source-time-budget", str(seconds)


_TRANSPORT = ("--standard-transport", "isolated-baostock")


def _real_args(*grants):
    return (
        "init-packs", "--standard-source", "baostock-public-daily", *RANGE,
        "--etf-symbols", "511260", *grants, *_bounds(requests=26),
    )


def test_opted_in_transport_has_its_own_plan_and_preview_never_allocates_budget(tmp_path, capsys, monkeypatch):
    from prajna_core.data import acquisition, standard_plan

    monkeypatch.setattr(acquisition, "collect_sdk", _deny)
    monkeypatch.setattr(standard_plan, "SharedAcquisitionBudget", _deny)
    args = _real_args("--stock-archive-reference", "declared-stock-test")
    historical = data_report(tmp_path, capsys, *args, "--preview")
    preview = data_report(tmp_path, capsys, *args, *_TRANSPORT, "--preview")
    assert preview["real_coordinated_execution_supported"]
    assert preview["plan"]["transport"] == "isolated-baostock"
    assert preview["plan_id"] != historical["plan_id"]
    assert preview["execution"] == historical["execution"]
    for flags in ((*args, *_TRANSPORT, "--confirm-private-archive", historical["plan_id"]),
                  (*args, "--confirm-private-archive", preview["plan_id"])):
        assert data_report(tmp_path, capsys, *flags, "--execute", code=2)["status"] == "error"
    assert not (tmp_path / "PrajnaData").exists()


def test_opted_in_exact_offline_never_starts_the_transport(tmp_path, capsys, monkeypatch):
    from prajna_core.data import acquisition, standard_plan

    monkeypatch.setattr(acquisition, "collect_sdk", _deny)
    monkeypatch.setattr(standard_plan, "SharedAcquisitionBudget", _deny)
    args = (*_real_args("--stock-archive-reference", "declared-stock-test"), *_TRANSPORT)
    plan = data_report(tmp_path, capsys, *args, "--preview")
    result = data_report(tmp_path, capsys, *args, "--offline", "--confirm-private-archive", plan["plan_id"], code=3)
    assert result["execution"]["mode"] == "offline_exact"
    assert result["requests"] == result["execution"]["data_queries_reserved"] == 0
    assert result["packages"]["daily"]["reason"] == "exact_reference_required"
    assert result["packages"]["etf"]["reason"] == "archive_permission_required"
    assert not (tmp_path / "PrajnaData").exists()


def test_opted_in_network_plan_does_not_accept_synthetic_inputs(tmp_path, capsys, captures, monkeypatch):
    from prajna_core.data import acquisition

    monkeypatch.setattr(acquisition, "collect_sdk", _deny)
    args, _ = captures
    assert data_report(tmp_path, capsys, *args, *_TRANSPORT, "--preview", code=2)["status"] == "error"
    assert not (tmp_path / "PrajnaData").exists()


def test_opted_in_does_not_run_an_unlicensed_stock_sibling(tmp_path, capsys, monkeypatch):
    from prajna_core.data import acquisition

    monkeypatch.setattr(acquisition, "import_pack", _deny)
    wire = FixtureLoopback(monkeypatch, ["logout_stop"])
    args = (*_real_args("--etf-archive-reference", "declared-etf-test"), *_TRANSPORT)
    plan = data_report(tmp_path, capsys, *args, "--preview")
    result = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"], code=3)
    (roles,) = wire.finish()
    assert "query_daily_history_k_AStock" not in roles
    assert roles == ["clock", "login", "query_trade_dates", "query_stock_basic", "query_history_k_data_plus", "logout"]
    assert result["packages"]["daily"]["reason"] == "archive_permission_required"
    assert result["packages"]["etf"]["reason"] == "source_policy_stop"
    assert result["requests"] == 3 and not lake_files(tmp_path / "PrajnaData")


@pytest.mark.parametrize("phase", ["preview", "execute"])
def test_opted_in_quarantine_is_refused_before_the_other_leg_can_run(tmp_path, capsys, monkeypatch, phase):
    from prajna_core.data import acquisition, standard_plan

    monkeypatch.setattr(acquisition, "collect_sdk", _deny)
    monkeypatch.setattr(standard_plan, "SharedAcquisitionBudget", _deny)
    args = (*_real_args("--stock-archive-reference", "declared-stock-test",
                        "--etf-archive-reference", "QuArAnTiNeD"), *_TRANSPORT)
    flags = ("--preview",) if phase == "preview" else ("--execute", "--confirm-private-archive", "1" * 64)
    assert data_report(tmp_path, capsys, *args, *flags, code=2)["status"] == "error"
    assert not (tmp_path / "PrajnaData").exists()


def test_opted_in_unexpected_worker_error_does_not_emit_private_path(tmp_path, capsys, monkeypatch):
    from prajna_core.data import acquisition

    canary = "/private/synthetic-canary/never-include"

    def denied(*_args, **_kwargs):
        raise PermissionError(canary)

    monkeypatch.setattr(acquisition, "collect_sdk", denied)
    args = (*_real_args("--stock-archive-reference", "declared-stock-test"), *_TRANSPORT)
    plan = data_report(tmp_path, capsys, *args, "--preview")
    result = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"], code=2)
    assert result["status"] == "error" and result["error"] == "unknown"
    assert canary not in str(result)


@pytest.mark.parametrize("scenario", ["logout_stop", "wire_overrun"])
def test_opted_in_actual_dispatch_stops_both_native_producers_on_inherited_test_wire(
        tmp_path, capsys, monkeypatch, scenario):
    from prajna_core.data import acquisition

    # No synthetic response in this test may publish as real. The test child
    # uses only an inherited socketpair and always fails before publication.
    monkeypatch.setattr(acquisition, "import_pack", _deny)
    wire = FixtureLoopback(monkeypatch, [scenario])
    args = (*_real_args("--stock-archive-reference", "declared-stock-test",
                        "--etf-archive-reference", "declared-etf-test"), *_TRANSPORT)
    plan = data_report(tmp_path, capsys, *args, "--preview")
    result = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"], code=3)
    assert len(wire.finish()) == 1
    reason = "source_policy_stop" if scenario == "logout_stop" else "source_query_bound"
    assert result["execution"] == {
        "mode": "governed_transport", "data_queries_reserved": 19, "shared_stop": reason,
    }
    assert all(result["packages"][pack]["reason"] == reason for pack in ("daily", "etf"))
    assert result["packages"]["etf"]["requests"] == result["packages"]["etf"]["attempts"] == 0
    assert result["requests"] == (4 if scenario == "logout_stop" else 1)
    assert not result["standard_handoff_issued"]
    assert not lake_files(tmp_path / "PrajnaData")


def _start(root, capsys, captures, *grants, bounds=()):
    args, paths = captures
    preview = data_report(root, capsys, *args, *grants, *bounds, "--preview")
    exact = (*args, *grants, *bounds, "--confirm-private-archive", preview["plan_id"])
    execute = (*exact, "--execute", "--synthetic-sdk", *paths)
    return preview, exact, execute


def test_standard_file_fixture_producers_share_one_budget_and_cache_stays_offline(
        tmp_path, capsys, captures, monkeypatch):
    from prajna_core.data import acquisition, sourced_packs, standard_plan

    native_stock = sourced_packs.initialize_sourced_daily
    native_etf = acquisition.acquire_selected_etfs
    received = []
    monkeypatch.setattr(acquisition, "collect_sdk", _deny)

    def stock(roots, args, emit, *, shared_budget=None):
        received.append(("daily", shared_budget))
        return native_stock(roots, args, emit, shared_budget=shared_budget)

    def etf(roots, args, *, shared_budget=None):
        received.append(("etf", shared_budget))
        return native_etf(roots, args, shared_budget=shared_budget)

    monkeypatch.setattr(standard_plan, "initialize_sourced_daily", stock, raising=False)
    monkeypatch.setattr(standard_plan, "acquire_selected_etfs", etf)
    # File import is not an SDK call, even with less than one SDK attempt's cap.
    preview, exact, execute = _start(tmp_path, capsys, captures, *FIXTURE_GRANTS, bounds=_bounds(1))
    assert preview["execution"] == {
        "mode": "preview", "data_queries_reserved": 0, "shared_stop": None,
    }
    assert not received and not (tmp_path / "PrajnaData").exists()
    result = data_report(tmp_path, capsys, *execute, code=3)
    assert result["requests"] == 0 and result["execution"] == {
        "mode": "fixture_only", "data_queries_reserved": 0, "shared_stop": None,
    }
    assert preview["plan_id"] == result["plan_id"]
    assert [asset for asset, _ in received] == ["daily", "etf"]
    assert received[0][1] is received[1][1] is not None
    budget = received[0][1]
    assert budget.remaining_queries == 1 and budget.reserved_queries == 0
    assert result["packages"]["daily"]["status"] == "completed"
    assert result["packages"]["etf"]["status"] == "recorded"
    assert result["packages"]["daily"]["requests"] == result["packages"]["etf"]["requests"] == 0
    assert result["packages"]["daily"]["shards"][0]["requests"] == 0
    assert not any(result[key] for key in ("standard_handoff_issued", "profile_complete",
                                           "decision_ready", "formal_validation_eligible"))
    assert result["packages"]["share_events"]["status"] == result["packages"]["share_report"]["status"] == "partial"
    kept = lake_files(tmp_path / "PrajnaData")
    for path in captures[1]:
        path.unlink()
    replay = data_report(
        tmp_path, capsys, *exact, "--offline", "--stock-collection", result["packages"]["daily"]["collection_id"],
        "--etf-price-version", result["packages"]["etf"]["version_id"], code=3,
    )
    assert replay["execution"] == {"mode": "offline_exact", "data_queries_reserved": 0, "shared_stop": None}
    assert replay["plan_id"] == result["plan_id"] and replay["requests"] == 0
    assert len(received) == 2 and lake_files(tmp_path / "PrajnaData") == kept
    repeated = data_report(tmp_path, capsys, *execute, code=3)
    assert repeated["requests"] == 0 and repeated["execution"]["data_queries_reserved"] == 0
    assert repeated["packages"]["daily"]["collection_id"] == result["packages"]["daily"]["collection_id"]
    assert repeated["packages"]["etf"]["version_id"] == result["packages"]["etf"]["version_id"]
    assert lake_files(tmp_path / "PrajnaData") == kept


@pytest.mark.parametrize("grant", ["declared-real-test", "expired-2020-test", "fixture-v0"])
def test_real_standard_without_opt_in_never_starts_for_any_real_reference(tmp_path, capsys, monkeypatch, grant):
    from prajna_core.data import acquisition, standard_plan

    monkeypatch.setattr(acquisition, "collect_sdk", _deny)
    monkeypatch.setattr(standard_plan, "SharedAcquisitionBudget", _deny, raising=False)
    monkeypatch.setattr(standard_plan, "initialize_sourced_daily", _deny, raising=False)
    monkeypatch.setattr(standard_plan, "acquire_selected_etfs", _deny)
    args = ("init-packs", "--standard-source", "baostock-public-daily", *RANGE,
            "--etf-symbols", "511260", "--stock-archive-reference", grant, "--etf-archive-reference", grant)
    preview = data_report(tmp_path, capsys, *args, "--preview")
    result = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", preview["plan_id"], code=3)
    assert result["execution"] == {"mode": "external_disabled", "data_queries_reserved": 0, "shared_stop": None}
    assert result["requests"] == 0 and result["plan_id"] == preview["plan_id"]
    assert all(result["packages"][key]["reason"] == "real_shared_budget_execution_unavailable"
               for key in ("daily", "etf"))
    assert not result["real_coordinated_execution_supported"] and not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("case", ["unknown_fixture_version", "stale_budget", "stale_pack_grant", "stale_cutoff",
                                  "stale_asset", "stale_source"])
def test_standard_mismatched_confirmation_never_allocates_budget_or_reads_fixture(
        tmp_path, capsys, captures, monkeypatch, case):
    from prajna_core.data import acquisition, standard_plan

    preview, _, _ = _start(tmp_path, capsys, captures, *FIXTURE_GRANTS, bounds=_bounds())
    monkeypatch.setattr(standard_plan, "SharedAcquisitionBudget", _deny, raising=False)
    monkeypatch.setattr(acquisition, "collect_sdk", _deny)
    monkeypatch.setattr(standard_plan, "initialize_sourced_daily", _deny, raising=False)
    monkeypatch.setattr(standard_plan, "acquire_selected_etfs", _deny)
    args, paths = captures
    flags = list((*args, *FIXTURE_GRANTS, *_bounds()))
    if case == "unknown_fixture_version":
        flags[flags.index("--stock-archive-reference") + 1] = "fixture-v0"
    elif case == "stale_budget":
        flags[flags.index("--query-budget") + 1] = "23"
    elif case == "stale_pack_grant":
        i = flags.index("--stock-archive-reference")
        del flags[i:i + 2]
    elif case == "stale_cutoff":
        flags[flags.index("--end") + 1] = "2024-04-29"
    elif case == "stale_asset":
        flags.remove("513300")
    else:
        flags[flags.index("--standard-source") + 1] = "baostock-public-daily"
        start, end = flags.index("--synthetic-sha256"), flags.index("--stock-archive-reference")
        del flags[start:end]
        for name in ("--stock-archive-reference", "--etf-archive-reference"):
            flags[flags.index(name) + 1] = "declared-real-test"
        paths = ()
    result = data_report(tmp_path, capsys, *flags, "--execute", "--confirm-private-archive", preview["plan_id"],
                         *(("--synthetic-sdk", *paths) if paths else ()), code=2)
    assert result["status"] == "error" and not (tmp_path / "PrajnaData").exists()


def _wire_adapters(monkeypatch):
    """Test injection only: preserve the public grant check, substitute invented wire input in each native seam."""
    from prajna_core.data import acquisition, sourced_packs, standard_plan

    fixture_source(monkeypatch)
    native_stock = sourced_packs.initialize_sourced_daily
    native_etf = acquisition.acquire_selected_etfs
    inventory = []

    def stock(roots, args, emit, *, shared_budget=None):
        assert args.source == "synthetic-baostock-sdk" and args.archive_reference == "fixture-v1"
        assert args.synthetic_sha256 and args.synthetic_sdk and args.confirm_private_archive
        inventory.append(("stock", shared_budget))
        # Deliberately keep a distinct exact test-only pin for the invented
        # wire path; it does not stand in for the actual file fixture's replay.
        preview = SimpleNamespace(**{
            **vars(args), "source": "baostock-public-daily", "synthetic_sha256": None, "synthetic_sdk": None,
            "archive_reference": None, "confirm_private_archive": None, "execute": False, "preview": True,
        })
        declared = native_stock(roots, preview, lambda _: None)
        options = SimpleNamespace(**{
            **vars(preview), "execute": True, "preview": False, "archive_reference": args.archive_reference,
            "confirm_private_archive": declared["plan_id"],
        })
        return native_stock(roots, options, emit, shared_budget=shared_budget)

    def etf(roots, args, *, shared_budget=None):
        assert args.archive_reference == "fixture-v1"
        assert args.synthetic_sha256 and args.synthetic_sdk and args.confirm_private_archive
        inventory.append(("etf", shared_budget))
        preview = SimpleNamespace(**{
            **vars(args), "synthetic_sha256": None, "synthetic_sdk": None, "archive_reference": None,
            "confirm_private_archive": None, "mode": "preview",
        })
        bound = acquisition.acquire_daily(roots, preview)
        options = SimpleNamespace(**{
            **vars(preview), "mode": "execute", "archive_reference": args.archive_reference,
            "confirm_private_archive": bound["plan_id"],
        })
        return native_etf(roots, options, shared_budget=shared_budget)

    monkeypatch.setattr(standard_plan, "initialize_sourced_daily", stock, raising=False)
    monkeypatch.setattr(standard_plan, "acquire_selected_etfs", etf)
    return inventory


@pytest.mark.parametrize("case,limit,scenarios", [
    ("fit", 26, ["success", "success"]),
    ("etf_too_large", 25, ["success"]),
    ("stock_archive_unavailable", 26, ["success", "success"]),
    ("provider_stop", 26, ["logout_stop"]),
    ("deadline_unknown_count", 26, ["timeout"]),
])
def test_product_standard_with_test_only_loopback_applies_one_transport_budget(
        tmp_path, capsys, captures, monkeypatch, case, limit, scenarios):
    from prajna_core.data import acquisition, market_versions

    inventory = _wire_adapters(monkeypatch)
    wire = FixtureLoopback(monkeypatch, scenarios)
    if case == "stock_archive_unavailable":
        importer = acquisition.import_pack

        def fail_one(*args, **kwargs):
            if kwargs["name"] == "daily":
                raise market_versions.MarketObjectIOError(OSError("test archive unavailable"))
            return importer(*args, **kwargs)

        monkeypatch.setattr(acquisition, "import_pack", fail_one)
    _preview, _, execute = _start(tmp_path, capsys, captures, *FIXTURE_GRANTS,
                                  bounds=_bounds(limit, 3 if case == "deadline_unknown_count" else 12))
    result = data_report(tmp_path, capsys, *execute, code=3)
    roles = wire.finish()
    assert len(roles) == len(scenarios)
    assert [asset for asset, _ in inventory] == ["stock", "etf"]
    budget = inventory[0][1]
    assert budget is inventory[1][1] is not None
    assert all(frame[0]["deadline"] == budget.deadline for frame in wire.transcripts)
    stock, etf = result["packages"]["daily"], result["packages"]["etf"]
    assert result["status"] == "partial" and not result["profile_complete"]
    assert result["execution"]["mode"] == "fixture_only"
    assert result["execution"]["data_queries_reserved"] == (26 if len(scenarios) == 2 else 19)
    if case == "fit":
        # 4 stock data queries and 1 calendar + 2 per each of 3 ETFs.
        assert stock["requests"] == 4 and etf["requests"] == 7 and result["requests"] == 11
        assert result["execution"]["shared_stop"] is None
        assert stock["status"] == "completed" and etf["status"] == "recorded"
    elif case == "etf_too_large":
        assert stock["status"] == "completed" and etf["reason"] == "shared_query_budget_exhausted"
        assert etf["requests"] == etf["attempts"] == 0 and result["requests"] == 4
        assert result["execution"]["shared_stop"] is None
    elif case == "stock_archive_unavailable":
        assert stock["reason"] == "package_archive_unavailable" and "collection_id" not in stock
        assert stock["requests"] is result["requests"] is None
        assert etf["status"] == "recorded" and etf["requests"] == 7
        assert result["execution"]["shared_stop"] is None
    else:
        reason = "source_policy_stop" if case == "provider_stop" else "timeout"
        assert result["execution"]["shared_stop"] == stock["reason"] == etf["reason"] == reason
        assert result["requests"] == (None if case == "deadline_unknown_count" else 4)
        assert etf["requests"] == etf["attempts"] == 0
        assert "collection_id" not in stock and "version_id" not in etf
        assert not lake_files(tmp_path / "PrajnaData")
