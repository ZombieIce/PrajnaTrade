"""Acquire sparse mixed-basket bars without treating vendor dates as authority."""

from bisect import bisect_right
from datetime import UTC, datetime
from pathlib import Path

from prajna_core.adapters import a_stock_data, legacy_v1
from prajna_core.contracts.data import CN_MARKETS, DataRequirement, DateRange
from prajna_core.contracts.schema import digest
from prajna_core.data.history_build import publish_history_build
from prajna_core.data.provider_build import provider_build_writer

DATE_AXIS = "observed_union"
# A finite search floor for the supported modern Shanghai/Shenzhen securities,
# not a listing date and not proof of coverage from the vendor.
PROBE_START = "1990-01-01"
_LIMITS = ["all_symbols_missing_same_day_is_undetectable"]


def _security(symbol: str) -> tuple[str, bool]:
    for etf in (True, False):
        for exchange in ("SSE", "SZSE"):
            try:
                legacy_v1.stock_code(exchange, symbol, etf=etf)
            except ValueError:
                continue
            return exchange, etf
    raise ValueError(f"{symbol!r} is outside the supported Shanghai/Shenzhen stocks and ETFs.")


def _span(days: list[str]) -> dict | None:
    return {"start": days[0], "end": days[-1], "sessions": len(days)} if days else None


def _report(requirement: DataRequirement, collected_at: str, data_kind: str) -> dict:
    if (
        requirement.date_axis != DATE_AXIS or requirement.market not in CN_MARKETS
        or requirement.frequency not in ("1d", "daily") or requirement.price_basis != "unadjusted"
        or "bars" not in requirement.data_kinds or "fundamentals" in requirement.data_kinds
    ):
        raise ValueError("Observed history requires daily raw bars for supported Shanghai/Shenzhen securities.")
    settled = legacy_v1.latest_settled_day(
        legacy_v1.evidence_instant(collected_at, "collected_at").astimezone(legacy_v1.CN_TZ),
    )
    auto = requirement.history_range == "auto"
    target = DateRange(PROBE_START, settled) if auto else requirement.history_range
    if target.end > settled:
        raise ValueError("Observed query end exceeds the settled bound.")
    symbols = {}
    for symbol in requirement.universe:
        exchange, etf = _security(symbol)
        symbols[symbol] = {"exchange": exchange, "security_type": "etf" if etf else "stock", "history": None}
    return {
        "scope": "observed", "data_kind": data_kind, "date_axis": DATE_AXIS,
        "query_interval": target.to_json(), "query_basis": "provider_probe" if auto else "explicit",
        "query_is_coverage_evidence": False, "settled_through": settled, "collected_at": collected_at,
        "limits": list(_LIMITS), "symbols": symbols, "common_interval": None, "nav_start": None,
        "formal_validation_eligible": False,
    }


def preview_observed_history(requirement: DataRequirement, *, collected_at: str) -> dict:
    """Preview the query boundaries without a market request or local writes."""
    data_kind = "synthetic" if legacy_v1.provider_test_url() else "real"
    return {"status": "planned", **_report(requirement, collected_at, data_kind)}


def _available_at(day: str, *, etf: bool) -> str:
    # Explicit approximation for the first observation, not an authoritative
    # publication timestamp. Recovered or changed values need later evidence.
    hour = legacy_v1.FINALIZATION.isoformat() if etf else "15:00:00"
    return f"{day}T{hour}+08:00"


def _adjusted(rows: list[dict], factors: list[dict], factor_receipt: dict, *, etf: bool) -> list[dict]:
    effective = [row["date"] for row in factors]
    adjusted = []
    for row in rows:
        choice = bisect_right(effective, row["date"]) - 1
        if choice < 0:
            continue
        terms = factors[choice]
        close = (row["close"] + terms["dividend"]) * terms["split"] if etf else row["close"] * terms["factor"]
        if 0 < close < float("inf"):
            adjusted.append({
                "symbol": row["symbol"], "date": row["date"], "adjusted_close": close,
                "price_basis": "backward_adjusted", "role": "retrospective_valuation_only",
                "factor_effective_date": terms["date"], "factor_sha256": factor_receipt["sha256"],
                "available_at": factor_receipt["collected_at"],
            })
    return adjusted


def sync_observed_history(
    data_root: Path, requirement: DataRequirement, *, collected_at: str | None = None,
    coverage_only: bool = False, transport: a_stock_data.Transport = legacy_v1.fetch_provider_response,
) -> dict:
    """Archive each response as captured, publishing only a complete observed request."""
    collected_at = collected_at or datetime.now(UTC).isoformat()
    fixture = legacy_v1.provider_test_url()
    data_kind = "synthetic" if fixture or transport is not legacy_v1.fetch_provider_response else "real"
    report = _report(requirement, collected_at, data_kind)
    start, end = (report["query_interval"][key] for key in ("start", "end"))
    bars, derived, failures = [], [], []
    factor_archive, archives = {}, []
    with provider_build_writer(data_root / "market_data") as writer:
        for symbol, summary in report["symbols"].items():
            exchange, etf = summary["exchange"], summary["security_type"] == "etf"
            visits, symbol_bars = [], []

            def archive(descriptor, raw, stamp):
                ref = {**descriptor, **writer.archive(descriptor, raw, stamp), "collected_at": stamp}
                archives.append(ref)
                return ref

            try:
                for descriptor, raw, prices in a_stock_data.acquire_tencent_daily(
                    exchange, symbol, start, end, collected_at, etf=etf, transport=transport, archive=archive,
                ):
                    ref = archive({**descriptor, "kind": "observed_prices"}, raw, collected_at)
                    window = {field: descriptor["request"][field] for field in ("start", "end")}
                    visits.append({**window, "outcome": "success" if prices else "empty", "rows": len(prices)})
                    symbol_bars.extend({
                        **row, "symbol": symbol, "trading_status": "unknown",
                        "available_at": _available_at(row["date"], etf=etf),
                        "availability_basis": "assumed_initial_settlement", "price_sha256": ref["sha256"],
                    } for row in prices)
            except (ValueError, OSError) as error:
                failures.append({"symbol": symbol, "kind": "prices", "reason": str(error)})
            bars.extend(symbol_bars)
            summary.update(history=_span([row["date"] for row in symbol_bars]), windows=visits)
            summary["adjustment"] = "not_observed"
            if not symbol_bars:
                continue
            prefix = legacy_v1.stock_code(exchange, symbol, etf=etf)
            url = f"https://finance.sina.com.cn/realstock/company/{prefix}/hfq.js"
            try:
                raw = transport(url, {}, "https://finance.sina.com.cn/")
                ref = archive({"kind": "adjustment_factors", "provider": "sina", "source": url,
                               "request": {"exchange": exchange, "symbol": symbol, "kind": "hfq"}}, raw, collected_at)
                factors = a_stock_data.parse_sina_factors(raw, exchange, symbol, "hfq", etf=etf)
                adjusted = _adjusted(symbol_bars, factors, ref, etf=etf)
                derived.extend(adjusted)
                factor_archive[symbol] = {"receipts": [ref]}
                summary.update(adjustment="backward_adjusted", adjusted_rows=len(adjusted),
                               unadjusted_only_rows=len(symbol_bars) - len(adjusted))
            except (ValueError, OSError) as error:
                failures.append({"symbol": symbol, "kind": "adjustment_factors", "reason": str(error)})
                summary["adjustment"] = "missing"

        histories = [row["history"] for row in report["symbols"].values()]
        common = []
        if all(histories):
            lo = max(item["start"] for item in histories)
            hi = min(item["end"] for item in histories)
            common = sorted({row["date"] for row in bars if lo <= row["date"] <= hi})
        adjusted_on = {(row["symbol"], row["date"]) for row in derived}
        nav_start = next((day for day in common if all((s, day) in adjusted_on for s in requirement.universe)), None)
        report.update(common_interval=_span(common), nav_start=nav_start, failures=failures)
        if failures:
            return {"status": "retryable_failure", **report}
        if not common or nav_start is None:
            return {"status": "blocked", "reason": "no_common_interval" if not common else "no_nav_anchor", **report}
        if coverage_only:
            return {"status": "coverage_updated", **report}
        rows = {
            "calendar": [{"date": day, "basis": "observed"} for day in common],
            "raw_bars": sorted(bars, key=lambda row: (row["date"], row["symbol"])),
            "corporate_actions": [], "dividend_facts": [],
            "derived": sorted(derived, key=lambda row: (row["date"], row["symbol"])),
        }
        snapshot = {
            "scope": "observed", "data_kind": data_kind, "date_axis": DATE_AXIS,
            "universe": list(requirement.universe), "calendar": common, "nav_start": nav_start,
            "formal_validation_eligible": False,
        }
        build = {
            "schema_version": 1, "scope": "observed", "data_kind": data_kind,
            "requirement": requirement.to_json(), "query_interval": report["query_interval"],
            "coverage": report["symbols"], "limits": report["limits"], "snapshot_id": digest(snapshot),
            "evidence": [], "authority_raw": [], "observed_raw": archives,
            "factors": factor_archive, "rows": rows,
        }
        build_id = publish_history_build(writer.root, build, snapshot, observed=True)
        return {"status": "observed_ready", "build_id": build_id, **report}
