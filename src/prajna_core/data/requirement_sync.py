"""Sync a shared, complete execution Build for compatible daily data requirements."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from prajna_core.adapters import a_stock_data, legacy_v1
from prajna_core.contracts.data import CN_MARKETS, DataRequirement, DateRange
from prajna_core.contracts.schema import canonical_json
from prajna_core.data import provider_build


def merge_requirements(requirements: Sequence[DataRequirement]) -> DataRequirement:
    """Use the union of symbols and kinds over one common enclosing history range."""
    if not requirements:
        raise ValueError("Provider sync requires at least one DataRequirement.")
    explicit_ranges = []
    for item in requirements:
        if item.date_axis != "authority":
            raise ValueError("Observed history cannot use the authority provider sync.")
        if not isinstance(item.history_range, DateRange):
            raise ValueError("Automatic history must be resolved from evidence before provider sync.")
        explicit_ranges.append(item.history_range)
    first = requirements[0]
    for field in ("market", "price_basis", "frequency"):
        if any(getattr(item, field) != getattr(first, field) for item in requirements[1:]):
            raise ValueError(f"Incompatible DataRequirement {field}.")
    return DataRequirement(
        market=first.market, frequency=first.frequency, price_basis=first.price_basis,
        universe=sorted({symbol for item in requirements for symbol in item.universe}),
        data_kinds=sorted({kind for item in requirements for kind in item.data_kinds}),
        history_range=DateRange(
            min(history.start for history in explicit_ranges),
            max(history.end for history in explicit_ranges),
        ),
    )


def load_supporting_archive(source: Path, requirement: DataRequirement) -> tuple[dict, dict[str, str]]:
    """Check an operator-side archive and bind it to the declared market and universe."""
    manifest = json.loads(source.read_bytes())
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"schema_version", "data_kind", "stock_pool", "evidence"}
        or type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1
        or manifest["data_kind"] not in ("real", "synthetic")
        or not isinstance(manifest["evidence"], list)
    ):
        raise ValueError("Provider sync needs a schema version 1 supporting archive.")
    pool = manifest["stock_pool"]
    if set(legacy_v1.stock_pool_lots(pool)) != set(requirement.universe):
        raise ValueError("Supporting archive stock pool must match the merged universe.")
    if legacy_v1.asset_class(pool) != requirement.market:
        raise ValueError("Supporting archive stock pool market differs from the requirement.")
    pool["securities"].sort(key=lambda row: row["symbol"])
    securities = {row["symbol"]: row["exchange"] for row in pool["securities"]}
    for symbol, exchange in securities.items():
        legacy_v1.stock_code(exchange, symbol, etf=requirement.market == "cn_etf")
    for item in manifest["evidence"]:
        if not isinstance(item, dict) or item.get("kind") == "price_archive":
            raise ValueError("Supporting evidence must not supply competing or adjusted price archives.")
        if item.get("kind") == "dividend_announcement" and item.get("source_role") is None:
            raise ValueError("Issuer dividend evidence requires an explicit source_role.")
        if item.get("kind") == "share_adjustment_announcement" and not item.get("original_path"):
            raise ValueError("Issuer share adjustments require archived original announcement terms.")
        if (
            item.get("kind") == "dividend_announcement" and item.get("source_role") == "issuer_announcement"
            and not item.get("original_path")
        ):
            raise ValueError("Issuer dividend evidence requires the original announcement archive.")
    return manifest, securities


def _status_dates(evidence: list[legacy_v1.Evidence], *, etf: bool) -> set[tuple[str, str]]:
    confirmed = set()
    for item in evidence:
        if item.metadata["kind"] != "trading_status":
            continue
        request = item.metadata["request"]
        decoded = legacy_v1.decode_market_response(
            "trading_status", item.metadata["provider"], request, item.payload, etf=etf,
        )
        confirmed.update(
            (request["symbol"], row["date"]) for row in decoded["records"]
            if row.get("status") in ("trading", "partial_halt", "suspended")
        )
    return confirmed


def validate_factor_events(actions: list[dict], symbol: str, events: list[dict], start: str, end: str) -> None:
    """Require agreement between vendor factor events and trusted issuer terms."""
    trusted = {
        (row["date"], row["type"]): row for row in actions
        if row["symbol"] == symbol and start <= row["date"] <= end
    }
    for event in events:
        day = event["ex_date"]
        for kind, key, neutral, tolerance in (
            ("cash_dividend", "cash_per_share", 0.0, 5e-4),
            ("share_adjustment", "share_ratio", 1.0, 1e-4),
        ):
            if abs(event[key] - neutral) <= 1e-6:
                continue
            action = trusted.pop((day, kind), None)
            if action is None or abs(action["ratio" if kind == "share_adjustment" else key] - event[key]) > tolerance:
                raise ValueError(f"Sina factor event for {symbol} on {day} lacks matching trusted {kind} terms.")
    if trusted:
        day, kind = min(trusted)
        raise ValueError(f"Trusted {kind} for {symbol} on {day} lacks matching Sina factor evidence.")


type PriceProvider = Literal["tencent", "tdx"]


@dataclass(frozen=True)
class _PriceAcquisition:
    writer: provider_build.ProviderBuildWriter
    securities: dict[str, str]
    start: str
    end: str
    sessions: list[str]
    available_at: str
    collected_at: str
    etf: bool
    transport: a_stock_data.Transport


def _tencent_prices(ctx: _PriceAcquisition) -> list[legacy_v1.Evidence]:
    session_set = set(ctx.sessions)
    evidence = []
    for symbol, exchange in ctx.securities.items():
        for selected, raw, bars in a_stock_data.acquire_tencent_daily(
            exchange, symbol, ctx.start, ctx.end, ctx.collected_at, etf=ctx.etf, archive=ctx.writer.archive,
            transport=ctx.transport,
        ):
            if any(row["date"] not in session_set for row in bars):
                raise ValueError(f"Tencent returned a bar outside confirmed sessions for {symbol}.")
            evidence.append(ctx.writer.price_evidence({
                "provider": selected["provider"], "source": selected["source"],
                "request": selected["request"], "available_at": ctx.available_at,
            }, raw, ctx.collected_at))
    return evidence


def _tdx_prices(ctx: _PriceAcquisition) -> list[legacy_v1.Evidence]:
    targets: dict[str, set[str]] = {}
    for symbol, exchange in ctx.securities.items():
        targets.setdefault(exchange, set()).add(symbol)
    evidence = []
    for day in ctx.sessions:
        selected, bars = a_stock_data.acquire_tdx_daily(
            day, targets, ctx.collected_at, etf=ctx.etf, archive=ctx.writer.archive, transport=ctx.transport,
        )
        for (exchange, symbol), bar in sorted(bars.items()):
            request = {
                "exchange": exchange, "symbol": symbol, "start": day, "end": day,
                "availability_policy": "etf_after_close_v1" if ctx.etf else "session_close",
            }
            evidence.append(ctx.writer.price_evidence({
                **selected, "provider": legacy_v1.TDX_DAILY, "request": request,
                "available_at": ctx.available_at,
            }, canonical_json({"exchange": exchange, "symbol": symbol, "records": [bar]}).encode(),
                ctx.collected_at))
    return evidence


_PRICE_ACQUIRERS: dict[str, Callable[[_PriceAcquisition], list[legacy_v1.Evidence]]] = {
    "tencent": _tencent_prices, "tdx": _tdx_prices,
}


def sync_requirements(
    root: Path, requirements: Sequence[DataRequirement], source: Path, *,
    collected_at: str | None = None, price_provider: PriceProvider = "tencent",
    transport: a_stock_data.Transport = legacy_v1.fetch_provider_response,
) -> dict:
    """Publish one immutable Build; never shorten a request or swap price vendors."""
    requirement = merge_requirements(requirements)
    if requirement.market not in CN_MARKETS or requirement.frequency != "1d":
        raise ValueError("Provider sync requires a supported Chinese market and daily (1d) frequency.")
    if requirement.price_basis != "unadjusted":
        raise ValueError("Provider sync requires an unadjusted execution price basis.")
    if "fundamentals" in requirement.data_kinds:
        raise ValueError("Provider sync does not support fundamentals.")
    acquire_prices = _PRICE_ACQUIRERS.get(price_provider)
    if acquire_prices is None:
        raise ValueError("Provider sync price_provider must be tencent or tdx.")
    manifest, securities = load_supporting_archive(source, requirement)
    if collected_at is None:
        collected_at = datetime.now(UTC).isoformat()
    legacy_v1.evidence_instant(collected_at, "collected_at")
    history = requirement.history_range
    if not isinstance(history, DateRange):
        raise ValueError("Automatic history must be resolved from evidence before provider sync.")
    start, end = history.start, history.end
    etf = requirement.market == "cn_etf"

    with provider_build.provider_build_writer(root) as writer:
        evidence = writer.import_evidence(source, manifest["evidence"])
        sessions = legacy_v1.confirmed_sessions(manifest["stock_pool"], evidence, start, end)
        if not sessions:
            raise ValueError(f"Provider sync has no confirmed sessions in {start}–{end}.")
        statuses = _status_dates(evidence, etf=etf)
        for symbol in securities:
            for day in sessions:
                if (symbol, day) not in statuses:
                    raise ValueError(f"Incomplete history for {symbol} on {day}: missing independent trading status.")
        available_at = sessions[-1] + (f"T{legacy_v1.FINALIZATION.isoformat()}+08:00" if etf else "T15:00:00+08:00")
        if legacy_v1.evidence_instant(collected_at, "collected_at") < legacy_v1.evidence_instant(available_at, "available_at"):
            raise ValueError(f"Requested session {sessions[-1]} is not yet available at collection.")
        writer.archive({"kind": "data_requirement", "price_provider": price_provider},
                       canonical_json(requirement.to_json()).encode(), collected_at)

        evidence += acquire_prices(_PriceAcquisition(
            writer, securities, start, end, sessions, available_at, collected_at, etf, transport,
        ))
        factors = {
            symbol: a_stock_data.acquire_etf_factors(
                exchange, symbol, start, end, collected_at, archive=writer.archive, transport=transport,
            )
            for symbol, exchange in securities.items() if etf
        }

        def validate(rows: dict, quality: dict) -> None:
            for gap in quality["gaps"]:
                if start <= gap["date"] <= end:
                    raise ValueError(f"Incomplete history for {gap['symbol']} on {gap['date']}: {gap['reason']}.")
            if quality["common_verified_ranges"] != [{
                "start": sessions[0], "end": sessions[-1], "sessions": len(sessions),
            }]:
                raise ValueError("Incomplete history across the merged universe.")
            for symbol, events in factors.items():
                validate_factor_events(rows["corporate_actions"], symbol, events, start, end)

        return writer.publish(manifest, evidence, start, sessions[-1], validate=validate)
