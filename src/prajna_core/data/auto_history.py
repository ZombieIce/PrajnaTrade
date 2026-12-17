"""Automatic ETF history: plan from evidence, acquire per symbol, grade quality, cut Development.

Each symbol keeps its own evidenced history; the strategy snapshot is the longest
interval every symbol covers, and Development is one 70/30 cut of that interval.
"""

import json
import re
import tempfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from prajna_core.adapters import a_stock_data, legacy_v1
from prajna_core.contracts.data import DataRequirement, DateRange
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data import provider_build
from prajna_core.data.development import materialize_dev_projection
from prajna_core.data.etf_actual import (
    bind_prior_close_availability,
    replay_actual_etf,
    retain_observed_valuations,
)
from prajna_core.data.etf_authority import (
    AuthorityResume,
    acquire_supporting_archive,
    replay_supporting_archive,
)
from prajna_core.data.history_build import (
    archive_references,
    publish_history_build,
    read_archived_bytes,
    read_history_build,
)
from prajna_core.data.history_receipts import publish_snapshot_receipt
from prajna_core.data.requirement_sync import (
    load_supporting_archive,
    validate_factor_events,
)
from prajna_core.market.etf_execution import execution_ineligibility
from prajna_core.market.etf_valuation import PROVISIONAL_BASIS, UNUSUAL_MOVE
from prajna_core.market.pit import available_by, session_cutoff

_STATE = "auto_history"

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
    instant = legacy_v1.evidence_instant(collected_at, "collected_at").astimezone(legacy_v1.CN_TZ)
    return legacy_v1.latest_settled_day(instant)


def _settled_at(day: str) -> str:
    return f"{day}T{legacy_v1.FINALIZATION.isoformat()}+08:00"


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


def plan_history(
    manifest: dict, securities: dict[str, str], evidence: list, collected_at: str, *,
    requested: DateRange | None = None, partial: bool = False,
) -> HistoryPlan:
    """Widest evidenced history per symbol: listing (or first calendar day) to the latest settled session."""
    calendars = [item for item in evidence if item.metadata["kind"] == "exchange_calendar"]
    blockers = []
    if not calendars and not partial:
        raise ValueError("Automatic history requires exchange calendar evidence.")
    sessions = {}
    for exchange in sorted(set(securities.values())):
        expected = [item for item in calendars if item.metadata["request"]["exchange"] == exchange]
        sessions[exchange] = []
        if not expected:
            blockers.append(_diagnostic(exchange, None, "missing", "exchange_calendar_coverage_missing"))
            continue
        first = requested.start if requested is not None else min(item.metadata["request"]["start"] for item in expected)
        through = requested.end if requested is not None else settled_day(collected_at)
        if requested is None and not partial:
            # A supplied archive deliberately fixes research coverage.
            through = min(max(item.metadata["request"]["end"] for item in expected), through)
        try:
            if through > settled_day(collected_at):
                raise ValueError("Requested history end exceeds the settled bound.")
            sessions[exchange] = legacy_v1.confirmed_sessions({
                **manifest["stock_pool"],
                "securities": [row for row in manifest["stock_pool"]["securities"] if row["exchange"] == exchange],
            }, expected, first, through)
        except ValueError as error:
            blockers.append(_diagnostic(exchange, None, "missing", str(error)))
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
        if requested is not None and listing is not None and listing > requested.start:
            blockers.append(_diagnostic(symbol, requested.start, "missing", "requested_history_before_listing"))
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

    def save(self) -> None:
        legacy_v1.write_text_atomic(self.path, canonical_json(self.state) + "\n", mode=0o600)

    def factor_parts(self, symbol: str, start: str, end: str) -> dict:
        return self.state.setdefault("factor_parts", {}).setdefault(symbol, {}).setdefault(f"{start}/{end}", {})

    def record(self, symbol: str, chunks: list[dict], factors: dict | None) -> None:
        known = {(c["sha256"], canonical_json(c["descriptor"])) for c in self.chunks(symbol)}
        added = [c for c in chunks if (c["sha256"], canonical_json(c["descriptor"])) not in known]
        self.state["prices"][symbol] = [*self.chunks(symbol), *added]
        if factors is not None:
            self.state["factors"][symbol] = factors
        self.save()


def _ranges(days: list[str], selected: set[str]) -> list[tuple[str, str]]:
    ranges, start, last = [], None, None
    for day in [*days, None]:
        if day in selected:
            start = start or day
            last = day
        elif start is not None:
            ranges.append((start, last))
            start = None
    return ranges


def _verified_days(root: Path, chunks: list[dict], exchange: str, symbol: str) -> set[str]:
    """A successful timestamp range is not proof of rows at every session in it."""
    verified = set()
    for ref in chunks:
        request = ref["descriptor"]["request"]
        if request["exchange"] != exchange or request["symbol"] != symbol:
            raise ValueError("Mismatched price receipt in automatic-history ledger.")
        for row in a_stock_data.parse_tencent_daily(read_archived_bytes(root, ref), exchange, symbol, etf=True):
            if not request["start"] <= row["date"] <= request["end"]:
                raise ValueError("Automatic-history receipt includes an out-of-range quote.")
            # A zero-volume row is a verified vendor observation, not a trade
            # and not proof of absence. Remain conservative rather than silently
            # replacing contradictory prices when a subsequent query differs.
            verified.add(row["date"])
    return verified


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


def _acquire_factors(writer, ledger, exchange, symbol, first, last, collected_at, transport):
    parts = ledger.factor_parts(symbol, first, last)
    receipts = []

    def fetch(url, params, referer):
        kind = url.rsplit("/", 1)[-1].removesuffix(".js")
        if kind in parts:
            ref = parts[kind]
            if ref["source"] != url or ref["request"] != {"symbol": symbol, "exchange": exchange, "kind": kind}:
                raise ValueError("Factor receipt does not match the requested source.")
            return writer.archived(ref)
        return transport(url, params, referer)

    def archive(descriptor, payload, stamp):
        kind = descriptor["request"]["kind"]
        if kind in parts:
            ref = parts[kind]
        else:
            ref = {**descriptor, **writer.archive(descriptor, payload, stamp), "collected_at": stamp}
            parsed = a_stock_data.parse_sina_factors(payload, exchange, symbol, kind)
            if parsed[0]["date"] <= first:
                parts[kind] = ref
                ledger.save()
        receipts.append(ref)
        return {key: ref[key] for key in ("sha256", "archive_path")}

    events = a_stock_data.acquire_etf_factors(
        exchange, symbol, first, last, collected_at, archive=archive, transport=fetch,
    )
    return {"start": first, "end": last, "events": events, "receipts": receipts}


def _acquire(
    writer, ledger: _Ledger, plan: HistoryPlan, evidence: list, collected_at: str, transport, *,
    fallback_windows: dict[str, DateRange],
) -> dict:
    """Fetch outstanding sessions only; retain verified coverage even on a partial response."""
    outcomes = {}
    for symbol, days in plan.histories.items():
        exchange = plan.securities[symbol]
        covered = _verified_days(writer.root, ledger.chunks(symbol), exchange, symbol)
        suspended = _suspended(evidence, symbol)
        # Initial acquisition includes known halts to detect a conflicting
        # positive quote. Once a span was queried, confirmed absences are
        # reusable, while omitted ordinary sessions remain outstanding.
        chunks = ledger.chunks(symbol)
        checked_days = {
            day for day in days if any(
                c["descriptor"]["request"]["start"] <= day <= c["descriptor"]["request"]["end"]
                for c in chunks
            )
        }
        missing = set(days) - covered - (checked_days & suspended)
        ranges = sorted([
            *((start, end, False) for start, end in _ranges(days, missing - checked_days)),
            *((start, end, True) for start, end in _ranges(days, missing & checked_days)),
        ])
        window = fallback_windows.get(symbol)
        if not days:
            if window is None:
                outcomes[symbol] = {"acquisition": "unresolved", "missing_dates": [],
                                    "problem": "no_evidenced_query_interval"}
                continue
            # Query a bounded interval without interpreting weekdays or empty
            # vendor responses as official exchange sessions.
            requested_days = [_shift(window.start, offset) for offset in range(
                (date.fromisoformat(window.end) - date.fromisoformat(window.start)).days + 1
            )]
            earlier = [c["descriptor"]["request"] for c in chunks]
            outstanding = {
                day for day in requested_days if not any(q["start"] <= day <= q["end"] for q in earlier)
            }
            ranges = [(start, end, False) for start, end in _ranges(requested_days, outstanding)]
        first, last = (days[0], days[-1]) if days else (window.start, window.end)
        factors = ledger.factors(symbol)
        factors_ready = factors and factors.get("receipts") and (factors["start"], factors["end"]) == (
            first, last,
        )
        if not ranges and factors_ready:
            outcomes[symbol] = {"acquisition": "reused", "missing_dates": [],
                                "sources": {"prices": "reused", "adjustment_factors": "reused"}}
            continue
        fresh, failures = [], {}
        for start, end, previously_missing in ranges:
            try:
                for selected, raw, bars in a_stock_data.acquire_tencent_daily(
                    exchange, symbol, start, end, collected_at, etf=True, archive=writer.archive,
                    transport=transport,
                ):
                    request = dict(selected["request"])
                    timestamp = _settled_at(last)
                    if previously_missing:
                        # An endpoint that did not deliver a requested quote is
                        # not evidence the quote existed at the original close.
                        request.pop("availability_policy", None)
                        timestamp = collected_at
                    descriptor = {"provider": selected["provider"], "source": selected["source"],
                                  "request": request, "available_at": timestamp}
                    item = writer.price_evidence(descriptor, raw, collected_at)
                    fresh.append({"descriptor": descriptor, "collected_at": collected_at,
                                  "sha256": item.metadata["sha256"], "archive_path": item.metadata["archive_path"]})
                    covered.update(row["date"] for row in bars)
            except (ValueError, OSError) as error:
                failures.setdefault("prices", []).append({"start": start, "end": end, "problem": str(error)})
        if not factors_ready:
            try:
                factors = _acquire_factors(writer, ledger, exchange, symbol, first, last, collected_at, transport)
            except (ValueError, OSError) as error:
                failures["adjustment_factors"] = [{"start": first, "end": last, "problem": str(error)}]
        if fresh or not factors_ready and "adjustment_factors" not in failures:
            ledger.record(symbol, fresh, factors)
        sources = {name: ("retryable_failure" if name in failures else "acquired" if attempted else "reused")
                   for name, attempted in (("prices", bool(ranges)), ("adjustment_factors", not factors_ready))}
        missing = sorted(set(days) - covered - suspended)
        latest = max(covered | suspended, default="")
        pending = [day for day in missing if day > latest]
        if failures:
            outcomes[symbol] = {"acquisition": "retryable_failure", "failed_sources": failures,
                                "problem": next(iter(failures.values()))[0]["problem"], "missing_dates": missing}
        elif pending:
            outcomes[symbol] = {"acquisition": "pending_publication", "pending_dates": pending,
                                "missing_dates": missing, "problem": "provider has not published these settled sessions"}
        else:
            outcomes[symbol] = {"acquisition": "acquired", "missing_dates": missing}
        outcomes[symbol]["sources"] = sources
    return outcomes


def _ledger_prices(writer, ledger: _Ledger, plan: HistoryPlan) -> list:
    return [
        writer.price_evidence(chunk["descriptor"], writer.archived(chunk), chunk["collected_at"])
        for symbol, days in plan.histories.items() for chunk in ledger.chunks(symbol)
        if chunk["descriptor"]["request"]["start"] <= days[-1]
        and chunk["descriptor"]["request"]["end"] >= days[0]
    ]


def _clean_category(row: dict) -> tuple[str, str | None]:
    if row["trading_status"] == "suspended":
        return "suspended", None
    prior = row.get("previous_close")
    if prior and all(row[key] == prior for key in ("open", "high", "low", "close")):
        return "stale", "repeated_previous_close"
    if prior and abs(row["close"] / prior - 1) > UNUSUAL_MOVE:
        return "unusual_jump", f"close_move_above_{round(UNUSUAL_MOVE * 100)}pct"
    return "valid", None


def grade_quality(
    plan: HistoryPlan, rows: dict, quality: dict, *, layered: bool = False,
) -> tuple[list[dict], Counter, list[dict]]:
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
        stamp = row.get("close_available_at") or row.get("available_at")
        known = row.get("close") is not None and available_by(stamp, session_cutoff(day))
        if reason is None:
            category, reason = (
                ("missing", "trading_status_evidence_missing") if row.get("valuation_basis") else _clean_category(row)
            )
            if row.get("close") is not None and not known:
                category, reason = "missing", "quote_available_after_session"
        blocking = (symbol, day) in issues and category not in _RETAINABLE and day in common
        counts[category] += 1
        if category != "valid":
            observations.append(_diagnostic(symbol, day, category, reason, blocking=blocking))
        if (category in _RETAINABLE and day in common
                and not (layered and known and row.get("valuation_basis") == "observed_close_status_unverified")):
            source = trusted.get(symbol)
            if source is None or any(source[0] < action_day <= day for owner, action_day in actions if owner == symbol):
                observations.append(_diagnostic(symbol, day, "unsafe_valuation", "unsafe_provisional_valuation"))
            else:
                marks.append({"symbol": symbol, "date": day, "price": source[1], "basis": PROVISIONAL_BASIS,
                              "source_date": source[0], "source_available_at": source[2]})
        if known and row.get("trading_status") in ("trading", "partial_halt") and (symbol, day) not in issues:
            trusted[symbol] = (day, row["close"], stamp)
    for gap in quality["market_export_blockers"]:
        key = gap["symbol"], gap["date"]
        if key not in seen or gap["reason"] != issues.get(key):
            observations.append(_diagnostic(
                gap["symbol"], gap["date"], _CATEGORIES.get(gap["reason"], "unsupported_gap"), gap["reason"],
            ))
    return observations, counts, marks


def _evidence_quality(plan, rows, quality, marks, *, blocked=False):
    """One operator-side qualification, without altering the trading calendar."""
    common = set(plan.common)
    provisional = {(mark["symbol"], mark["date"]) for mark in marks}
    exceptions, unscorable = [], []
    execution_counts = Counter()
    for row in rows["raw_bars"]:
        symbol, day = row["symbol"], row["date"]
        if day not in common:
            continue
        status = row["trading_status"]
        stamp = row.get("close_available_at") or row.get("available_at")
        if row.get("close") is not None and available_by(stamp, session_cutoff(day)):
            valuation = "observed_close"
        elif (symbol, day) in provisional:
            valuation = "provisional_prior_close"
        elif status == "suspended" and available_by(row.get("available_at"), session_cutoff(day)):
            valuation = "confirmed_suspension"
        else:
            valuation = "unscorable"
            unscorable.append({"symbol": symbol, "date": day})
        execution = execution_ineligibility(
            row, require_band=bool(row.get("execution_price_band_required")), check_availability=True,
        ) or "eligible"
        execution_counts[execution] += 1
        if execution not in ("eligible", "price_band_unverified") or valuation != "observed_close":
            exceptions.append({"symbol": symbol, "date": day, "valuation": valuation, "execution": execution})
    actions = Counter(row["type"] for row in rows["corporate_actions"])
    return {
        "calendar": "verified", "valuation": "blocked" if unscorable or blocked else (
            "provisional" if provisional else "ready"
        ),
        "full_interval_scoring": not (unscorable or blocked or provisional),
        "unscorable": unscorable,
        "exceptions": exceptions, "execution_counts": dict(sorted(execution_counts.items())),
        "corporate_actions": {"events": dict(sorted(actions.items())),
                              "conflicts": sum(row["category"] == "evidence_conflict"
                                               and row["date"] is None for row in quality["observations"])},
    }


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


def _require_supported(requirement: DataRequirement) -> None:
    if (
        requirement.date_axis != "authority" or requirement.market != "cn_etf" or requirement.frequency != "1d"
        or requirement.price_basis != "unadjusted" or "fundamentals" in requirement.data_kinds
    ):
        raise ValueError("ETF history sync supports cn_etf, 1d, unadjusted, without fundamentals.")


def _source_namespace(origin: str, data_kind: str) -> str:
    return digest({"data_kind": data_kind, "provider": origin})


def _plan_record(
    root: Path, requirement: DataRequirement, namespace: str | None = None, *, coverage_only: bool = False,
) -> Path:
    owner = requirement.to_json() if namespace is None else {"requirement": requirement.to_json(), "ledger": namespace}
    category = "coverage_plans" if coverage_only else "plans"
    return root / _STATE / category / f"{digest(owner)}.json"


def _stored_plan(
    path: Path, root: Path, requirement: DataRequirement, namespace: str, data_kind: str, *,
    coverage_only: bool = False,
) -> dict:
    # A targeted receipt must never become the strategy-level plan for another package with the same requirement.
    candidates = (path,) if coverage_only else (path, _plan_record(root, requirement))
    for candidate in candidates:
        if candidate.exists():
            legacy_v1.store_root(root)
            record = json.loads(candidate.read_bytes())
            if (record.get("ledger") == namespace and record.get("manifest", {}).get("data_kind") == data_kind
                    and record.get("requirement") == requirement.to_json()
                    and record.get("coverage_only", False) == coverage_only):
                return record
    return {}


def _ready_link(report: dict, namespace: str) -> dict:
    return {
        **{key: report[key] for key in ("scope", "data_kind", "build_id", "snapshot_id", "dev_snapshot_id")},
        "provider_namespace": namespace,
    }


def _previous_ready(root, requirement, stored, namespace, data_kind, authority_mode):
    existing = stored.get("last_ready")
    prior_report = stored.get("report", {})
    if not existing or "provider_namespace" not in existing:
        if prior_report.get("status") != "ready" or not {
            "scope", "data_kind", "build_id", "snapshot_id", "dev_snapshot_id",
        } <= prior_report.keys():
            return None
        existing = _ready_link(prior_report, namespace)
    if (
        existing.get("scope") != "authority" or existing.get("data_kind") != data_kind
        or existing.get("provider_namespace") != namespace
    ):
        return None
    build, snapshot = read_history_build(root, existing["build_id"])
    if (
        build.get("scope") != "authority" or build.get("data_kind") != data_kind
        or build["requirement"] != requirement.to_json() or build["snapshot_id"] != existing["snapshot_id"]
        or build["authority_mode"] != authority_mode
        or build.get("provider_namespace", namespace) != namespace
        or (prior_report.get("status") == "ready"
            and prior_report.get("dev_snapshot_id") != existing["dev_snapshot_id"])
    ):
        return None
    # Validate the referenced Development identity and provenance as well as
    # the trusted Build. These are operator links, never Discovery inputs.
    from prajna_core.adapters.ml4t_research import ML4TResearchAdapter

    dev_id = existing["dev_snapshot_id"]
    if not isinstance(dev_id, str) or not re.fullmatch(r"[a-f0-9]{64}", dev_id):
        return None
    path = root.parent / "dev_snapshots" / dev_id
    if not (path / "projection.json").is_file():
        return None
    projection = ML4TResearchAdapter(path, expected_id=dev_id).projection
    sessions = tuple(row["date"] for row in snapshot["calendar"])
    if (
        projection.quality_metadata.get("scope") != "development"
        or projection.quality_metadata.get("data_kind") != data_kind
        or projection.dev_calendar != sessions[:len(sessions) * 7 // 10]
    ):
        return None
    return existing


def _coverage_report(root: Path, plan: HistoryPlan, evidence: list, ledger: _Ledger | None) -> dict:
    report = plan.to_json()
    for symbol, days in plan.histories.items():
        observed = _verified_days(root, ledger.chunks(symbol), plan.securities[symbol], symbol) if ledger else set()
        absence = _suspended(evidence, symbol)
        missing = set(days) - observed - absence
        report["symbols"][symbol].update(
            observed=_ranges(days, observed), confirmed_absence=_ranges(days, absence),
            missing=_ranges(days, missing),
        )
    return report


def _archived_plan(
    data_root: Path, requirement: DataRequirement, collected_at: str, *, expected_evidence: set[str] | None = None,
    namespace: str | None = None, data_kind: str | None = None, coverage_only: bool = False,
) -> dict | None:
    root = data_root / "market_data"
    if data_kind is None:
        data_kind = "synthetic" if legacy_v1.provider_test_url() else "real"
    namespace = namespace or _source_namespace(legacy_v1.provider_test_url() or "official", data_kind)
    record_path = _plan_record(root, requirement, namespace, coverage_only=coverage_only)
    saved = _stored_plan(record_path, root, requirement, namespace, data_kind, coverage_only=coverage_only)
    if not saved:
        return None
    root = legacy_v1.store_root(root)
    receipt = saved["report"]
    latest = saved.get("latest_attempt", receipt)
    if expected_evidence is not None and {ref["id"] for ref in saved["evidence"]} != expected_evidence:
        return None
    if "build_id" in receipt:
        build, _ = read_history_build(root, receipt["build_id"])
        if build["requirement"] != requirement.to_json() or receipt["snapshot_id"] != build["snapshot_id"]:
            raise ValueError("Planning receipt does not identify the verified Build.")
    verified = []
    for ref in saved["evidence"]:
        if ref["id"] != legacy_v1.evidence_id({k: v for k, v in ref.items() if k != "id"}):
            raise ValueError("Planning evidence identity differs from its receipt.")
        verified.append(legacy_v1.Evidence(ref, json.loads(read_archived_bytes(root, ref))))
    acquisition_was_partial = bool(receipt.get("source_failures"))
    plan = plan_history(saved["manifest"], saved["securities"], verified, receipt["collected_at"],
                        requested=_requested(requirement), partial=acquisition_was_partial)
    ledger = _Ledger(root, saved["ledger"]) if saved["ledger"] else None
    coverage = _coverage_report(root, plan, verified, ledger)
    for symbol, outcome in coverage["symbols"].items():
        previous = receipt.get("symbols", {}).get(symbol, {})
        for key in ("acquisition", "pending_dates", "problem", "sources", "failed_sources", "missing_dates"):
            if key in previous:
                outcome[key] = previous[key]
        if not plan.histories[symbol] and "query_interval" in previous and ledger is not None:
            # Without an authoritative calendar these are observations, not confirmed coverage.
            window = DateRange(**previous["query_interval"])
            outcome.update(query_interval=window.to_json(), observed_dates=sorted(
                day for day in _verified_days(root, ledger.chunks(symbol), plan.securities[symbol], symbol)
                if window.start <= day <= window.end
            ))
    if latest is not receipt:
        # A blocked refresh can retain the older calendar and verified observations
        # as operator context, but may not borrow its artifact or qualification.
        result = {
            **latest,
            "previous_coverage": {
                "scope": receipt["scope"], "data_kind": data_kind,
                "collected_at": receipt["collected_at"], "common_interval": coverage["common_interval"],
                "symbols": coverage["symbols"],
            },
        }
    else:
        result = {**receipt, **coverage}
    if settled_day(collected_at) > settled_day(latest["collected_at"]):
        result["unverified_since"] = settled_day(latest["collected_at"])
    return {**result, "last_attempt_at": latest["collected_at"], "last_attempt_stage": latest.get("stage")}



def preview_history(
    data_root: Path, requirement: DataRequirement, source: Path | None, *, collected_at: str,
    coverage_only: bool = False,
) -> dict:
    """Read-only: describe archived coverage, unresolved evidence, and the next sync."""
    _require_supported(requirement)
    if source is None:
        archive = _archived_plan(data_root, requirement, collected_at, coverage_only=coverage_only)
        if archive is not None:
            return {**archive, "status": "planned", "last_sync_status": archive["status"],
                    "settled_through": settled_day(collected_at)}
        return {
            "status": "planned", "scope": "authority", "data_kind": None, "collected_at": collected_at,
            "settled_through": settled_day(collected_at), "common_interval": None,
            "symbols": {symbol: {"history": None, "coverage": "unresolved"} for symbol in requirement.universe},
            "blockers": [],
            "next_action": "sync enumerates exchange listings, calendars, halts/actions, Tencent bars and Sina factors",
        }
    manifest, securities = load_supporting_archive(source, requirement)
    evidence = provider_build.inspect_supporting_evidence(source, manifest["evidence"])
    plan = plan_history(manifest, securities, evidence, collected_at, requested=_requested(requirement))
    archive = _archived_plan(data_root, requirement, collected_at, data_kind=plan.data_kind,
                             expected_evidence={item.metadata["id"] for item in evidence}, coverage_only=coverage_only)
    if archive is not None and archive.get("data_kind") == plan.data_kind:
        old = archive.get("symbols", {})
        result = plan.to_json()
        # An explicitly supplied archive sets the target bounds, never
        # promoting a later Build outside those bounds to verified coverage.
        for symbol, bounds in result["symbols"].items():
            if bounds["history"] == old.get(symbol, {}).get("history"):
                bounds.update({k: v for k, v in old.get(symbol, {}).items() if k != "history"})
        blockers = plan.blockers or archive["blockers"]
        result["last_sync_status"] = archive["status"]
        if "source_failures" in archive:
            result["source_failures"] = archive["source_failures"]
    else:
        # With different authority evidence, do not inherit a prior
        # plan's confirmed absences, coverage, or failure verdict.
        result, blockers = _coverage_report(data_root / "market_data", plan, evidence, None), plan.blockers
    return {"status": "blocked" if plan.blockers else "planned", "scope": "authority",
            "data_kind": plan.data_kind, "collected_at": collected_at, **result, "blockers": blockers}


def _requested(requirement: DataRequirement) -> DateRange | None:
    return requirement.history_range if isinstance(requirement.history_range, DateRange) else None


def _fallback_windows(plan, requirement, evidence, previous, collected_at):
    """Find bounded vendor queries, never substitute them for an official calendar."""
    requested = _requested(requirement)
    through = settled_day(collected_at)
    if requested is not None:
        return ({symbol: requested for symbol, days in plan.histories.items() if not days}
                if requested.end <= through else {})
    listings = {}
    for item in evidence:
        if item.metadata["kind"] == "security_profile":
            key = item.metadata["request"]["symbol"]
            listings.setdefault(key, set()).add(item.payload["listing_date"])
    bounds = {}
    for symbol, days in plan.histories.items():
        if days:
            continue
        starts = listings.get(symbol, set())
        prior = (previous or {}).get("symbols", {}).get(symbol, {}).get("history")
        if prior is None:
            prior = (previous or {}).get("previous_coverage", {}).get("symbols", {}).get(symbol, {}).get("history")
        start = min(starts) if len(starts) == 1 else prior["start"] if not starts and prior else None
        if start is not None and start <= through:
            bounds[symbol] = DateRange(start, through)
    return bounds


def sync_history(
    data_root: Path, requirement: DataRequirement, source: Path | None = None, *, collected_at: str | None = None,
    transport: a_stock_data.Transport = legacy_v1.fetch_provider_response, coverage_only: bool = False,
) -> dict:
    """Update trusted data, holding ready snapshots apart from partial acquisition."""
    _require_supported(requirement)
    collected_at = collected_at or datetime.now(UTC).isoformat()
    live = source is None
    fixture_url = legacy_v1.provider_test_url()
    origin = fixture_url or ("official" if transport is legacy_v1.fetch_provider_response else None)
    namespace_origin = origin or "custom-fixture"
    manifest, securities = ({}, {}) if live else load_supporting_archive(source, requirement)
    data_kind = ("synthetic" if fixture_url else "real") if live else manifest["data_kind"]
    if fixture_url and data_kind != "synthetic":
        raise ValueError("Loopback acquisition requires a synthetic supporting archive.")
    if origin is None and data_kind == "real":
        raise ValueError("Real history requires the official provider transport.")
    namespace = _source_namespace(namespace_origin, data_kind)
    with provider_build.provider_build_writer(data_root / "market_data") as writer:
        evidence = []
        path = _plan_record(writer.root, requirement, namespace, coverage_only=coverage_only)
        stored = _stored_plan(path, writer.root, requirement, namespace, data_kind, coverage_only=coverage_only)
        previous = _archived_plan(
            data_root, requirement, collected_at, namespace=namespace, data_kind=data_kind,
            coverage_only=coverage_only,
        ) if stored else None
        last_ready = None if coverage_only else _previous_ready(
            writer.root, requirement, stored, namespace, data_kind, live,
        )

        def report_plan(report: dict) -> dict:
            ready = report["status"] == "ready"
            if not ready and last_ready:
                report = {**report, "previous_ready": last_ready}
            if report["status"] == "blocked" and stored.get("evidence") and (not evidence or authority_issues):
                record = {**stored, "latest_attempt": report}
            else:
                record = {
                    "requirement": requirement.to_json(),
                    "manifest": {"stock_pool": manifest["stock_pool"], "data_kind": manifest["data_kind"]},
                    "securities": securities, "evidence": [item.metadata for item in evidence],
                    "ledger": namespace, "coverage_only": coverage_only, "report": report,
                }
            record["last_ready"] = _ready_link(report, namespace) if ready else last_ready
            legacy_v1.write_text_atomic(path, canonical_json(record) + "\n", mode=0o600)
            return report

        authority_issues = []
        authority_stamp = collected_at
        if live:
            target = _requested(requirement)
            window = target.end if target is not None else settled_day(collected_at)
            if window > settled_day(collected_at):
                raise ValueError("Requested history end exceeds the settled bound.")
            resume_key = digest({"origin": namespace_origin, "requirement": requirement.to_json(), "through": window})
            original_key = namespace
            resume_root = writer.root / _STATE / "authority"
            resume = AuthorityResume(
                resume_root / f"{resume_key}.json", resume_root / "originals" / f"{original_key}.json",
                data_kind=data_kind, archive=writer.archive, archived=writer.archived,
            )
            # Once this exact settled window is complete, preserve the stamp
            # that produced its verified transcript on unchanged reruns.
            authority_stamp = resume.finished_at or collected_at
            def failed(subject, kind, problem):
                authority_issues.append({**_diagnostic(subject, None, "authority_evidence_unverified", problem),
                                         "source_kind": kind})
            with tempfile.TemporaryDirectory(prefix="prajna-etf-authority-") as incoming:
                source = acquire_supporting_archive(
                    requirement, Path(incoming), collected_at=authority_stamp, archive=writer.archive,
                    on_failure=failed, resume=resume,
                )
                manifest, securities = load_supporting_archive(source, requirement)
                evidence = writer.import_evidence(source, manifest["evidence"]) if manifest["evidence"] else []
            if not authority_issues:
                resume.complete(authority_stamp)
        else:
            evidence = writer.import_evidence(source, manifest["evidence"])
        authority_raw = resume.transcript if live else []
        plan = plan_history(manifest, securities, evidence, collected_at, requested=_requested(requirement),
                            partial=live)
        report = {"scope": "authority", "data_kind": plan.data_kind, "collected_at": collected_at, **plan.to_json()}
        ledger = _Ledger(writer.root, namespace)
        windows = _fallback_windows(plan, requirement, evidence, previous, collected_at)
        acquisitions = _acquire(writer, ledger, plan, evidence, collected_at, transport, fallback_windows=windows)
        report.update(_coverage_report(writer.root, plan, evidence, ledger))
        for symbol, outcome in acquisitions.items():
            report["symbols"][symbol].update(outcome)
        for symbol, window in windows.items():
            report["symbols"][symbol].update(
                query_interval=window.to_json(),
                observed_dates=sorted(day for day in _verified_days(
                    writer.root, ledger.chunks(symbol), plan.securities[symbol], symbol,
                ) if window.start <= day <= window.end),
            )
        present = {
            (item.metadata["kind"], item.metadata.get("request", {}).get("symbol") or item.payload.get("symbol"))
            for item in evidence
        }
        report["evidence_quality"] = {
            "calendar": "incomplete" if plan.blockers else "verified",
            "valuation": "not_evaluated", "full_interval_scoring": False,
            "status_coverage": {
                symbol: "observed" if ("trading_status", symbol) in present else "unknown"
                for symbol in plan.histories
            },
            "corporate_actions": {
                "coverage": {symbol: "authority_available" if (
                    ("trading_status", symbol) in present and live
                    or ("dividend_query", symbol) in present
                    or ("dividend_announcement", symbol) in present
                ) else "unverified" for symbol in plan.histories}
            },
        }
        unavailable_halts = frozenset(
            item["symbol"] for item in authority_issues if item["source_kind"] == "trading_halts"
        )
        if authority_issues:
            report["source_failures"] = [
                {**issue, "blocking": issue["source_kind"] != "trading_halts"} for issue in authority_issues
            ]
        if plan.blockers or any(item["source_kind"] != "trading_halts" for item in authority_issues):
            return report_plan({"status": "blocked", **report, "stage": "authority" if authority_issues else "coverage",
                                "blockers": [*authority_issues, *plan.blockers]})
        waiting = {row["acquisition"] for row in report["symbols"].values()} - {"acquired", "reused"}
        if waiting:
            status = "retryable_failure" if "retryable_failure" in waiting else "pending_publication"
            return report_plan({"status": status, **report, "blockers": []})
        if coverage_only:
            return report_plan({"status": "coverage_updated", **report, "blockers": []})
        all_evidence = provider_build.sorted_evidence([*evidence, *_ledger_prices(writer, ledger, plan)])
        factors = {symbol: ledger.factors(symbol) for symbol in plan.histories}
        rows, quality, marks, blockers = _replay(
            plan, all_evidence, factors, live, writer, layered=True, unavailable_halts=unavailable_halts,
        )
        layer = report["evidence_quality"]
        ready_quality = _evidence_quality(plan, rows, quality, marks, blocked=bool(blockers))
        ready_quality["corporate_actions"].update(layer["corporate_actions"])
        layer.update(ready_quality)
        known_blocked = {(item["symbol"], item["date"]) for item in blockers}
        for missing in ready_quality["unscorable"]:
            if (missing["symbol"], missing["date"]) not in known_blocked:
                blockers.append(_diagnostic(missing["symbol"], missing["date"], "unsafe_valuation",
                                            "unsafe_provisional_valuation"))
        report.update(quality=quality, valuation_marks=marks, blockers=blockers)
        if blockers:
            return report_plan({"status": "blocked", **report})
        snapshot = _strategy_snapshot(plan, rows, marks)
        build = {
            "schema_version": 4, "scope": "authority", "requirement": requirement.to_json(), "stock_pool": plan.stock_pool,
            "data_kind": plan.data_kind, "histories": plan.histories, "authority_mode": live,
            "provider_namespace": namespace,
            "evidence": [item.metadata for item in all_evidence], "authority_raw": authority_raw,
            "factors": factors, "rows": rows, "quality": quality, "snapshot_id": digest(snapshot),
        }
        if live:
            build["authority_collected_at"] = authority_stamp
        if unavailable_halts:
            build["unavailable_halts"] = sorted(unavailable_halts)
        build_id = publish_history_build(writer.root, build, snapshot)
        common = plan.common
        development = materialize_dev_projection(
            {
                **{name: snapshot[name] for name in ("calendar", "raw_bars", "corporate_actions", "derived", "valuation_marks")},
                **({"dividend_facts": snapshot["dividend_facts"]} if snapshot["dividend_facts"] else {}),
            },
            dev_snapshots=data_root / "dev_snapshots", build_id=build_id, snapshot_id=build["snapshot_id"],
            history_range=DateRange(common[0], common[-1]), as_of=common[-1], data_kind=plan.data_kind,
        )
        qualification = (
            "valuation_incomplete" if not ready_quality["full_interval_scoring"] else
            "scoring_only" if unavailable_halts else "ready"
        )
        receipt_id = publish_snapshot_receipt(
            writer.root, development.snapshot, data_kind=plan.data_kind, qualification=qualification,
        )
        artifact = {
            "snapshot_receipt_id": receipt_id, "build_id": build_id, "snapshot_id": build["snapshot_id"],
            "dev_snapshot_id": development.projection.dev_snapshot_id,
            "development": _span(development.projection.dev_calendar),
        }
        if qualification == "valuation_incomplete":
            return report_plan({"status": qualification, **report, "exploratory": artifact})
        return report_plan({"status": qualification, **report, **artifact})



def _replay(plan, evidence, factors, live, writer, *, layered=False, unavailable_halts=frozenset()):
    if live:
        rows, quality = replay_actual_etf(
            plan.stock_pool, evidence, data_kind=plan.data_kind, histories=plan.histories,
            unavailable_halts=unavailable_halts, scope_actions=layered,
        )
    else:
        rows, quality = legacy_v1.replay(
            plan.stock_pool, evidence, data_kind=plan.data_kind,
            market_start=min(days[0] for days in plan.histories.values()),
            market_through=max(days[-1] for days in plan.histories.values()),
        )
        bind_prior_close_availability(rows["raw_bars"])
    if layered:
        retain_observed_valuations(rows, quality, evidence)
        for row in rows["raw_bars"]:
            stamp = row.get("close_available_at") or row.get("available_at")
            if row.get("open") is not None and not available_by(stamp, session_cutoff(row["date"])):
                row["execution_blocker"] = "quote_available_after_session"
    observations, counts, marks = grade_quality(plan, rows, quality, layered=layered)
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
    if (re.fullmatch(r"[a-f0-9]{64}", build_id)
            and (source / "observed_history" / "builds" / build_id / "manifest.json").is_file()):
        from prajna_core.data.observed_history import rebuild_observed_history

        return rebuild_observed_history(source, replay_root, build_id)
    build, snapshot = read_history_build(source, build_id)
    pool, histories = build["stock_pool"], build["histories"]
    plan = HistoryPlan(pool, {r["symbol"]: r["exchange"] for r in pool["securities"]},
                       build["data_kind"], histories, [])
    source_reader = provider_build.ProviderBuildWriter(source)
    evidence = [legacy_v1.Evidence(meta, json.loads(source_reader.archived(meta))) for meta in build["evidence"]]
    unavailable_halts = frozenset(build.get("unavailable_halts", ()))
    if build["authority_mode"]:
        fields = dict(build["requirement"])
        if isinstance(fields["history_range"], dict):
            fields["history_range"] = DateRange(**fields["history_range"])
        require = DataRequirement(**fields)
        with tempfile.TemporaryDirectory(prefix="prajna-authority-rebuild-") as scratch:
            directory = Path(scratch)
            replayed = replay_supporting_archive(
                require, directory / "incoming", data_kind=build["data_kind"],
                receipts=build["authority_raw"], archived=source_reader.archived,
                collected_at=build.get("authority_collected_at"), unavailable_halts=unavailable_halts,
            )
            archive, _ = load_supporting_archive(replayed, require)
            rebuilt = provider_build.inspect_supporting_evidence(replayed, archive["evidence"])
        expected = sorted((i for i in evidence if i.metadata["kind"] != "price_archive"), key=lambda i: i.metadata["id"])
        if sorted(rebuilt, key=lambda i: i.metadata["id"]) != expected:
            raise ValueError("Archived original venue responses do not reproduce the authority evidence.")
    rows, quality, marks, blockers = _replay(
        plan, evidence, build["factors"], build["authority_mode"], source_reader, layered=build["schema_version"] >= 4,
        unavailable_halts=unavailable_halts,
    )
    if blockers or rows != build["rows"] or quality != build["quality"] or _strategy_snapshot(plan, rows, marks) != snapshot:
        raise ValueError("Replayed evidence did not reproduce the immutable automatic-history Build.")
    with provider_build.provider_build_writer(replay_root / "market_data") as destination:
        for ref in archive_references(build):
            legacy_v1.archive_raw(destination.root, source_reader.archived(ref), ref["archive_path"])
        rebuilt = publish_history_build(destination.root, build, snapshot)
        report = {"status": "reproduced", "scope": "replay", "data_kind": plan.data_kind,
                  "build_id": rebuilt, "snapshot_id": build["snapshot_id"]}
        replay_receipt = destination.root / _STATE / "replays" / f"{rebuilt}.json"
        legacy_v1.write_text_atomic(replay_receipt, canonical_json(report) + "\n", mode=0o600)
    return report
