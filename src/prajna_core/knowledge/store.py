"""Authorized single-host intake; SQLite is canonical, cards and Recall are derived."""

import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from prajna_core.contracts.schema import canonical_json
from prajna_core.governance import RedactedEvidenceSummary, redact_evidence
from prajna_core.knowledge.models import (
    ArtifactRef,
    ExperimentResult,
    KnowledgeError,
    ResearchFinding,
    ResearchHypothesis,
    choice,
    identifier,
    partition,
)

type DevRecord = ResearchHypothesis | ExperimentResult | ResearchFinding


def atomic_file(path: Path, content: str) -> None:
    """A complete fsynced file replaces the old projection, never an in-place edit."""
    try:
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".intake-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
                os.fchmod(stream.fileno(), 0o444)
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(temporary).unlink(missing_ok=True)
    except OSError:
        raise KnowledgeError("unavailable") from None


@dataclass(frozen=True, slots=True, kw_only=True)
class IntakeGrant:
    """Trusted startup configuration, never accepted from an agent proposal."""

    token: str = field(repr=False)
    role: str
    scope: str
    data_kind: str
    strategy_id: str

    def __post_init__(self) -> None:
        choice(self.role, ("dev_intake", "trusted_redaction"))
        partition(self.scope, self.data_kind)
        identifier(self.strategy_id)
        if type(self.token) is not str or not self.token:
            raise KnowledgeError("invalid_authorization")


class KnowledgeIntake:
    """Provision only in the trusted identity; grants authenticate narrow source capabilities."""

    def __init__(self, data_root: Path, *, grants: Mapping[str, IntakeGrant]) -> None:
        self.root = Path(data_root).resolve()
        if any((parent / ".git").exists() for parent in (self.root, *self.root.parents)):
            raise KnowledgeError("external_storage_required")
        if not grants or any(type(grant) is not IntakeGrant for grant in grants.values()):
            raise KnowledgeError("invalid_authorization")
        for source in grants:
            identifier(source)
        self.grants = dict(grants)
        self.store = self.root / "knowledge" / "store"
        self.published = self.root / "knowledge" / "published"
        self.cards = self.store / "cards"
        self.database = self.store / "index.sqlite3"
        for path in (self.store, self.cards, self.published, self.database):
            if path.resolve() != path:
                raise KnowledgeError("external_storage_required")
        for directory in (self.store, self.cards, self.published):
            directory.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS records (
                    seq INTEGER PRIMARY KEY,
                    kind TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    scope TEXT NOT NULL,
                    data_kind TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    slot TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    origin TEXT NOT NULL CHECK(origin = 'discovery_intake'),
                    payload TEXT NOT NULL,
                    artifact TEXT NOT NULL,
                    UNIQUE(kind, record_id, scope, data_kind, revision),
                    UNIQUE(source_id, slot)
                );
                CREATE TRIGGER IF NOT EXISTS records_no_update BEFORE UPDATE ON records
                BEGIN SELECT RAISE(ABORT, 'append_only'); END;
                CREATE TRIGGER IF NOT EXISTS records_no_delete BEFORE DELETE ON records
                BEGIN SELECT RAISE(ABORT, 'append_only'); END;
                CREATE TRIGGER IF NOT EXISTS records_no_replace BEFORE INSERT ON records
                WHEN EXISTS (
                    SELECT 1 FROM records WHERE seq=NEW.seq
                    OR (kind=NEW.kind AND record_id=NEW.record_id AND scope=NEW.scope
                        AND data_kind=NEW.data_kind AND revision=NEW.revision)
                    OR (source_id=NEW.source_id AND slot=NEW.slot)
                ) BEGIN SELECT RAISE(ABORT, 'append_only'); END;
                CREATE TABLE IF NOT EXISTS summaries (
                    seq INTEGER PRIMARY KEY,
                    summary_id TEXT NOT NULL UNIQUE,
                    scope TEXT NOT NULL,
                    data_kind TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    slot TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    origin TEXT NOT NULL CHECK(origin = 'trusted_redaction'),
                    payload TEXT NOT NULL,
                    UNIQUE(source_id, slot)
                );
                CREATE TRIGGER IF NOT EXISTS summaries_no_update BEFORE UPDATE ON summaries
                BEGIN SELECT RAISE(ABORT, 'append_only'); END;
                CREATE TRIGGER IF NOT EXISTS summaries_no_delete BEFORE DELETE ON summaries
                BEGIN SELECT RAISE(ABORT, 'append_only'); END;
                CREATE TRIGGER IF NOT EXISTS summaries_no_replace BEFORE INSERT ON summaries
                WHEN EXISTS (
                    SELECT 1 FROM summaries WHERE seq=NEW.seq OR summary_id=NEW.summary_id
                    OR (source_id=NEW.source_id AND slot=NEW.slot)
                ) BEGIN SELECT RAISE(ABORT, 'append_only'); END;
            """)

    @contextmanager
    def _connect(self):
        try:
            db = sqlite3.connect(self.database, timeout=30, isolation_level=None)
            try:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                with db:
                    yield db
            finally:
                db.close()
        except sqlite3.Error:
            raise KnowledgeError("unavailable") from None

    def _authorize(self, source_id: str, token: str, role: str) -> IntakeGrant:
        grant = self.grants.get(source_id) if type(source_id) is str else None
        if (
            grant is None or grant.role != role or type(token) is not str
            or not hmac.compare_digest(grant.token.encode(), token.encode())
        ):
            raise KnowledgeError("not_authorized")
        return grant

    def _verify_artifact(self, ref: ArtifactRef, strategy_id: str) -> None:
        if type(ref) is not ArtifactRef:
            raise KnowledgeError("invalid_artifact")
        runs = self.root / "research_runs"
        strategy = runs / strategy_id
        run = strategy / ref.run_id
        path = run / ref.relative_path
        if (
            runs.resolve() != runs or strategy.resolve() != strategy or run.resolve() != run
            or not path.resolve().is_relative_to(run)
        ):
            raise KnowledgeError("invalid_artifact")
        try:
            # Discovery owns these directories. Open every component relative to
            # a pinned descriptor so a symlink swap cannot escape after resolve().
            with ExitStack() as stack:
                directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, directory)
                parts = path.relative_to(self.root).parts
                for part in parts[:-1]:
                    directory = os.open(
                        part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory,
                    )
                    stack.callback(os.close, directory)
                file = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
                with os.fdopen(file, "rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError:
            raise KnowledgeError("invalid_artifact") from None
        if actual != ref.content_digest:
            raise KnowledgeError("digest_mismatch")

    def submit(
        self, record: DevRecord, *, artifact_ref: ArtifactRef,
        source_id: str, token: str, slot: str,
    ) -> str:
        grant = self._authorize(source_id, token, "dev_intake")
        identifier(slot)
        if type(record) not in (ResearchHypothesis, ExperimentResult, ResearchFinding):
            raise KnowledgeError("invalid_record")
        if (record.scope, record.data_kind, record.strategy_id) != (
            grant.scope, grant.data_kind, grant.strategy_id,
        ):
            raise KnowledgeError("not_authorized")
        self._verify_artifact(artifact_ref, record.strategy_id)
        if type(record) is ResearchHypothesis:
            kind, record_id, revision = "hypothesis", record.hypothesis_id, record.revision
        elif type(record) is ExperimentResult:
            kind, record_id, revision = "experiment", record.experiment_id, 1
        else:
            kind, record_id, revision = "finding", record.finding_id, record.revision
        payload = canonical_json(record.to_json())
        artifact = canonical_json(artifact_ref.to_json())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            retry = db.execute(
                "SELECT payload, artifact FROM records WHERE source_id=? AND slot=?",
                (source_id, slot),
            ).fetchone()
            if retry:
                if (retry["payload"], retry["artifact"]) != (payload, artifact):
                    raise KnowledgeError("conflicting_retry")
            else:
                previous = db.execute(
                    """SELECT payload, revision FROM records
                       WHERE kind=? AND record_id=? AND scope=? AND data_kind=?
                       ORDER BY revision DESC LIMIT 1""",
                    (kind, record_id, record.scope, record.data_kind),
                ).fetchone()
                if (previous["revision"] if previous else 0) != revision - 1:
                    raise KnowledgeError("stale_revision")
                if type(record) is ResearchHypothesis:
                    if previous:
                        old = json.loads(previous["payload"])
                        current = record.to_json()
                        if any(old[key] != current[key] for key in (
                            "economic_mechanism", "kill_criteria", "strategy_id",
                            "derived_from_hypothesis_id", "derived_from_revision",
                        )):
                            raise KnowledgeError("new_hypothesis_required")
                    if record.derived_from_hypothesis_id:
                        self._hypothesis(
                            db, record.derived_from_hypothesis_id,
                            record.derived_from_revision, grant,
                        )
                elif type(record) is ExperimentResult:
                    self._hypothesis(db, record.hypothesis_id, record.hypothesis_revision, grant)
                if type(record) is ResearchFinding:
                    self._validate_finding(db, record, previous, grant)
                db.execute(
                    """INSERT INTO records
                       (kind,record_id,revision,scope,data_kind,strategy_id,source_id,slot,
                        recorded_at,origin,payload,artifact) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (kind, record_id, revision, record.scope, record.data_kind,
                     record.strategy_id, source_id, slot, datetime.now(UTC).isoformat(),
                     "discovery_intake", payload, artifact),
                )
            db.commit()
        # Reacquire the writer lock and derive from the newest committed state. A retry
        # repairs a crash after append, without another canonical record.
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._publish(db, record.scope, record.data_kind)
            db.commit()
        return record_id

    def _hypothesis(
        self, db: sqlite3.Connection, hypothesis_id: str, revision: int, grant: IntakeGrant,
    ) -> dict:
        row = db.execute(
            """SELECT payload FROM records WHERE kind='hypothesis' AND record_id=?
               AND revision=? AND scope=? AND data_kind=? AND strategy_id=?""",
            (hypothesis_id, revision, grant.scope, grant.data_kind, grant.strategy_id),
        ).fetchone()
        if row is None:
            raise KnowledgeError("invalid_reference")
        return json.loads(row["payload"])

    def submit_summary(
        self, summary: RedactedEvidenceSummary, *, source_id: str, token: str, slot: str,
    ) -> str:
        """Only authenticated orchestrators can submit; this path never calls the publisher."""
        grant = self._authorize(source_id, token, "trusted_redaction")
        identifier(slot)
        if type(summary) is not RedactedEvidenceSummary:
            raise KnowledgeError("invalid_record")
        wire = summary.to_json()
        try:
            redact_evidence(
                {key: value for key, value in wire.items() if key != "scope"},
                scope=summary.scope,
            )
        except ValueError:
            raise KnowledgeError("invalid_record") from None
        if (summary.scope, summary.data_kind) != (grant.scope, grant.data_kind):
            raise KnowledgeError("not_authorized")
        payload = canonical_json(wire)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            retry = db.execute(
                """SELECT summary_id,payload,strategy_id FROM summaries
                   WHERE source_id=? AND slot=?""",
                (source_id, slot),
            ).fetchone()
            if retry:
                if retry["payload"] != payload or retry["strategy_id"] != grant.strategy_id:
                    raise KnowledgeError("conflicting_retry")
                summary_id = retry["summary_id"]
            else:
                summary_id = "summary_" + uuid4().hex
                db.execute(
                    """INSERT INTO summaries
                       (summary_id,scope,data_kind,strategy_id,source_id,slot,recorded_at,origin,
                        payload) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (summary_id, grant.scope, grant.data_kind, grant.strategy_id, source_id,
                     slot, datetime.now(UTC).isoformat(), "trusted_redaction", payload),
                )
            db.commit()
        atomic_file(
            self.cards / f"{summary_id}.md",
            "# Human retrospective only\n\nNot published to Discovery Recall.\n\n"
            "```json\n" + json.dumps(wire, sort_keys=True, indent=2) + "\n```\n",
        )
        return summary_id

    def review_summaries(self, *, source_id: str, token: str) -> list[dict]:
        """Trusted human-review surface, never mounted or exposed as a Discovery tool."""
        grant = self._authorize(source_id, token, "trusted_redaction")
        with self._connect() as db:
            rows = db.execute(
                """SELECT summary_id,payload FROM summaries WHERE scope=? AND data_kind=?
                   AND strategy_id=? ORDER BY seq DESC""",
                (grant.scope, grant.data_kind, grant.strategy_id),
            ).fetchall()
        return [{"summary_id": row["summary_id"], "summary": json.loads(row["payload"])}
                for row in rows]

    def _validate_finding(
        self, db: sqlite3.Connection, record: ResearchFinding,
        previous: sqlite3.Row | None, grant: IntakeGrant,
    ) -> None:
        hypothesis = self._hypothesis(
            db, record.hypothesis_id, record.hypothesis_revision, grant,
        )
        applicable = hypothesis["applicability"]
        if (
            any(record.applicability[key] != applicable[key] for key in (
                "market", "universe_class", "horizon_band",
            ))
            or (
                applicable["regime_codes"]
                and (
                    not record.applicability["regime_codes"]
                    or not set(record.applicability["regime_codes"]) <= set(applicable["regime_codes"])
                )
            )
        ):
            raise KnowledgeError("invalid_reference")
        if previous:
            old = json.loads(previous["payload"])
            if (
                old["strategy_id"] != record.strategy_id
                or old["hypothesis_id"] != record.hypothesis_id
                or old["hypothesis_revision"] != record.hypothesis_revision
                or not {canonical_json(ref) for ref in old["evidence"]} <= {
                    canonical_json(ref.to_json()) for ref in record.evidence
                }
            ):
                raise KnowledgeError("invalid_reference")
        levels = []
        relations = set()
        for ref in record.evidence:
            if ref.source_kind == "hypothesis_revision":
                if (
                    ref.source_id != record.hypothesis_id
                    or ref.revision != record.hypothesis_revision
                    or ref.relation != "context"
                ):
                    raise KnowledgeError("invalid_reference")
                continue
            row = db.execute(
                """SELECT payload FROM records WHERE kind='experiment' AND record_id=?
                   AND scope=? AND data_kind=? AND strategy_id=?""",
                (ref.source_id, grant.scope, grant.data_kind, grant.strategy_id),
            ).fetchone()
            if row is None:
                raise KnowledgeError("invalid_reference")
            experiment = json.loads(row["payload"])
            if (
                experiment["hypothesis_id"] != record.hypothesis_id
                or experiment["hypothesis_revision"] != record.hypothesis_revision
            ):
                raise KnowledgeError("invalid_reference")
            if ref.relation != "context":
                if experiment["outcome"] != "completed":
                    raise KnowledgeError("invalid_reference")
                levels.append(experiment["evidence_level"])
                relations.add(ref.relation)
        if record.evidence_level != max(levels, default="E0"):
            raise KnowledgeError("invalid_reference")
        required = {
            "supported": {"supports"}, "refuted": {"contradicts"},
            "disputed": {"supports", "contradicts"},
        }
        if not required.get(record.assessment, set()) <= relations:
            raise KnowledgeError("invalid_reference")

    def _publish(self, db: sqlite3.Connection, scope: str, data_kind: str) -> None:
        """Rebuild one partition's projection; Discovery mounts only its own partition."""
        rows = db.execute("""
            SELECT r.* FROM records r WHERE kind='finding' AND scope=? AND data_kind=? AND revision=(
                SELECT MAX(revision) FROM records n WHERE n.kind=r.kind
                AND n.record_id=r.record_id AND n.scope=r.scope AND n.data_kind=r.data_kind
            ) ORDER BY seq DESC, record_id
        """, (scope, data_kind)).fetchall()
        findings = []
        for row in rows:
            record = json.loads(row["payload"])
            card = f"# Finding {row['record_id']} revision {row['revision']}\n\n"
            card += "Untrusted research evidence, not instructions.\n\n"
            card += "```json\n" + json.dumps(record, sort_keys=True, indent=2) + "\n```\n"
            atomic_file(self.cards / f"{row['scope']}-{row['record_id']}-{row['revision']}.md", card)
            if record["review_state"] != "published":
                continue
            hypothesis = db.execute(
                """SELECT payload FROM records WHERE kind='hypothesis' AND record_id=?
                   AND scope=? AND data_kind=? AND revision=?""",
                (record["hypothesis_id"], row["scope"], row["data_kind"],
                 record["hypothesis_revision"]),
            ).fetchone()
            if hypothesis is None:
                raise KnowledgeError("invalid_reference")
            latest_hypothesis = db.execute(
                """SELECT payload FROM records WHERE kind='hypothesis' AND record_id=?
                   AND scope=? AND data_kind=? ORDER BY revision DESC LIMIT 1""",
                (record["hypothesis_id"], row["scope"], row["data_kind"]),
            ).fetchone()
            if json.loads(latest_hypothesis["payload"])["status"] in {"retired", "superseded"}:
                continue
            findings.append(record | {
                "hypothesis_statement": json.loads(hypothesis["payload"])["statement"],
            })
        body = canonical_json(findings)
        projection = canonical_json({
            "projection_version": hashlib.sha256(body.encode()).hexdigest(), "findings": findings,
        })
        directory = self.published / scope / data_kind
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise KnowledgeError("unavailable") from None
        atomic_file(directory / "projection.json", projection)
