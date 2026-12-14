"""No-catalog Standard planning, governed acquisition and exact offline replay."""

from argparse import Namespace
from datetime import UTC, datetime

from prajna_core.contracts.acquisition import AcquisitionRejected
from prajna_core.contracts.acquisition_budget import SharedAcquisitionBudget
from prajna_core.contracts.schema import digest
from prajna_core.data.acquisition import (
    acquire_daily,
    acquire_selected_etfs,
    plan_archive_permission,
    read_minimal_etf_handoff,
)
from prajna_core.data.daily_package import check_publication_origin
from prajna_core.data.market_versions import (
    ConcurrentMarketAcquisition,
    MarketObjectIntegrityError,
    MarketObjectIOError,
    MarketObjectPathError,
)
from prajna_core.data.minimal_etf import minimal_etf
from prajna_core.data.sourced_packs import (
    initialize_packs,
    initialize_sourced_daily,
    read_daily_range,
)

_SCOPE = "standard_acquisition_plan_v1"
_FIXTURE = "synthetic-baostock-sdk"
_REAL_SOURCE = "baostock-public-daily"
_TRANSPORT = "isolated-baostock"
_REAL_UNAVAILABLE = "real_shared_budget_execution_unavailable"


def _limits(args):
    queries = 64 if args.query_budget is None else args.query_budget
    seconds = 180 if args.source_time_budget is None else args.source_time_budget
    if not 1 <= queries <= 256 or not 1 <= seconds <= 180:
        raise ValueError("Select a source budget of 1–256 data queries and 1–180 seconds")
    return {"max_seconds": seconds, "max_data_queries": queries, "concurrency": 1}


def _native_args(args):
    hashes = list(args.synthetic_sha256 or ())
    fixtures = list(args.synthetic_sdk or ())
    invented = args.standard_source == _FIXTURE
    if invented:
        if len(hashes) < 2 or len(fixtures) != (len(hashes) if args.execute else 0):
            raise ValueError("Pin ordered stock fixture hashes, then the ETF hash; execute needs corresponding files")
    elif hashes or fixtures:
        raise ValueError("Do not pass synthetic inputs with a real Standard source")
    stocks = Namespace(
        **{**vars(args), "source": args.standard_source, "market": "cn_main_board", "pack": ["daily"],
           "synthetic_sha256": hashes[:-1] or None, "synthetic_sdk": None, "preview": True, "execute": False,
           "offline": False, "archive_reference": None, "confirm_private_archive": None}
    )
    etfs = Namespace(
        start=args.start, end=args.end, asset="etf", profile="minimal", market=None,
        mode="preview", symbols=args.etf_symbols, synthetic_sha256=hashes[-1] if invented else None,
        synthetic_sdk=None, archive_reference=None, confirm_private_archive=None,
        source=None, license_reference=None, expect_data_kind=None, sha256=None, include_etf_gaps=True,
    )
    return stocks, etfs, fixtures


def _permission(report, grant):
    if grant is None:
        return None
    permission = plan_archive_permission(
        report, Namespace(archive_reference=grant, confirm_private_archive=report["plan_id"], mode="execute")
    )
    check_publication_origin({
        "source": report["plan"]["source"], "license": permission, "data_kind": report["data_kind"],
        "collected_at": datetime.now(UTC).isoformat(),
    }, report["data_kind"])
    return permission


def _plan(roots, args):
    if args.standard_transport is not None and (
        args.standard_source != _REAL_SOURCE or args.standard_transport != _TRANSPORT
    ):
        raise ValueError("The isolated Standard transport requires the real BaoStock daily source")
    stocks, etfs, fixtures = _native_args(args)
    # Both previews and both permission checks precede any execution or archive readback.
    stock = initialize_packs(roots, stocks, lambda _event: None)
    etf = acquire_daily(roots, etfs)
    grants = (_permission(stock, args.stock_archive_reference), _permission(etf, args.etf_archive_reference))
    estimates = stock["estimate"], etf["estimate"]
    components = {}
    for key, result, grant in zip(("daily", "etf"), (stock, etf), grants, strict=True):
        components[key] = {"plan_id": result["plan_id"], "archive": grant, **{
            name: result["plan"][name] for name in ("source", "interval", "upstream", "clock", "units")
        }}
    plan = {
        "scope": _SCOPE, "source": args.standard_source, "interval": stock["plan"]["interval"],
        "etf_symbols": sorted(args.etf_symbols), "limits": _limits(args), "components": components,
    }
    if args.standard_transport is not None:
        if any(result["data_kind"] != "real" or result["plan"]["source"] != _REAL_SOURCE for result in (stock, etf)):
            raise ValueError("Unexpected native source or evidence kind for the isolated Standard transport")
        # Old previews have no transport authority. This key binds the new
        # scope to the exact plan confirmation without rewriting old IDs.
        plan["transport"] = args.standard_transport
    report = {
        "scope": _SCOPE, "status": "planned", "data_kind": stock["data_kind"], "plan": plan, "plan_id": digest(plan),
        "requests": 0, "real_coordinated_execution_supported": "transport" in plan, "standard_handoff_issued": False,
        "history_targets": {"mainboard": "2010-01-01", "etf": "listing", "shares": "listing_where_verified"},
        "profile_complete": False, "decision_ready": False, "formal_validation_eligible": False,
        "estimate": {
            "native_max_data_queries": estimates[0]["max_pages"]
            + estimates[1]["attempt_limit"] * estimates[1]["max_pages_per_attempt"],
            "stock": estimates[0], "etf": estimates[1],
            "estimate_basis": "native_upper_bounds_not_a_live_execution_budget",
        },
    }
    if args.execute:
        stocks.preview, stocks.execute = False, True
        stocks.synthetic_sdk = fixtures[:-1] or None
        etfs.mode = "execute"
        etfs.synthetic_sdk = fixtures[-1] if fixtures else None
    for source_args, plan_steps, reference in zip((stocks, etfs), (stock, etf), grants, strict=True):
        if reference is not None:
            source_args.archive_reference = reference["reference"]
            source_args.confirm_private_archive = plan_steps["plan_id"]
    return report, stocks, etfs


def _blocked(reason, *, requests=0):
    return {"status": "partial", "reason": reason, "first_observation": None, "available_through": None,
            "requests": requests}


def _stock_report(result, identity=None):
    info = {k: result[k] for k in (
        "status", "reason", "first_observation", "available_through", "missing_sessions", "observation_coverage"
    ) if k in result}
    info["requests"] = result.get("requests", 0)
    # A stop after an earlier valid shard does not erase that immutable evidence.
    info["shards"] = [
        {**{k: item[k] for k in ("status", "reason", "plan_id", "request_id", "version_id",
                                "requests", "attempts", "reused") if k in item},
         **{k: item["coverage"][k] for k in ("first_observation", "available_through")
            if k in item.get("coverage", {})}}
        for item in result.get("packs", {}).get("daily", [])
    ]
    if exact := identity or result.get("collection_id"):
        info["collection_id"] = exact
    return info


def _etf_report(result):
    info = {k: result[k] for k in ("status", "reason", "plan_id", "request_id", "version_id",
                                  "securities", "attempts", "reused") if k in result}
    info["requests"] = result.get("requests", 0)
    fields = ("first_observation", "available_through", "missing_sessions", "field_cutoffs")
    return {**info, **{k: result["coverage"][k] for k in fields if k in result.get("coverage", {})}}


def _offline(roots, key, identity, component, symbols):
    if identity is None:
        return _blocked("exact_reference_required")
    expected = {"expected_plan_id": component["plan_id"], "expected_retention": component["archive"]}
    try:
        if key == "daily":
            result = read_daily_range(roots, identity, allow_partial=True, **expected)
        else:
            result = read_minimal_etf_handoff(roots, identity, **expected)
        if result["plan_id"] != component["plan_id"] or result["retention"] != component["archive"]:
            raise ValueError("Wrong source plan or grant")
        if key == "daily":
            return _stock_report(result, identity)
        return _etf_report({**result, **minimal_etf(roots.data, symbols, None, None, identity)})
    except (ValueError, OSError):
        return _blocked("exact_reference_not_verified")


def _execute_package(roots, key, native, emit, budget):
    before = budget.reserved_queries

    def rejected(reason):
        # A failure at the local boundary cannot turn a started transport's
        # undisclosed observation count into zero.
        return _blocked(reason, requests=0 if budget.reserved_queries == before else None)

    try:
        if key == "daily":
            return _stock_report(initialize_sourced_daily(roots, native, emit, shared_budget=budget))
        return _etf_report(acquire_selected_etfs(roots, native, shared_budget=budget))
    except AcquisitionRejected as error:
        return rejected(error.issue.value)
    except ConcurrentMarketAcquisition:
        return {**rejected("package_acquisition_conflict"),
                "recovery": "verify_committed_acquisition_with_exact_pins"}
    except (MarketObjectIOError, MarketObjectPathError, MarketObjectIntegrityError) as error:
        # Report only the known object-store boundary; never reveal local paths
        # or treat a prepared candidate as committed. An eligible sibling can continue.
        reason = ("package_archive_integrity_conflict" if isinstance(error, MarketObjectIntegrityError)
                  else "package_archive_unavailable")
        return {**rejected(reason), "recovery": "inspect_or_restore_exact_archive_evidence"}


def _execution_mode(args, report):
    if args.preview:
        return "preview"
    if args.offline:
        return "offline_exact"
    plan = report["plan"]
    if (
        plan["source"] == _FIXTURE and report["data_kind"] == "synthetic"
        and all(item["source"] == _FIXTURE for item in plan["components"].values())
    ):
        return "fixture_only"
    if plan.get("transport") == _TRANSPORT:
        return "governed_transport"
    return "external_disabled"


def _execution_report(mode, budget):
    return {
        "mode": mode,
        "data_queries_reserved": budget.reserved_queries if budget is not None else 0,
        "shared_stop": budget.stop_reason if budget is not None else None,
    }


def initialize_standard_plan(roots, args, emit):
    if args.profile not in (None, "standard") or any(getattr(args, key) is not None for key in (
        "pack", "market", "archive_reference", "timeout", "collector_port", "sha256", "input_source",
        "directory_version", "reported_version", "expect_data_kind", "share_event_versions",
        "share_report_versions", "resume_history", "etf_price_versions",
    )):
        raise ValueError("Use one Standard source plan and explicit package grants")
    if not (args.preview or args.execute or args.offline):
        raise ValueError("Select Standard preview, execution or offline verification")
    if not args.offline and any(v is not None for v in (args.stock_collection, args.etf_price_version)):
        raise ValueError("Pinned package references are only for offline verification")
    report, stocks, etfs = _plan(roots, args)
    if args.confirm_private_archive != (None if args.preview else report["plan_id"]):
        raise ValueError("Confirm the exact Standard source plan and each declared grant")
    mode = _execution_mode(args, report)
    if args.preview:
        return {**report, "execution": _execution_report(mode, None)}
    components = report["plan"]["components"]
    if not any(component["archive"] is not None for component in components.values()):
        raise ValueError("Supply at least one independently checked package grant")
    context = {key: report[key] for key in ("scope", "data_kind", "plan_id")}
    emit({**context, "event": "estimate", **report["estimate"]})
    budget = None
    if mode in ("fixture_only", "governed_transport"):
        limits = report["plan"]["limits"]
        budget = SharedAcquisitionBudget(limits["max_data_queries"], limits["max_seconds"])
    packages = {}
    inputs = ((args.stock_collection, stocks), (args.etf_price_version, etfs))
    for key, (identity, native) in zip(("daily", "etf"), inputs, strict=True):
        component = components[key]
        if component["archive"] is None:
            result = _blocked("archive_permission_required")
        elif mode == "offline_exact":
            result = _offline(roots, key, identity, component, args.etf_symbols)
        elif budget is not None:
            result = _execute_package(roots, key, native, emit, budget)
        else:
            result = _blocked(_REAL_UNAVAILABLE)
        packages[key] = result
        emit({**context, "event": "pack", "pack": key, "status": result["status"],
              "available_through": result.get("available_through")})
    packages.update(
        share_events=_blocked("independent_share_event_evidence_required"),
        share_report=_blocked("separate_reported_share_reference_required"),
    )
    counts = [item["requests"] for item in packages.values()]
    return {**report, "status": "partial", "packages": packages, "requests": None if None in counts else sum(counts),
            "execution": _execution_report(mode, budget),
            "recovery": "Verify exact available packages or restore original evidence; no automatic source change"}
