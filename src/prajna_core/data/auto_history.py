"""Automatic ETF history: plan from evidence, acquire per symbol, grade quality, cut Development.

Each symbol keeps its own evidenced history; the strategy snapshot is the longest
interval every symbol covers, and Development is one 70/30 cut of that interval.
"""

import json
import tempfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from prajna_core.adapters import a_stock_data, legacy_v1
from prajna_core.contracts.data import DataRequirement, DateRange
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data import provider_build
from prajna_core.data.development import materialize_dev_projection
from prajna_core.data.etf_actual import replay_actual_etf
from prajna_core.data.etf_authority import acquire_supporting_archive, replay_supporting_archive
from prajna_core.data.history_build import (
    archive_references,
    publish_history_build,
    read_history_build,
)
from prajna_core.data.requirement_sync import (
    load_supporting_archive,
    validate_factor_events,
)

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SETTLED = "15:31:00"
_STATE = "auto_history"
_JUMP = 0.07
PROVISIONAL_BASIS = "provisional_last_trusted_close"

# V1 replay gap reasons, grouped into the observation classes an operator acts on.
_CATEGORIES = {
    "missing_positive_volume_or_daily_quote": "zero_volume",
    "missing_price_archive": "missing",
    "trading_status_evidence_missing": "missing",
    "missing_raw_previous_close": "missing",
    "unconfirmed_vendor_suspension": "missing",
    "quote_outside_evidenced_price_band": "unusual_jump",
    "whole_day_halt_conflicts_with_prices": "evidence_conflict",
    "conflicting_trading_status": "evidence_conflict",
    "conflicting_open": "evidence_conflict",
    "conflicting_ohlc": "evidence_conflict",
    "conflicting_volume": "evidence_conflict",
    "previous_close_conflicts_with_preceding_raw_close": "evidence_conflict",
    "contradictory_halt_window": "evidence_conflict",
}
# Missing or zero-volume sessions stay as non-tradable "unknown" rows; anything else blocks.
_RETAINABLE = {"missing", "zero_volume"}


def settled_day(collected_at: str) -> str:
    """The latest calendar day whose ETF close had settled at collection."""
    instant = legacy_v1.evidence_instant(collected_at, "collected_at").astimezone(_SHANGHAI)
    day = instant.date()
    return (day if instant.strftime("%H:%M:%S") >= _SETTLED else day - timedelta(days=1)).isoformat()


def _settled_at(day: str) -> str:
    return f"{day}T{_SETTLED}+08:00"


def _shift(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


@dataclass(frozen=True)
class HistoryPlan:
    stock_pool: dict
    securities: dict[str, str]
    data_kind: str
    histories: dict[str, list[str]]
    blockers: list[dict]

    @property
    def common(self) -> list[str]:
        if not self.histories or not all(self.histories.values()):
            return []
        start = max(days[0] for days in self.histories.values())
        end = min(days[-1] for days in self.histories.values())
        return sorted(set.intersection(*(set(days) for days in self.histories.values()))) if start <= end else []

    def to_json(self) -> dict:
        return {
            "symbols": {symbol: {"history": _span(days)} for symbol, days in self.histories.items()},
            "common_interval": _span(self.common),
        }


def _span(days: Sequence[str]) -> dict | None:
    return {"start": days[0], "end": days[-1], "sessions": len(days)} if days else None


def _diagnostic(symbol: str, day: str | None, category: str, reason: str, *, blocking: bool = True) -> dict:
    return {"symbol": symbol, "date": day, "category": category, "reason": reason, "blocking": blocking}


def plan_history(manifest: dict, securities: dict[str, str], evidence: list, collected_at: str) -> HistoryPlan:
    """Widest evidenced history per symbol: listing (or first calendar day) to the latest settled session."""
    calendars = [item for item in evidence if item.metadata["kind"] == "exchange_calendar"]
    blockers = []
    if not calendars:
        raise ValueError("Automatic history requires exchange calendar evidence.")
    first = min(item.metadata["request"]["start"] for item in calendars)
    last = min(max(item.metadata["request"]["end"] for item in calendars), settled_day(collected_at))
    sessions = {
        exchange: legacy_v1.confirmed_sessions({
            **manifest["stock_pool"],
            "securities": [row for row in manifest["stock_pool"]["securities"] if row["exchange"] == exchange],
        }, [item for item in calendars if item.metadata["request"]["exchange"] == exchange], first, last)
        for exchange in sorted(set(securities.values()))
    }
    listings: dict[str, set[str]] = {symbol: set() for symbol in securities}
    for item in evidence:
        meta = item.metadata
        if meta["kind"] == "security_profile":
            payload = legacy_v1.decode_market_response(
                "security_profile", meta["provider"], meta["request"], item.payload, etf=True,
            )
            listings[meta["request"]["symbol"]].add(payload["listing_date"])
    histories = {}
    for symbol in sorted(securities):
        found = listings[symbol]
        if len(found) != 1:
            category, reason = ("evidence_conflict", "conflicting_listing_date") if found else (
                "missing", "etf_listing_profile_missing")
            blockers.append(_diagnostic(symbol, None, category, reason))
        listing = min(found, default=None)
        histories[symbol] = [day for day in sessions[securities[symbol]] if listing is not None and day >= listing]
        if found and not histories[symbol]:
            blockers.append(_diagnostic(symbol, listing, "missing", "no_settled_session_since_listing"))
    plan = HistoryPlan(manifest["stock_pool"], securities, manifest["data_kind"], histories, blockers)
    if not blockers and not plan.common:
        blockers.append(_diagnostic("*", None, "missing", "no_common_interval"))
    return plan


class _Ledger:
    """Verified per-symbol acquisitions that a rerun reuses instead of refetching."""

    def __init__(self, root: Path, namespace: str):
        self.path = root / _STATE / "ledgers" / f"{namespace}.json"
        self.state = json.loads(self.path.read_bytes()) if self.path.exists() else {
            "schema_version": 1, "prices": {}, "factors": {},
        }

    def chunks(self, symbol: str) -> list[dict]:
        return self.state["prices"].get(symbol, [])

    def factors(self, symbol: str) -> dict | None:
        return self.state["factors"].get(symbol)

    def record(self, symbol: str, chunks: list[dict], factors: dict) -> None:
        self.state["prices"][symbol] = [*self.chunks(symbol), *chunks]
        self.state["factors"][symbol] = factors
        legacy_v1.write_text_atomic(self.path, canonical_json(self.state) + "\n", mode=0o600)


def _missing_ranges(days: list[str], chunks: list[dict]) -> list[tuple[str, str]]:
    if not chunks:
        return [(days[0], days[-1])]
    covered = sorted((item["descriptor"]["request"]["start"], item["descriptor"]["request"]["end"])
                     for item in chunks)
    ranges, start, last = [], None, None
    for day in days:
        if any(lo <= day <= hi for lo, hi in covered):
            if start is not None:
                ranges.append((start, last))
                start = None
        else:
            start = start or day
            last = day
    if start is not None:
        ranges.append((start, last))
    return ranges


def _suspended(evidence: list, symbol: str) -> set[str]:
    days = set()
    for item in evidence:
        meta = item.metadata
        if meta["kind"] == "trading_status" and meta["request"].get("symbol") == symbol:
            decoded = legacy_v1.decode_market_response(
                "trading_status", meta["provider"], meta["request"], item.payload, etf=True,
            )
            days.update(row["date"] for row in decoded["records"] if row.get("status") == "suspended")
    return days


def _acquire(writer, ledger: _Ledger, plan: HistoryPlan, evidence: list, collected_at: str, transport) -> dict:
    """Fetch only unverified ranges; a failed or unpublished symbol is retried on the next run."""
    outcomes = {}
    for symbol, days in plan.histories.items():
        exchange = plan.securities[symbol]
        ranges = _missing_ranges(days, ledger.chunks(symbol))
        factors = ledger.factors(symbol)
        if not ranges and factors and factors.get("receipts") and (factors["start"], factors["end"]) == (days[0], days[-1]):
            outcomes[symbol] = {"acquisition": "reused"}
            continue
        fresh = []
        try:
            for start, end in ranges:
                for selected, raw, bars in a_stock_data.acquire_tencent_daily(
                    exchange, symbol, start, end, collected_at, etf=True, archive=writer.archive,
                    transport=transport,
                ):
                    descriptor = {"provider": selected["provider"], "source": selected["source"],
                                  "request": selected["request"], "available_at": _settled_at(days[-1])}
                    item = writer.price_evidence(descriptor, raw, collected_at)
                    fresh.append(({"descriptor": descriptor, "collected_at": collected_at,
                                   "sha256": item.metadata["sha256"],
                                   "archive_path": item.metadata["archive_path"]}, bars))
            factor_start = len(writer.acquisitions)
            events = a_stock_data.acquire_etf_factors(
                exchange, symbol, days[0], days[-1], collected_at, archive=writer.archive, transport=transport,
            )
        except (ValueError, OSError) as error:
            outcomes[symbol] = {"acquisition": "retryable_failure", "problem": str(error)}
            continue
        latest = max((row["date"] for _, bars in fresh for row in bars), default="")
        suspended = _suspended(evidence, symbol)
        pending = [
            day for day in days
            if day > latest and day not in suspended and any(start <= day <= end for start, end in ranges)
        ]
        if pending:
            outcomes[symbol] = {"acquisition": "pending_publication", "pending_dates": pending,
                                "problem": "provider has not published these settled sessions"}
            continue
        ledger.record(symbol, [chunk for chunk, _ in fresh], {
            "start": days[0], "end": days[-1], "events": events,
            "receipts": list(writer.acquisitions[factor_start:]),
        })
        outcomes[symbol] = {"acquisition": "acquired"}
    return outcomes


def _ledger_prices(writer, ledger: _Ledger, plan: HistoryPlan) -> list:
    return [
        writer.price_evidence(chunk["descriptor"], writer.archived(chunk), chunk["collected_at"])
        for symbol in plan.histories for chunk in ledger.chunks(symbol)
    ]


def _clean_category(row: dict) -> tuple[str, str | None]:
    if row["trading_status"] == "suspended":
        return "suspended", None
    prior = row.get("previous_close")
    if prior and all(row[key] == prior for key in ("open", "high", "low", "close")):
        return "stale", "repeated_previous_close"
    if prior and abs(row["close"] / prior - 1) > _JUMP:
        return "unusual_jump", f"close_move_above_{round(_JUMP * 100)}pct"
    return "valid", None


def grade_quality(plan: HistoryPlan, rows: dict, quality: dict) -> tuple[list[dict], Counter, list[dict]]:
    """Classify every symbol-session in its own history; block only what the snapshot cannot hold."""
    common = set(plan.common)
    issues: dict[tuple[str, str], str] = {}
    for gap in quality["gaps"]:
        key, reason = (gap["symbol"], gap["date"]), gap["reason"]
        if key not in issues or _CATEGORIES.get(issues[key]) in _RETAINABLE:
            issues[key] = reason
    actions = {(row["symbol"], row["date"]) for row in rows["corporate_actions"]}
    observations, counts, marks, seen, trusted = [], Counter(), [], set(), {}
    for row in sorted(rows["raw_bars"], key=lambda item: (item["symbol"], item["date"])):
        symbol, day = row["symbol"], row["date"]
        if day not in plan.histories.get(symbol, ()):
            continue
        seen.add((symbol, day))
        reason = issues.get((symbol, day))
        category = _CATEGORIES.get(reason, "unsupported_gap") if reason else None
        if reason is None:
            category, reason = _clean_category(row)
        blocking = (symbol, day) in issues and category not in _RETAINABLE and day in common
        counts[category] += 1
        if category != "valid":
            observations.append(_diagnostic(symbol, day, category, reason, blocking=blocking))
        if category in _RETAINABLE and day in common:
            source = trusted.get(symbol)
            if source is None or any(source[0] < action_day <= day for owner, action_day in actions if owner == symbol):
                observations.append(_diagnostic(symbol, day, "unsafe_valuation", "unsafe_provisional_valuation"))
            else:
                marks.append({"symbol": symbol, "date": day, "price": source[1], "basis": PROVISIONAL_BASIS,
                              "source_date": source[0]})
        if row["close"] is not None:
            trusted[symbol] = (day, row["close"])
    for gap in quality["market_export_blockers"]:
        key = gap["symbol"], gap["date"]
        if key not in seen or gap["reason"] != issues.get(key):
            observations.append(_diagnostic(
                gap["symbol"], gap["date"], _CATEGORIES.get(gap["reason"], "unsupported_gap"), gap["reason"],
            ))
    return observations, counts, marks


def _strategy_snapshot(plan: HistoryPlan, rows: dict, marks: list[dict]) -> dict:
    inside = set(plan.common)
    return {
        "data_kind": plan.data_kind, "stock_pool": plan.stock_pool,
        "calendar": [row for row in rows["calendar"] if row["date"] in inside],
        "raw_bars": [
            {**row, "available_at": row["available_at"] or _settled_at(row["date"])}
            for row in rows["raw_bars"] if row["date"] in inside
        ],
        "derived": [row for row in rows["derived"] if row["date"] in inside],
        "corporate_actions": [row for row in rows["corporate_actions"] if row["date"] in inside],
        "dividend_facts": rows["dividend_facts"],
        "valuation_marks": marks,
    }


def _require_auto(requirement: DataRequirement) -> None:
    if (
        requirement.market != "cn_etf" or requirement.frequency != "1d"
        or requirement.price_basis != "unadjusted" or requirement.history_range != "auto"
    ):
        raise ValueError("Automatic history sync supports cn_etf, 1d, unadjusted, history_range: auto.")


def preview_history(requirement: DataRequirement, source: Path | None, *, collected_at: str) -> dict:
    """Read-only plan; a first run cannot know the bounds before gathering evidence."""
    _require_auto(requirement)
    if source is None:
        return {
            "status": "planned", "collected_at": collected_at, "settled_through": settled_day(collected_at),
            "symbols": {symbol: {"history": None} for symbol in requirement.universe},
            "common_interval": None, "blockers": [],
            "next_action": "sync enumerates exchange listings, calendars, halts/actions, Tencent bars and Sina factors",
        }
    manifest, securities = load_supporting_archive(source, requirement)
    with tempfile.TemporaryDirectory(prefix="prajna-history-plan-") as scratch:
        evidence = [
            legacy_v1.content_evidence(item)
            for item in legacy_v1.read_evidence_inputs(Path(scratch), source, manifest["evidence"])
        ]
    plan = plan_history(manifest, securities, evidence, collected_at)
    return {"status": "blocked" if plan.blockers else "planned", "data_kind": plan.data_kind,
            "collected_at": collected_at, **plan.to_json(), "blockers": plan.blockers}


def sync_history(
    data_root: Path, requirement: DataRequirement, source: Path | None = None, *, collected_at: str | None = None,
    transport: a_stock_data.Transport = legacy_v1.fetch_provider_response,
) -> dict:
    """Acquire, grade and snapshot automatic history; materialize Development only when unblocked."""
    _require_auto(requirement)
    collected_at = collected_at or datetime.now(UTC).isoformat()
    live = source is None
    with provider_build.provider_build_writer(data_root / "market_data") as writer:
        if live:
            with tempfile.TemporaryDirectory(prefix="prajna-etf-authority-") as incoming:
                try:
                    source = acquire_supporting_archive(
                        requirement, Path(incoming), collected_at=collected_at, archive=writer.archive,
                    )
                    manifest, securities = load_supporting_archive(source, requirement)
                    evidence = writer.import_evidence(source, manifest["evidence"])
                except (ValueError, OSError) as error:
                    return {
                        "status": "blocked", "stage": "authority", "collected_at": collected_at,
                        "blockers": [_diagnostic("*", None, "authority_evidence_unverified", str(error))],
                    }
        else:
            manifest, securities = load_supporting_archive(source, requirement)
            if legacy_v1.provider_test_url() and manifest["data_kind"] != "synthetic":
                raise ValueError("Loopback acquisition requires a synthetic supporting archive.")
            evidence = writer.import_evidence(source, manifest["evidence"])
        authority_raw = list(writer.acquisitions)
        plan = plan_history(manifest, securities, evidence, collected_at)
        report = {"data_kind": plan.data_kind, "collected_at": collected_at, **plan.to_json()}
        if plan.blockers:
            return {"status": "blocked", **report, "blockers": plan.blockers}
        origin = legacy_v1.provider_test_url() or ("official" if transport is legacy_v1.fetch_provider_response else None)
        if origin is None and plan.data_kind == "real":
            raise ValueError("Real automatic history requires the official provider transport.")
        ledger = _Ledger(writer.root, digest({"data_kind": plan.data_kind, "provider": origin or "custom-fixture"}))
        for symbol, outcome in _acquire(writer, ledger, plan, evidence, collected_at, transport).items():
            report["symbols"][symbol].update(outcome)
        waiting = {row["acquisition"] for row in report["symbols"].values()} - {"acquired", "reused"}
        if waiting:
            status = "retryable_failure" if "retryable_failure" in waiting else "pending_publication"
            return {"status": status, **report, "blockers": []}
        evidence = provider_build.sorted_evidence([*evidence, *_ledger_prices(writer, ledger, plan)])
        factors = {symbol: ledger.factors(symbol) for symbol in plan.histories}
        rows, quality, marks, blockers = _replay(plan, evidence, factors, live, writer)
        report.update(quality=quality, valuation_marks=marks, blockers=blockers)
        if blockers:
            return {"status": "blocked", **report}
        snapshot = _strategy_snapshot(plan, rows, marks)
        build = {
            "schema_version": 2, "requirement": requirement.to_json(), "stock_pool": plan.stock_pool,
            "data_kind": plan.data_kind, "histories": plan.histories, "authority_mode": live,
            "evidence": [item.metadata for item in evidence], "authority_raw": authority_raw,
            "factors": factors, "rows": rows, "quality": quality, "snapshot_id": digest(snapshot),
        }
        build_id = publish_history_build(writer.root, build, snapshot)
    common = plan.common
    development = materialize_dev_projection(
        {name: snapshot[name] for name in ("calendar", "raw_bars", "corporate_actions", "derived", "valuation_marks")},
        dev_snapshots=data_root / "dev_snapshots", build_id=build_id, snapshot_id=build["snapshot_id"],
        history_range=DateRange(common[0], common[-1]), as_of=common[-1], data_kind=plan.data_kind,
    )
    return {
        "status": "ready", **report, "build_id": build_id, "snapshot_id": build["snapshot_id"],
        "dev_snapshot_id": development.projection.dev_snapshot_id,
        "development": _span(development.projection.dev_calendar),
    }


def value_unknown_sessions(equity_curve: list[dict], marks: list[dict]) -> list[dict]:
    """Value held positions on retained unknown sessions at their disclosed provisional marks.

    Only the valuation changes: fills, orders and cash stay exactly as the A-share engine
    recorded them. A point keeps its unknown NAV unless every unmarked holding has a mark.
    """
    by_session = {(mark["symbol"], mark["date"]): mark for mark in marks}
    points = []
    for point in equity_curve:
        unmarked = {
            symbol: holding for symbol, holding in point["holdings"].items()
            if holding.get("valuation_basis") == "missing" and holding.get("quantity")
        }
        receivable = point.get("dividend_receivables")
        if (
            not unmarked or any((symbol, point["date"]) not in by_session for symbol in unmarked)
            or (receivable is None and point.get("receivables"))
        ):
            points.append(point)
            continue
        holdings = dict(point["holdings"])
        for symbol, holding in unmarked.items():
            mark = by_session[symbol, point["date"]]
            holdings[symbol] = {
                **holding, "valuation_price": mark["price"], "market_value": holding["quantity"] * mark["price"],
                "valuation_basis": mark["basis"],
                "provisional": {"source_date": mark["source_date"], "price": mark["price"]},
            }
        market_value = sum(holding["market_value"] or 0.0 for holding in holdings.values())
        points.append({
            **point, "holdings": holdings, "market_value": market_value, "valuation_basis": "provisional",
            "nav": point["cash"] + market_value + (receivable or 0.0),
        })
    return points


def _replay(plan, evidence, factors, live, writer):
    if live:
        rows, quality = replay_actual_etf(
            plan.stock_pool, evidence, data_kind=plan.data_kind, histories=plan.histories,
        )
    else:
        rows, quality = legacy_v1.replay(
            plan.stock_pool, evidence, data_kind=plan.data_kind,
            market_start=min(days[0] for days in plan.histories.values()),
            market_through=max(days[-1] for days in plan.histories.values()),
        )
    observations, counts, marks = grade_quality(plan, rows, quality)
    for symbol, days in plan.histories.items():
        try:
            receipts = {r["request"]["kind"]: r for r in factors[symbol]["receipts"]}
            raw = {kind: writer.archived(receipts[kind]) for kind in ("qfq", "hfq")}
            for kind, payload in raw.items():
                a_stock_data.parse_sina_factors(payload, plan.securities[symbol], symbol, kind)
            events = legacy_v1.extract_sina_etf_events(raw["qfq"], raw["hfq"], symbol, days[0], days[-1])
            if events != factors[symbol]["events"]:
                raise ValueError("Sina factor event replay differs from its archived receipt.")
            validate_factor_events(rows["corporate_actions"], symbol, events, days[0], days[-1])
        except (KeyError, ValueError) as error:
            observations.append(_diagnostic(symbol, None, "evidence_conflict", str(error)))
    return rows, {"counts": dict(sorted(counts.items())), "observations": observations}, marks, [
        row for row in observations if row["blocking"]
    ]


def strategy_snapshot(data_root: Path, build_id: str) -> dict:
    """Engine-ready strategy snapshot verified against its Build and raw evidence."""
    root = legacy_v1.store_root(data_root / "market_data")
    _, snapshot = read_history_build(root, build_id)
    return snapshot


def rebuild_history(data_root: Path, replay_root: Path, build_id: str) -> dict:
    """Recompute an automatic-history Build from its archived responses; never fetch."""
    source = legacy_v1.store_root(data_root / "market_data")
    if (replay_root / "market_data").resolve() == source:
        raise ValueError("Archive replay requires a distinct data root.")
    build, snapshot = read_history_build(source, build_id)
    pool, histories = build["stock_pool"], build["histories"]
    plan = HistoryPlan(pool, {r["symbol"]: r["exchange"] for r in pool["securities"]},
                       build["data_kind"], histories, [])
    source_reader = provider_build.ProviderBuildWriter(source)
    evidence = [legacy_v1.Evidence(meta, json.loads(source_reader.archived(meta))) for meta in build["evidence"]]
    if build["authority_mode"]:
        require = DataRequirement(**build["requirement"])
        with tempfile.TemporaryDirectory(prefix="prajna-authority-rebuild-") as scratch:
            directory = Path(scratch)
            replayed = replay_supporting_archive(
                require, directory / "incoming", data_kind=build["data_kind"],
                receipts=build["authority_raw"], archived=source_reader.archived,
            )
            archive, _ = load_supporting_archive(replayed, require)
            rebuilt = [legacy_v1.content_evidence(item) for item in legacy_v1.read_evidence_inputs(
                directory, replayed, archive["evidence"],
            )]
        expected = sorted((i for i in evidence if i.metadata["kind"] != "price_archive"), key=lambda i: i.metadata["id"])
        if sorted(rebuilt, key=lambda i: i.metadata["id"]) != expected:
            raise ValueError("Archived original venue responses do not reproduce the authority evidence.")
    rows, quality, marks, blockers = _replay(plan, evidence, build["factors"], build["authority_mode"], source_reader)
    if blockers or rows != build["rows"] or quality != build["quality"] or _strategy_snapshot(plan, rows, marks) != snapshot:
        raise ValueError("Replayed evidence did not reproduce the immutable automatic-history Build.")
    with provider_build.provider_build_writer(replay_root / "market_data") as destination:
        for ref in archive_references(build):
            legacy_v1.archive_raw(destination.root, source_reader.archived(ref), ref["archive_path"])
        rebuilt = publish_history_build(destination.root, build, snapshot)
    return {"status": "reproduced", "data_kind": plan.data_kind, "build_id": rebuilt, "snapshot_id": build["snapshot_id"]}
