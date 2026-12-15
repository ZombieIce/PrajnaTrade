"""Review selected Standard references without expanding archival or research authority."""

from datetime import date, timedelta

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.acquisition import read_minimal_etf_handoff
from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt
from prajna_core.data.minimal_etf import minimal_etf
from prajna_core.data.standard_history import read_standard_history
from prajna_core.data.standard_references import read_standard_references

SELECTED_STANDARD_SCOPE = "selected_standard_references_v1"


def _stock(roots, version):
    stored = read_pack_receipt(roots.data, sha256_text(version, "Stock reference"))
    scope = stored.get("scope") if isinstance(stored, dict) else None
    if scope == "standard_mainboard_references_v1":
        report = read_standard_references(roots, version, allow_partial=True)
        plan = report["plan"]
        missing = set(report["missing_components"])
        gaps = [{"interval": s["interval"], "gaps": s["gaps"]} for s in plan["shards"] if s["gaps"]]
        uncovered = []
    elif scope == "standard_window_history_v1":
        report = read_standard_history(roots, version, allow_partial=True)
        plan = report["plan"]
        missing = {component for item in plan["windows"] for component in item["missing_components"]}
        gaps = [gap for item in plan["windows"] for gap in item["shard_gaps"]]
        uncovered = plan["uncovered_intervals"]
    else:
        raise ValueError("Expected a Mainboard Standard inventory or approved history reference")
    return {
        "version": version, "scope": scope, "data_kind": report["data_kind"],
        **{k: plan[k] for k in ("interval", "first_observation", "available_through",
                               "source", "license", "missing_sessions")},
        "uncovered_intervals": uncovered, "shard_gaps": gaps,
        "missing_components": sorted(missing - {"etf"}),
    }


def selected_etf_symbols(values):
    if (not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 16
            or any(not isinstance(x, str) or not x.isascii() for x in values)
            or len(set(values)) != len(values)):
        raise ValueError("Select 1–16 distinct ETF symbols")
    for symbol in values:
        legacy_v1.stock_code("SSE" if symbol.startswith("5") else "SZSE", symbol, etf=True)
    return sorted(values)


def _uncovered(outer, inner):
    uncovered = []
    if outer.start < inner.start:
        stop = date.fromisoformat(inner.start) - timedelta(days=1)
        uncovered.append({"start": outer.start, "end": stop.isoformat()})
    if inner.end < outer.end:
        start = date.fromisoformat(inner.end) + timedelta(days=1)
        uncovered.append({"start": start.isoformat(), "end": outer.end})
    return uncovered


def _etf_price(roots, version, residual, stock):
    exact = read_minimal_etf_handoff(roots, version)
    plan = exact["plan"]
    symbols = [code.split(".", 1)[1] for code in plan["codes"]]
    if not set(symbols) <= residual:
        raise ValueError("ETF price contains an unselected or already pinned symbol")
    if exact["data_kind"] != stock["data_kind"]:
        raise ValueError("Stock and ETF evidence kinds must match")
    target = DateRange(**stock["interval"])
    interval = DateRange(**plan["interval"])
    if not target.start <= interval.start <= interval.end <= target.end:
        raise ValueError("Select an ETF price scope within the stock reference span")
    report = minimal_etf(roots.data, symbols, None, None, version)
    residual.difference_update(symbols)
    return {
        **{k: report[k] for k in ("version_id", "data_kind", "source", "license", "source_assurance",
                                  "collected_at", "interval", "securities", "units", "price_basis")},
        "uncovered_intervals": _uncovered(target, interval),
    }


def _compose(roots, stock_version, symbols, versions):
    symbols = selected_etf_symbols(symbols)
    if (not isinstance(versions, (list, tuple)) or len(versions) > 8
            or len({sha256_text(version, "ETF price version") for version in versions}) != len(versions)):
        raise ValueError("Select up to eight distinct published ETF price versions")
    stock = _stock(roots, stock_version)
    residual = set(symbols)
    prices = [_etf_price(roots, version, residual, stock) for version in sorted(versions)]
    missing = set(stock["missing_components"])
    if residual or any(item["uncovered_intervals"] or any(
        s["missing_dates"] or not s["first_settled_quote"] for s in item["securities"].values()
    ) for item in prices):
        missing.add("etf")
    plan = {
        "scope": SELECTED_STANDARD_SCOPE, "approval_scope": "references_only", "stock": stock,
        "etf_symbols": symbols, "etf_prices": prices, "missing_etf_symbols": sorted(residual),
    }
    return {
        "scope": SELECTED_STANDARD_SCOPE, "profile": "standard", "data_kind": stock["data_kind"],
        "status": "partial", "plan": plan, "plan_id": digest(plan), "requests": 0,
        "missing_components": sorted(missing), "profile_complete": False, "reliable_start": None,
        "historical_coverage_verified": False, "cross_asset_calendar_verified": False,
        "decision_ready": False, "formal_validation_eligible": False,
        "recovery": "Check stock gaps and ETF scopes; verify missing inputs independently, then approve a new selection",
    }


def read_selected_standard(roots, version, *, allow_partial=False):
    """Verify one pinned operator inventory; never a Build and no default authority."""
    if allow_partial is not True:
        raise ValueError("Explicit partial inventory review required")
    stored = read_pack_receipt(roots.data, sha256_text(version, "Selected Standard version"))
    try:
        if stored["scope"] != SELECTED_STANDARD_SCOPE:
            raise ValueError("Not a Selected Standard inventory")
        plan = stored["plan"]
        pins = [item["version_id"] for item in plan["etf_prices"]]
        expected = _compose(roots, plan["stock"]["version"], plan["etf_symbols"], pins)
        if digest(expected) != version:
            raise ValueError("Selected Standard does not match its verified dependencies")
        return {**expected, "selected_standard_version": version}
    except (KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError("Invalid Selected Standard inventory") from exc


def initialize_selection(roots, args, emit):
    if args.profile not in (None, "standard") or any(getattr(args, name) is not None for name in (
        "pack", "market", "start", "end", "synthetic_sdk", "synthetic_sha256", "timeout", "collector_port",
        "archive_reference", "directory_version", "reported_version", "sha256", "input_source",
        "expect_data_kind", "share_event_versions", "share_report_versions", "resume_history",
    )):
        raise ValueError("Select only approved stock references and Minimal ETF prices")
    if args.selected_standard_version is not None:
        if not args.offline or any(value is not None for value in (
            args.etf_symbols, args.etf_price_versions, args.confirm_private_archive,
        )):
            raise ValueError("Use only --selected-standard-version and --offline")
        return read_selected_standard(roots, args.selected_standard_version, allow_partial=True)
    if args.stock_reference is None or not (args.preview or args.execute):
        raise ValueError("Preview or approve a --stock-reference and selected ETF symbols")
    result = _compose(roots, args.stock_reference, args.etf_symbols, args.etf_price_versions or [])
    if args.confirm_private_archive != (None if args.preview else result["plan_id"]):
        raise ValueError("Confirm the exact Selected Standard reference plan")
    estimate = {"requests": 0, "stock_references": 1, "etf_prices": len(result["plan"]["etf_prices"]),
                "new_market_versions": 0}
    if args.preview:
        return {**result, "status": "planned", "estimate": estimate}
    context = {"scope": SELECTED_STANDARD_SCOPE, "data_kind": result["data_kind"], "plan_id": result["plan_id"]}
    emit({**context, "event": "estimate", **estimate})
    version = archive_pack_receipt(roots.data, result)
    emit({**context, "event": "pack", "status": "partial", "selected_standard_version": version})
    return {**result, "selected_standard_version": version}
