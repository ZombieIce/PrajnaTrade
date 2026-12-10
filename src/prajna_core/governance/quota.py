"""Trusted, persistent Validation reservations committed before any Trailing read."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from prajna_core.contracts import CandidateDigest, DataSnapshot
from prajna_core.contracts.schema import JsonContract, digest, text


class QuotaExceeded(ValueError):
    """Automatic Validation requires explicit human manual admission."""


class TrailingReadError(ValueError):
    """A reserved read failed; raw reader diagnostics remain trusted-only."""


class TrailingReader[T](Protocol):
    def read(self, candidate: CandidateDigest) -> T: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ValidationReservation(JsonContract):
    reservation_id: str
    candidate_digest: str
    split_identity: str
    direction_id: str
    manual_admission_id: str | None


@dataclass(frozen=True, slots=True, repr=False)
class ValidationRead[T]:
    reservation: ValidationReservation
    payload: T


@dataclass(frozen=True, slots=True)
class ValidationRound:
    round_id: str
    direction_id: str
    gate: "ValidationQuotaGate" = field(repr=False)

    def validate[T](
        self, candidate: CandidateDigest, reader: TrailingReader[T], *,
        manual_admission_id: str | None = None,
    ) -> ValidationRead[T]:
        reservation = self.gate.reserve(
            self.round_id, candidate, manual_admission_id=manual_admission_id,
        )
        try:
            payload = reader.read(candidate)
        except Exception:
            # Reader errors can embed rows. Do not retain even an implicit exception chain.
            failure = TrailingReadError("Trailing read failed; reservation retained")
        else:
            return ValidationRead(reservation, payload)
        raise failure


class ValidationQuotaGate:
    """Operator-only API; the DB and round-open inputs must be inaccessible to agents.

    No manifest or strategy identifier supplies direction or allowance. A manual
    admission bypasses the allowance only through a record the operator created
    with `record_manual_admission`, bound to one candidate and direction.
    Reservations are durable even when execution fails; runner receipt recovery
    (not this gate) decides whether a reserved candidate needs another read.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path).resolve()
        with closing(self._connect()) as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS validation_rounds (
                    round_id TEXT PRIMARY KEY,
                    direction_id TEXT NOT NULL,
                    automatic_limit INTEGER NOT NULL CHECK (automatic_limit > 0),
                    snapshot_digest TEXT NOT NULL,
                    split_identity TEXT NOT NULL,
                    trailing_sessions TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS validation_reservations (
                    candidate_digest TEXT NOT NULL,
                    split_identity TEXT NOT NULL,
                    reservation_id TEXT NOT NULL UNIQUE,
                    round_id TEXT NOT NULL REFERENCES validation_rounds(round_id),
                    direction_id TEXT NOT NULL,
                    manual_admission_id TEXT,
                    PRIMARY KEY (candidate_digest, split_identity)
                );
                CREATE INDEX IF NOT EXISTS reservations_direction
                    ON validation_reservations(direction_id);
                CREATE TABLE IF NOT EXISTS manual_admissions (
                    manual_admission_id TEXT PRIMARY KEY,
                    candidate_digest TEXT NOT NULL,
                    direction_id TEXT NOT NULL,
                    approved_by TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS reservations_single_manual_admission
                    ON validation_reservations(manual_admission_id)
                    WHERE manual_admission_id IS NOT NULL;
                CREATE TRIGGER IF NOT EXISTS manual_admissions_no_update
                    BEFORE UPDATE ON manual_admissions
                    BEGIN SELECT RAISE(ABORT, 'Manual admissions are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS manual_admissions_no_delete
                    BEFORE DELETE ON manual_admissions
                    BEGIN SELECT RAISE(ABORT, 'Manual admissions are append-only'); END;
            """)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def open_round(
        self, *, direction_key: str, auto_validation_limit: int, data_snapshot: DataSnapshot,
    ) -> ValidationRound:
        text(direction_key, "direction_key")
        if type(auto_validation_limit) is not int or auto_validation_limit < 1:
            raise ValueError("auto_validation_limit must be an explicit positive integer")
        if not isinstance(data_snapshot, DataSnapshot):
            raise ValueError("A trusted DataSnapshot is required")
        direction_id = digest({"direction_key": direction_key.strip()})
        round_id = uuid4().hex
        trailing = tuple(
            day for day in data_snapshot.trading_calendar
            if day >= data_snapshot.split_descriptor.trailing.start
        )
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO validation_rounds VALUES (?, ?, ?, ?, ?, ?)",
                (
                    round_id, direction_id, auto_validation_limit, digest(data_snapshot),
                    data_snapshot.split_identity, json.dumps(trailing),
                ),
            )
        return ValidationRound(round_id, direction_id, self)

    def record_manual_admission(
        self, *, direction_key: str, candidate: CandidateDigest, approved_by: str,
    ) -> str:
        """Record an authenticated human approval for one candidate in one direction.

        Operator-only: the caller authenticates `approved_by`. The returned opaque ID
        can bypass the automatic allowance for exactly one reservation.
        """
        text(direction_key, "direction_key")
        text(approved_by, "approved_by")
        if not isinstance(candidate, CandidateDigest):
            raise ValueError("A frozen CandidateDigest is required")
        admission_id = uuid4().hex
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO manual_admissions VALUES (?, ?, ?, ?)",
                (admission_id, candidate.identity, digest({"direction_key": direction_key.strip()}), approved_by),
            )
        return admission_id

    def reserve(
        self, round_id: str, candidate: CandidateDigest, *,
        manual_admission_id: str | None = None,
    ) -> ValidationReservation:
        """Atomically reserve a frozen candidate; never release a committed debit."""
        if not isinstance(candidate, CandidateDigest):
            raise ValueError("A frozen CandidateDigest is required")
        if manual_admission_id is not None:
            text(manual_admission_id, "manual_admission_id")
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            opened = connection.execute(
                "SELECT * FROM validation_rounds WHERE round_id = ?", (round_id,),
            ).fetchone()
            if opened is None or opened["snapshot_digest"] != digest(candidate.data_snapshot):
                raise ValueError("Candidate does not match the trusted round snapshot")
            existing = connection.execute(
                """SELECT * FROM validation_reservations
                   WHERE candidate_digest = ? AND split_identity = ?""",
                (candidate.identity, candidate.split_identity),
            ).fetchone()
            if existing is not None:
                if existing["direction_id"] != opened["direction_id"]:
                    raise ValueError("Reservation belongs to another direction")
                return ValidationReservation(
                    reservation_id=existing["reservation_id"],
                    candidate_digest=candidate.identity, split_identity=candidate.split_identity,
                    direction_id=opened["direction_id"],
                    manual_admission_id=existing["manual_admission_id"],
                )
            if manual_admission_id is None:
                self._check_quota(connection, opened)
            elif connection.execute(
                """SELECT 1 FROM manual_admissions a
                   WHERE a.manual_admission_id = ? AND a.candidate_digest = ? AND a.direction_id = ?
                   AND NOT EXISTS (
                       SELECT 1 FROM validation_reservations v
                       WHERE v.manual_admission_id = a.manual_admission_id
                   )""",
                (manual_admission_id, candidate.identity, opened["direction_id"]),
            ).fetchone() is None:
                raise QuotaExceeded("No unused manual admission is recorded for this candidate and direction")
            reservation = ValidationReservation(
                reservation_id=digest({
                    "candidate_digest": candidate.identity, "split_identity": candidate.split_identity,
                }),
                candidate_digest=candidate.identity, split_identity=candidate.split_identity,
                direction_id=opened["direction_id"], manual_admission_id=manual_admission_id,
            )
            connection.execute(
                "INSERT INTO validation_reservations VALUES (?, ?, ?, ?, ?, ?)",
                (
                    candidate.identity, candidate.split_identity, reservation.reservation_id,
                    round_id, opened["direction_id"], manual_admission_id,
                ),
            )
            return reservation

    def _check_quota(self, connection: sqlite3.Connection, opened: sqlite3.Row) -> None:
        debits = connection.execute(
            """SELECT r.trailing_sessions, r.automatic_limit
               FROM validation_reservations v
               JOIN validation_rounds r ON r.round_id = v.round_id
               WHERE v.direction_id = ? AND v.manual_admission_id IS NULL""",
            (opened["direction_id"],),
        ).fetchall()
        sessions = set(json.loads(opened["trailing_sessions"]))
        prior = [(set(json.loads(row["trailing_sessions"])), row["automatic_limit"]) for row in debits]
        # A shifted round must not bypass an exhausted historical interval's budget.
        budgets = [(sessions, opened["automatic_limit"])] + [
            (interval, limit) for interval, limit in prior if interval & sessions
        ]
        if any(
            sum(bool(interval & used) for used, _ in prior) >= limit
            for interval, limit in budgets
        ):
            raise QuotaExceeded("Automatic Validation quota exhausted; manual admission required")
