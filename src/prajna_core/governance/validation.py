"""Trusted Formal Trailing Validation; no Discovery-facing inputs or outputs."""

import json
import sqlite3
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from fcntl import LOCK_EX, flock
from pathlib import Path
from typing import Any

from prajna_core.adapters import legacy_v1
from prajna_core.adapters.a_share import PrajnaTradeAShareAdapter
from prajna_core.adapters.decision_runtime import DailyHistory, PackageDecision
from prajna_core.adapters.ml4t_research import ML4TResearchAdapter
from prajna_core.contracts import (
    CandidateDigest,
    MonthlyEqualWeightBenchmark,
    ReleaseLifecycleEvent,
    StrategyCodeIdentity,
    StrategyRelease,
    TargetAllocationIntent,
    ValidationReceipt,
)
from prajna_core.contracts.data import CN_MARKETS
from prajna_core.contracts.release import ReleaseLifecycleStatus
from prajna_core.contracts.schema import (
    FrozenJson,
    canonical_json,
    digest,
    frozen_object,
    json_value,
    number,
    sha256_text,
    text,
)
from prajna_core.contracts.validation import ValidationDataKind
from prajna_core.data.development import MaterializedDevelopment
from prajna_core.registry import RestrictedRunner, StrategyPackage

from .evidence import RedactedEvidenceSummary, redact_evidence
from .quota import TrailingReader, ValidationQuotaGate, ValidationReservation, ValidationRound

type TrailingTables = dict[str, list[dict]]
_TABLES = ("calendar", "raw_bars", "corporate_actions", "derived")
_HISTORY_FIELDS = {
    "bars": ("symbol", "open", "high", "low", "close", "volume"),
    "status": ("symbol", "trading_status", "is_st", "limit_up", "limit_down"),
    "corporate_actions": (
        "symbol", "type", "sequence", "cash_per_share", "record_date", "pay_date",
        "ratio", "settlement_basis",
    ),
}


class ValidationExecutionError(ValueError):
    """Invalid or incomplete trusted execution without protected diagnostics."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ValidationPolicy:
    runtime_revision: str
    initial_cash: float
    transaction_cost_bps: float
    stock_pool: Mapping[str, FrozenJson] | None = None
    slippage_bps: float = 0
    valuation_policy_version: str = legacy_v1.STRICT_CLOSE_VALUATION
    trading_cost_policy: Mapping[str, FrozenJson] | None = None

    def __post_init__(self) -> None:
        text(self.runtime_revision, "runtime_revision")
        if number(self.initial_cash, "initial_cash") <= 0 or not all(
            0 <= number(value, "cost bps") < 10_000
            for value in (self.transaction_cost_bps, self.slippage_bps)
        ):
            raise ValueError("Invalid Validation cash or basis-point costs")
        if self.valuation_policy_version not in (
            legacy_v1.STRICT_CLOSE_VALUATION, legacy_v1.CARRY_FORWARD_SUSPENDED_VALUATION,
        ):
            raise ValueError("Unsupported Validation valuation policy")
        if self.stock_pool is not None:
            object.__setattr__(self, "stock_pool", frozen_object(self.stock_pool, "stock_pool"))
        if self.trading_cost_policy is not None:
            policy = legacy_v1.normalize_trading_cost_policy(json_value(
                frozen_object(self.trading_cost_policy, "trading_cost_policy"),
            ))
            object.__setattr__(self, "trading_cost_policy", frozen_object(policy, "trading_cost_policy"))


@dataclass(frozen=True, slots=True, repr=False)
class ValidationResult:
    receipt: ValidationReceipt
    summary: RedactedEvidenceSummary


@dataclass(frozen=True, slots=True)
class BuildTrailingReader:
    """Read only through the gate; verify the pinned export before returning its Trailing slice."""

    data_root: Path

    def read(self, candidate: CandidateDigest) -> TrailingTables:
        snapshot = candidate.data_snapshot
        receipt, payload = legacy_v1.read_full_build(self.data_root, snapshot.build_id)
        if (
            receipt["sha256"] != snapshot.snapshot_id
            or receipt["data_kind"] != candidate.runtime_identity["data_kind"]
            or payload["raw_price_basis"] != "unadjusted"
            or payload["stock_pool"] != json_value(candidate.execution_rules["stock_pool"])
            or tuple(row["date"] for row in payload["calendar"]) != snapshot.trading_calendar
        ):
            raise ValueError("Build does not match the frozen Validation inputs")
        allowed = set(_trailing_sessions(candidate))
        return {name: [row for row in payload[name] if row["date"] in allowed] for name in _TABLES}


class FormalValidation:
    """Trusted store for receipts and their quota ledger, inaccessible to Discovery."""

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        if any((parent / ".git").exists() for parent in (self.path, *self.path.parents)):
            raise ValueError("Formal Validation store must stay outside Git")
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._locks = self.path / "validation_locks"
        self._locks.mkdir(mode=0o700, exist_ok=True)
        self.quota = ValidationQuotaGate(self.path / "validation.sqlite3")
        with closing(self._connect()) as connection, connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS validation_receipts (
                    reservation_id TEXT PRIMARY KEY REFERENCES validation_reservations(reservation_id),
                    receipt_id TEXT UNIQUE NOT NULL,
                    payload BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_releases (
                    release_id TEXT PRIMARY KEY,
                    receipt_id TEXT NOT NULL REFERENCES validation_receipts(receipt_id),
                    admission_id TEXT UNIQUE NOT NULL,
                    payload BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS release_lifecycle (
                    sequence INTEGER PRIMARY KEY,
                    release_id TEXT NOT NULL REFERENCES strategy_releases(release_id),
                    status TEXT NOT NULL CHECK (status IN ('approved_tracking', 'paused', 'retired'))
                );
                CREATE INDEX IF NOT EXISTS release_lifecycle_order
                    ON release_lifecycle(release_id, sequence);
            """)
            for table in ("validation_receipts", "strategy_releases", "release_lifecycle"):
                for event in ("UPDATE", "DELETE"):
                    connection.execute(f"""
                        CREATE TRIGGER IF NOT EXISTS {table}_no_{event.lower()}
                        BEFORE {event} ON {table}
                        BEGIN SELECT RAISE(ABORT, 'Validation records are append-only'); END;
                    """)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.quota.path, timeout=30)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA recursive_triggers = ON")
        return connection

    def freeze_candidate(
        self, package: StrategyPackage, development: MaterializedDevelopment,
        policy: ValidationPolicy, *, parameters: Mapping[str, FrozenJson] | None = None,
        expected_identity: StrategyCodeIdentity | None = None,
    ) -> CandidateDigest:
        """Bind the actual runtime inputs; identity computation executes no plugin code."""
        manifest = package.manifest
        snapshot, projection = development.snapshot, development.projection
        data_kind = projection.quality_metadata.get("data_kind")
        cut = len(snapshot.trading_calendar) * 7 // 10
        if (
            data_kind not in ("synthetic", "real")
            or projection.dev_slice_digest != snapshot.split_descriptor.development_hash
            or projection.dev_calendar != snapshot.trading_calendar[:cut]
        ):
            raise ValueError("Development projection does not match the trusted snapshot")
        if manifest.market not in CN_MARKETS or any(
            requirement.frequency not in ("1d", "daily") or requirement.price_basis != "unadjusted"
            for requirement in manifest.data_requirements
        ):
            raise ValueError("Formal Validation requires daily unadjusted A-share data")
        declared = {symbol for req in manifest.data_requirements for symbol in req.universe}
        benchmark = manifest.benchmark
        benchmark_symbols = (
            set(benchmark.constituents) if isinstance(benchmark, MonthlyEqualWeightBenchmark) else {benchmark}
        )
        pool = json_value(policy.stock_pool)
        lots = _lot_sizes(pool, data_kind, manifest.market)
        if (
            declared != set(lots) or not benchmark_symbols <= declared
            or manifest.execution_policy not in (legacy_v1.ACTUAL_OPEN_RULES, legacy_v1.ACTUAL_OPEN_LOT_RULES)
            or (pool is not None and manifest.execution_policy != legacy_v1.ACTUAL_OPEN_LOT_RULES)
            or (policy.trading_cost_policy is not None and manifest.execution_policy != legacy_v1.ACTUAL_OPEN_LOT_RULES)
            or (manifest.market != "cn_etf" and policy.valuation_policy_version != legacy_v1.STRICT_CLOSE_VALUATION)
        ):
            raise ValueError("Validation execution rules, benchmark and universe do not match")
        if _history_counts(package).keys() - _HISTORY_FIELDS.keys():
            raise ValueError("Unsupported Validation history requirement")
        identity = package.identity(parameters)
        if expected_identity is not None and identity != expected_identity:
            raise ValueError("StrategyCodeIdentity changed; submit the new candidate for Validation")
        execution_rules = {
            "version": manifest.execution_policy, "decision_policy": _decision_policy(package),
            "stock_pool": policy.stock_pool, "symbol_order": tuple(lots), "lot_sizes": lots,
        }
        if isinstance(benchmark, MonthlyEqualWeightBenchmark):
            execution_rules["benchmark"] = benchmark.to_json()
        return CandidateDigest(
            strategy_code_identity=identity, data_snapshot=snapshot, split_identity=snapshot.split_identity,
            runtime_identity={
                "engine": "prajna-core-formal-trailing-v1", "revision": policy.runtime_revision,
                "data_kind": data_kind, "manifest_digest": digest(manifest),
            },
            execution_rules=execution_rules,
            valuation_rules={"version": policy.valuation_policy_version},
            cost_rules={
                "initial_cash": policy.initial_cash, "transaction_cost_bps": policy.transaction_cost_bps,
                "slippage_bps": policy.slippage_bps, "trading_cost_policy": policy.trading_cost_policy,
            },
        )

    def run(
        self, round_: ValidationRound, package: StrategyPackage, development: MaterializedDevelopment,
        policy: ValidationPolicy, reader: TrailingReader[TrailingTables], *,
        parameters: Mapping[str, FrozenJson] | None = None,
        expected_identity: StrategyCodeIdentity | None = None,
        manual_admission_id: str | None = None,
    ) -> ValidationResult:
        if round_.gate.path != self.quota.path:
            raise ValueError("Validation round belongs to another trusted store")
        parameters = frozen_object(parameters, "parameters") if parameters is not None else None
        candidate = self.freeze_candidate(
            package, development, policy, parameters=parameters, expected_identity=expected_identity,
        )
        # Remove this guard only when the basket is actually replayed in both stages (#185).
        if isinstance(package.manifest.benchmark, MonthlyEqualWeightBenchmark):
            raise ValueError("Monthly equal-weight benchmark execution is not available")
        sessions = _trailing_sessions(candidate)
        if len(sessions) < 2:
            raise ValueError("Validation requires at least two Trailing sessions")
        with (self._locks / candidate.identity).open("a") as lock:
            # Process death releases the execution lock, never the durable debit.
            flock(lock, LOCK_EX)
            with closing(self._connect()) as connection:
                cached = connection.execute(
                    """SELECT r.receipt_id, r.payload FROM validation_receipts r
                       JOIN validation_reservations v USING(reservation_id)
                       WHERE v.candidate_digest = ? AND v.split_identity = ?""",
                    (candidate.identity, candidate.split_identity),
                ).fetchone()
            if cached is not None:
                reservation = self.quota.reserve(
                    round_.round_id, candidate, manual_admission_id=manual_admission_id,
                )
                result = _stored_result(*cached)
                if any(
                    getattr(result.receipt, name) != value
                    for name, value in reservation.to_json().items()
                ):
                    raise ValidationExecutionError("Stored Validation receipt has invalid lineage")
                return result
            runner = RestrictedRunner()
            runner.check_available()
            dev = ML4TResearchAdapter(development.path)
            if dev.projection != development.projection:
                raise ValueError("Stored Development projection does not match the candidate")
            warmup = _history(package, candidate, dev, None, sessions[:1])
            read = round_.validate(candidate, reader, manual_admission_id=manual_admission_id)
            decision = PackageDecision(
                package, parameters, expected_identity=candidate.strategy_code_identity, runner=runner,
            )
            try:
                result = _execute(package, candidate, read.reservation, read.payload, dev, warmup, decision)
            except (ArithmeticError, LookupError, RuntimeError, TypeError, ValueError):
                # Native engine exceptions may include protected rows and dates.
                failure = ValidationExecutionError("Trailing execution failed; reservation retained")
            else:
                receipt = result.receipt
                with closing(self._connect()) as connection, connection:
                    connection.execute(
                        "INSERT INTO validation_receipts VALUES (?, ?, ?)",
                        (receipt.reservation_id, receipt.validation_receipt_id,
                         canonical_json(receipt.to_json()).encode("ascii")),
                    )
                return result
            raise failure

    def admit(
        self, candidate: CandidateDigest, *, scope: ValidationDataKind, validation_receipt_id: str,
        admission_record: Mapping[str, FrozenJson],
    ) -> StrategyRelease:
        """Freeze an authenticated operator's approval of exactly the persisted candidate.

        `scope` is the operator's intended release scope; it must equal the receipt's
        governance-assigned scope so synthetic evidence never tracks as a real release.
        """
        if not isinstance(candidate, CandidateDigest):
            raise ValueError("A frozen CandidateDigest is required")
        if scope not in ("synthetic", "real"):
            raise ValueError("Unsupported release scope")
        sha256_text(validation_receipt_id, "validation_receipt_id")
        record = frozen_object(admission_record, "admission_record")
        admission_id = text(record.get("admission_id"), "admission_id")
        text(record.get("approved_by"), "approved_by")
        release = _make_release(candidate.identity, validation_receipt_id, record, scope)
        wire = canonical_json(release.to_json()).encode("ascii")
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            stored = connection.execute(
                "SELECT payload FROM validation_receipts WHERE receipt_id = ?", (validation_receipt_id,),
            ).fetchone()
            if stored is None:
                raise ValueError("Unknown Validation receipt")
            receipt = _stored_result(validation_receipt_id, stored[0]).receipt
            if receipt.candidate_digest != candidate.identity or receipt.split_identity != candidate.split_identity:
                raise ValueError("Candidate does not match the persisted Validation receipt")
            if receipt.verdict != "passed":
                raise ValueError("Human Admission requires a passed Validation receipt")
            if receipt.scope != scope or receipt.data_kind != scope:
                raise ValueError("Release scope does not match the Validation receipt scope")
            existing = connection.execute(
                "SELECT payload FROM strategy_releases WHERE admission_id = ?", (admission_id,),
            ).fetchone()
            if existing is not None:
                if existing[0] != wire:
                    raise ValueError("Human Admission ID is already bound to another release")
                return release
            connection.execute(
                "INSERT INTO strategy_releases VALUES (?, ?, ?, ?)",
                (release.release_id, validation_receipt_id, admission_id, wire),
            )
            connection.execute(
                "INSERT INTO release_lifecycle(release_id, status) VALUES (?, 'approved_tracking')",
                (release.release_id,),
            )
        return release

    def release(self, release_id: str) -> StrategyRelease:
        with closing(self._connect()) as connection:
            stored = connection.execute(
                "SELECT payload FROM strategy_releases WHERE release_id = ?", (release_id,),
            ).fetchone()
        if stored is None:
            raise ValueError("Unknown StrategyRelease")
        try:
            body = json.loads(stored[0])
            release = _make_release(
                body["candidate_digest"], body["validation_receipt_id"], body["admission_record"],
                body["scope"],
            )
            if release.release_id == release_id and canonical_json(release.to_json()).encode("ascii") == stored[0]:
                return release
        except (KeyError, TypeError, ValueError):
            pass
        raise ValidationExecutionError("Invalid stored StrategyRelease")

    def lifecycle(self, release_id: str) -> tuple[ReleaseLifecycleEvent, ...]:
        with closing(self._connect()) as connection:
            events = connection.execute(
                "SELECT status FROM release_lifecycle WHERE release_id = ? ORDER BY sequence",
                (release_id,),
            ).fetchall()
        if not events:
            raise ValueError("Unknown StrategyRelease")
        return tuple(ReleaseLifecycleEvent(release_id=release_id, status=status) for (status,) in events)

    def append_lifecycle(self, release_id: str, status: ReleaseLifecycleStatus) -> ReleaseLifecycleEvent:
        event = ReleaseLifecycleEvent(release_id=release_id, status=status)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                """SELECT status FROM release_lifecycle WHERE release_id = ?
                   ORDER BY sequence DESC LIMIT 1""",
                (release_id,),
            ).fetchone()
            if current is None:
                raise ValueError("Unknown StrategyRelease")
            if current[0] != status:
                if current[0] == "retired":
                    raise ValueError("A retired release cannot change lifecycle status")
                connection.execute(
                    "INSERT INTO release_lifecycle(release_id, status) VALUES (?, ?)",
                    (release_id, status),
                )
        return event


def _make_release(
    candidate: str, receipt_id: str, record: Mapping[str, FrozenJson], scope: ValidationDataKind,
) -> StrategyRelease:
    return StrategyRelease(
        release_id=digest({
            "candidate_digest": candidate, "validation_receipt_id": receipt_id, "admission_record": record,
            "scope": scope, "data_kind": scope,
        }),
        candidate_digest=candidate, validation_receipt_id=receipt_id, admission_record=record,
        scope=scope, data_kind=scope,
    )


def _lot_sizes(pool: Any, data_kind: ValidationDataKind, market: str) -> dict[str, int]:
    if pool is None:
        if market != "cn_etf":
            raise ValueError("A-share stock Validation requires a frozen stock pool")
        return dict.fromkeys(legacy_v1.ETF_SYMBOLS, 100)
    # Synthetic ETF templates can use invented identifiers; real pools use the native codec.
    securities = pool.get("securities") if isinstance(pool, dict) else None
    if data_kind == "synthetic" and isinstance(securities, list) and securities and all(
        isinstance(row, dict) and type(row.get("symbol")) is str
        and row["symbol"].isascii() and row["symbol"].isidentifier() and row["symbol"].isupper()
        for row in securities
    ):
        if (
            market != "cn_etf" or pool.keys() != {"asset_class", "version", "execution_policy", "securities"}
            or pool["asset_class"] != market or pool["execution_policy"] != legacy_v1.ACTUAL_OPEN_LOT_RULES
            or any(
                row.keys() != {"symbol", "exchange", "lot_size"}
                or row["exchange"] not in ("SZSE", "SSE")
                or type(row["lot_size"]) is not int or row["lot_size"] <= 0 for row in securities
            )
        ):
            raise ValueError("Invalid synthetic ETF pool")
        text(pool["version"], "stock pool version")
        lots = {row["symbol"]: row["lot_size"] for row in securities}
        if len(lots) != len(securities):
            raise ValueError("Duplicate synthetic ETF symbol")
        return lots
    lots = legacy_v1.stock_pool_lots(pool)
    if legacy_v1.asset_class(pool) != market:
        raise ValueError("Validation market differs from the frozen stock pool")
    return lots


def _history_counts(package: StrategyPackage) -> dict[str, int]:
    counts = dict(package.manifest.history_requirements)
    if count := package.manifest.warmup_sessions:
        counts["bars"] = max(count, counts.get("bars", 0))
    return counts


def _decision_policy(package: StrategyPackage) -> dict[str, Any]:
    schedule = {
        **(package.manifest.to_json()["schedule_policy"] or {}),
        "version": legacy_v1.AFTER_CLOSE_COMMON_POLICY,
    }
    return {
        **legacy_v1.normalize_decision_policy(schedule),
        "monthly_decision_session": legacy_v1.scheduled_monthly_session(schedule),
    }


def _trailing_sessions(candidate: CandidateDigest) -> tuple[str, ...]:
    snapshot = candidate.data_snapshot
    return tuple(day for day in snapshot.trading_calendar if day >= snapshot.split_descriptor.trailing.start)


def _history(
    package: StrategyPackage, candidate: CandidateDigest, dev: ML4TResearchAdapter,
    trailing: TrailingTables | None, signal_sessions: Sequence[str],
) -> DailyHistory:
    counts = _history_counts(package)
    statuses = {(row["date"], row["symbol"]): row for row in dev.tables["trading_status"]}
    bars = [
        dict(row, **{name: status.get(name) for name in (
            "trading_status", "close_available_at", "status_available_at",
        )})
        for row in dev.tables["bars"]
        if (status := statuses.get((row["date"], row["symbol"]))) is not None
    ]
    tables = {
        "bars": bars,
        "status": dev.tables["trading_status"],
        "corporate_actions": dev.tables["corporate_actions"],
    }
    if trailing is not None:
        tables["bars"] = [*bars, *trailing["raw_bars"]]
        tables["status"] = [*tables["status"], *trailing["raw_bars"]]
        tables["corporate_actions"] = [*tables["corporate_actions"], *trailing["corporate_actions"]]
    universe = {symbol for req in package.manifest.data_requirements for symbol in req.universe}
    # Look up a bounded window in reverse order. A valid common bar never includes a halt carry mark.
    indexed: dict[str, dict[str, list[dict]]] = {}
    for name in counts:
        indexed[name] = {}
        for row in tables[name]:
            if row["symbol"] in universe:
                indexed[name].setdefault(row["date"], []).append(row)
    history = {}
    policy = _decision_policy(package)
    calendar = candidate.data_snapshot.trading_calendar
    for signal_day in signal_sessions:
        cutoff = legacy_v1.decision_cutoff(signal_day, policy)
        prior_index = bisect_left(calendar, signal_day) - 1
        windows = {}
        for name, count in counts.items():
            window = []
            for index in range(prior_index, -1, -1):
                day = calendar[index]
                rows = indexed[name].get(day, [])
                visible = [
                    row for row in rows if legacy_v1.instant_by(row["available_at"], cutoff)
                    and all(
                        row.get(key) is None or legacy_v1.instant_by(row[key], cutoff)
                        for key in ("close_available_at", "status_available_at")
                    )
                ]
                if name == "bars":
                    visible = [
                        row for row in visible if row.get("trading_status") in ("trading", "partial_halt")
                        and legacy_v1.valid_price(row.get("close"))
                        and not any(row.get(key) for key in ("open_conflict", "close_conflict", "status_conflict"))
                    ]
                if name != "corporate_actions" and (
                    len(visible) != len(universe) or {row["symbol"] for row in visible} != universe
                ):
                    continue
                window.append({"session": day, "rows": [
                    {key: row[key] for key in _HISTORY_FIELDS[name] if key in row}
                    for row in sorted(visible, key=lambda row: (row["symbol"], row.get("sequence", 0)))
                ]})
                if len(window) == count:
                    break
            if len(window) < count:
                raise ValueError("Insufficient authorized Validation warmup")
            windows[name] = tuple(reversed(window))
        history[signal_day] = windows
    return history


def _execute(
    package: StrategyPackage, candidate: CandidateDigest, reservation: ValidationReservation,
    payload: TrailingTables, dev: ML4TResearchAdapter, warmup: DailyHistory, decision: PackageDecision,
) -> ValidationResult:
    snapshot = candidate.data_snapshot
    split = snapshot.split_descriptor
    sessions = _trailing_sessions(candidate)
    if (
        payload.keys() != set(_TABLES) or digest(payload) != split.trailing_hash
        or tuple(row["date"] for row in payload["calendar"]) != sessions
        or any(row["date"] not in sessions for rows in payload.values() for row in rows)
    ):
        raise ValueError("Trailing rows do not match the frozen split")
    universe = {symbol for req in package.manifest.data_requirements for symbol in req.universe}
    if any(row["symbol"] not in universe for name in _TABLES[1:] for row in payload[name]):
        raise ValueError("Trailing rows do not match the frozen universe")
    history = {**warmup, **_history(package, candidate, dev, payload, sessions[1:-1])}
    data_kind = candidate.runtime_identity["data_kind"]
    options = {
        "partition_name": "trailing", "data_kind": data_kind,
        "execution_rule_version": candidate.execution_rules["version"],
        "valuation_policy_version": candidate.valuation_rules["version"],
        "decision_policy": json_value(candidate.execution_rules["decision_policy"]),
        "stock_pool": json_value(candidate.execution_rules["stock_pool"]),
        "symbol_order": candidate.execution_rules["symbol_order"],
        "lot_sizes": candidate.execution_rules["lot_sizes"],
        "prior_history": (list(dev.projection.dev_calendar), []),
        "schema_version": 3 if data_kind == "real" else None,
        **{key: json_value(value) for key, value in candidate.cost_rules.items()},
    }

    def benchmark(_context, submitted, *, history):
        weights = None if submitted else {package.manifest.benchmark: 1.0}
        return TargetAllocationIntent(weights=weights), True

    strategy = PrajnaTradeAShareAdapter(decision).run(
        payload, snapshot.snapshot_id, split.trailing_hash, history_by_session=history, **options,
    )
    baseline = PrajnaTradeAShareAdapter(benchmark).run(
        payload, snapshot.snapshot_id, split.trailing_hash, **options,
    )
    for replay in (strategy, baseline):
        if tuple(row["date"] for row in replay.receipt["equity_curve"]) != sessions:
            raise ValueError("Native execution did not score exactly the Trailing sessions")
    metrics = strategy.receipt["metrics"]
    reference = baseline.receipt["metrics"]
    no_trade = {
        (row["date"], row["symbol"]) for row in payload["raw_bars"]
        if legacy_v1.classify_no_trade_for_valuation(
            row, legacy_v1.decision_cutoff(row["date"], options["decision_policy"]),
            data_kind=data_kind, schema_version=options["schema_version"],
        )[0]
    }
    flags = []
    if (
        not strategy.decisions or not baseline.decisions
        or any(
            kind not in ("raw_bars", "derived") or (gap["date"], gap["symbol"]) not in no_trade
            for replay in (strategy, baseline)
            for kind, gaps in replay.receipt["gaps"].items() for gap in gaps
        )
        or metrics["signal_gaps"] or reference["signal_gaps"]
    ):
        flags.append("data_gap")
    if any(
        _incomplete_attempt(attempt)
        for replay in (strategy, baseline) for attempt in replay.receipt["order_attempts"]
    ):
        flags.append("low_fill_completion")
    verdict = "insufficient_evidence" if "data_gap" in flags else "failed" if flags else "passed"
    excess = {
        "excess_return": metrics["total_return"] - reference["total_return"],
        "excess_max_drawdown": metrics["max_drawdown"] - reference["max_drawdown"],
        "cost_drag": (
            metrics["fees_paid"] + metrics["slippage_paid"]
            - reference["fees_paid"] - reference["slippage_paid"]
        ) / options["initial_cash"],
    }
    receipt = ValidationReceipt(
        candidate_digest=reservation.candidate_digest, split_identity=reservation.split_identity,
        reservation_id=reservation.reservation_id, direction_id=reservation.direction_id,
        manual_admission_id=reservation.manual_admission_id,
        scope=data_kind, data_kind=data_kind, scoring_sessions=sessions,
        warmup_sessions={
            name: tuple(row["session"] for row in rows) for name, rows in warmup[sessions[0]].items()
        },
        metrics={
            "strategy_return": metrics["total_return"], "benchmark_return": reference["total_return"],
            **excess,
        },
        verdict=verdict, failure_codes=(*flags, *diagnostic_failure_codes(excess)), applicability_tags=(package.manifest.market, "1d"),
    )
    return _result(receipt)


def diagnostic_failure_codes(metrics: Mapping[str, float]) -> tuple[str, ...]:
    """Non-blocking E3 diagnostics from candidate-minus-benchmark metrics.

    No admission thresholds are defined, so these never change the verdict:
    `excess_drawdown` when the candidate's drawdown is worse than the benchmark's,
    `cost_drag` when extra costs consume an otherwise positive gross excess return.
    """
    codes = []
    if metrics["excess_max_drawdown"] < 0:
        codes.append("excess_drawdown")
    cost = metrics["cost_drag"]
    if cost > 0 and metrics["excess_return"] <= 0 < metrics["excess_return"] + cost:
        codes.append("cost_drag")
    return tuple(codes)


def _incomplete_attempt(attempt: Mapping[str, Any]) -> bool:
    if attempt["status"] == "filled":
        return False
    lots = attempt.get("lot_orders")
    return not lots or any(
        lot["status"] in {"unfilled", "partially_filled"}
        and (lot.get("reason") or lot.get("remainder_reason")) != "lot_rounding_residual"
        for lot in lots
    )


def _result(receipt: ValidationReceipt) -> ValidationResult:
    summary = redact_evidence({
        "evidence_level": "E3", "data_kind": receipt.data_kind, "verdict": receipt.verdict,
        "metric_buckets": {
            "excess_return": receipt.metrics["excess_return"],
            "max_drawdown": receipt.metrics["excess_max_drawdown"],
            "cost_drag": receipt.metrics["cost_drag"],
        },
        "failure_codes": receipt.failure_codes, "applicability_tags": receipt.applicability_tags,
    }, scope=receipt.scope)
    return ValidationResult(receipt, summary)


def _stored_result(receipt_id: str, payload: bytes) -> ValidationResult:
    try:
        body = json.loads(payload)
        recorded_id = body.pop("validation_receipt_id")
        receipt = ValidationReceipt(**body)
        if recorded_id == receipt.validation_receipt_id == receipt_id:
            return _result(receipt)
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    raise ValidationExecutionError("Invalid stored Validation receipt")
