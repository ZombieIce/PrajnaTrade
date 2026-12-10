"""Strict, immutable Dev proposals; authority is assigned by intake, never a record."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from prajna_core.contracts.schema import (
    JsonContract,
    freeze_json,
    number,
    sha256_text,
)
from prajna_core.governance.evidence import FAILURE_CODES, SCOPES


class KnowledgeError(ValueError):
    """Finite boundary error with no rejected input or private metadata."""


def identifier(value: object) -> str:
    if type(value) is not str or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", value) is None:
        raise KnowledgeError("invalid_record")
    return value


def choice(value: object, allowed: Sequence[str] | frozenset[str]) -> None:
    if type(value) is not str or value not in allowed:
        raise KnowledgeError("invalid_record")


def bounded_text(value: object, limit: int = 1000) -> None:
    if type(value) is not str or not value.strip() or len(value) > limit:
        raise KnowledgeError("invalid_record")


def partition(scope: object, data_kind: object) -> None:
    choice(scope, SCOPES)
    choice(data_kind, SCOPES)
    if scope != data_kind:
        raise KnowledgeError("invalid_record")


def applicability(value: object) -> object:
    keys = {"market", "universe_class", "horizon_band", "regime_codes"}
    if not isinstance(value, Mapping) or value.keys() != keys:
        raise KnowledgeError("invalid_record")
    choice(value["market"], ("cn_etf", "cn_a_share_main_board", "crypto_spot", "crypto_perpetual"))
    for key in ("universe_class", "horizon_band"):
        identifier(value[key])
    codes = value["regime_codes"]
    if not isinstance(codes, (tuple, list)) or len(codes) > 20:
        raise KnowledgeError("invalid_record")
    for code in codes:
        identifier(code)
    if len(set(codes)) != len(codes):
        raise KnowledgeError("invalid_record")
    return freeze_json(value)


def validate_revision(revision: object, supersedes: object) -> None:
    if type(revision) is not int or revision < 1:
        raise KnowledgeError("invalid_record")
    if revision == 1:
        if supersedes is not None:
            raise KnowledgeError("invalid_record")
    elif type(supersedes) is not int or supersedes != revision - 1:
        raise KnowledgeError("invalid_record")


@dataclass(frozen=True, slots=True, kw_only=True)
class ArtifactRef(JsonContract):
    run_id: str
    relative_path: str
    content_digest: str

    def __post_init__(self) -> None:
        identifier(self.run_id)
        if type(self.relative_path) is not str:
            raise KnowledgeError("invalid_artifact")
        path = PurePosixPath(self.relative_path)
        if (
            path.is_absolute() or not path.parts or ".." in path.parts
            or "\\" in self.relative_path or path.as_posix() != self.relative_path
        ):
            raise KnowledgeError("invalid_artifact")
        try:
            sha256_text(self.content_digest, "digest")
        except ValueError:
            raise KnowledgeError("invalid_artifact") from None


@dataclass(frozen=True, slots=True, kw_only=True)
class ResearchHypothesis(JsonContract):
    hypothesis_id: str
    strategy_id: str
    scope: str
    data_kind: str
    revision: int
    statement: str
    economic_mechanism: str
    applicability: Mapping[str, object]
    kill_criteria: Sequence[Mapping[str, object]]
    status: str
    supersedes_revision: int | None = None
    derived_from_hypothesis_id: str | None = None
    derived_from_revision: int | None = None

    def __post_init__(self) -> None:
        for value in (self.hypothesis_id, self.strategy_id):
            identifier(value)
        partition(self.scope, self.data_kind)
        validate_revision(self.revision, self.supersedes_revision)
        bounded_text(self.statement)
        bounded_text(self.economic_mechanism)
        choice(self.status, ("proposed", "active", "retired", "superseded"))
        object.__setattr__(self, "applicability", applicability(self.applicability))
        if not isinstance(self.kill_criteria, (tuple, list)) or not 1 <= len(self.kill_criteria) <= 20:
            raise KnowledgeError("invalid_record")
        for criterion in self.kill_criteria:
            if not isinstance(criterion, Mapping) or criterion.keys() != {
                "metric", "comparator", "threshold", "unit", "diagnostic_or_horizon",
            }:
                raise KnowledgeError("invalid_record")
            for key in ("metric", "unit", "diagnostic_or_horizon"):
                identifier(criterion[key])
            choice(criterion["comparator"], ("lt", "le", "gt", "ge", "eq"))
            try:
                number(criterion["threshold"], "threshold")
            except ValueError:
                raise KnowledgeError("invalid_record") from None
        object.__setattr__(self, "kill_criteria", freeze_json(self.kill_criteria))
        if self.derived_from_hypothesis_id is not None:
            identifier(self.derived_from_hypothesis_id)
            if type(self.derived_from_revision) is not int or self.derived_from_revision < 1:
                raise KnowledgeError("invalid_record")
        elif self.derived_from_revision is not None:
            raise KnowledgeError("invalid_record")


@dataclass(frozen=True, slots=True, kw_only=True)
class EvidenceReference(JsonContract):
    source_kind: str
    source_id: str
    relation: str
    revision: int | None = None

    def __post_init__(self) -> None:
        choice(self.source_kind, ("hypothesis_revision", "experiment_result"))
        identifier(self.source_id)
        choice(self.relation, ("supports", "contradicts", "context"))
        if self.source_kind == "hypothesis_revision":
            if type(self.revision) is not int or self.revision < 1:
                raise KnowledgeError("invalid_record")
        elif self.revision is not None:
            raise KnowledgeError("invalid_record")


@dataclass(frozen=True, slots=True, kw_only=True)
class ExperimentResult(JsonContract):
    """One immutable terminal Dev attempt, deliberately without full-build provenance."""

    experiment_id: str
    strategy_id: str
    scope: str
    data_kind: str
    hypothesis_id: str
    hypothesis_revision: int
    evidence_level: str
    method: str
    outcome: str
    dev_snapshot_id: str
    dev_slice_digest: str
    parameter_digest: str
    run_fingerprint: str
    runtime_version: str
    metrics: Sequence[Mapping[str, object]]
    seed: int | None = None

    def __post_init__(self) -> None:
        for value in (self.experiment_id, self.strategy_id, self.hypothesis_id):
            identifier(value)
        if (
            type(self.dev_snapshot_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", self.dev_snapshot_id) is None
        ):
            raise KnowledgeError("invalid_record")
        partition(self.scope, self.data_kind)
        if type(self.hypothesis_revision) is not int or self.hypothesis_revision < 1:
            raise KnowledgeError("invalid_record")
        choice(self.evidence_level, ("E1", "E2"))
        choice(self.method, ("factor_diagnostic", "cv", "backtest", "ablation", "cost_stress"))
        if (self.method == "factor_diagnostic") != (self.evidence_level == "E1"):
            raise KnowledgeError("invalid_record")
        choice(self.outcome, ("completed", "inconclusive", "failed"))
        bounded_text(self.runtime_version, 100)
        try:
            for value in (self.dev_slice_digest, self.parameter_digest, self.run_fingerprint):
                sha256_text(value, "digest")
        except ValueError:
            raise KnowledgeError("invalid_record") from None
        if self.seed is not None and type(self.seed) is not int:
            raise KnowledgeError("invalid_record")
        if not isinstance(self.metrics, (tuple, list)) or len(self.metrics) > 30:
            raise KnowledgeError("invalid_record")
        for metric in self.metrics:
            if not isinstance(metric, Mapping) or metric.keys() != {
                "metric", "finite_value", "unit", "method",
            }:
                raise KnowledgeError("invalid_record")
            for key in ("metric", "unit", "method"):
                identifier(metric[key])
            try:
                number(metric["finite_value"], "metric")
            except ValueError:
                raise KnowledgeError("invalid_record") from None
        object.__setattr__(self, "metrics", freeze_json(self.metrics))


@dataclass(frozen=True, slots=True, kw_only=True)
class ResearchFinding(JsonContract):
    finding_id: str
    strategy_id: str
    scope: str
    data_kind: str
    revision: int
    hypothesis_id: str
    hypothesis_revision: int
    evidence_level: str
    assessment: str
    applicability: Mapping[str, object]
    failure_causes: Sequence[str]
    evidence: Sequence[EvidenceReference]
    review_state: str
    discovery_note: str | None = None
    supersedes_revision: int | None = None

    def __post_init__(self) -> None:
        for value in (self.finding_id, self.strategy_id, self.hypothesis_id):
            identifier(value)
        partition(self.scope, self.data_kind)
        validate_revision(self.revision, self.supersedes_revision)
        if type(self.hypothesis_revision) is not int or self.hypothesis_revision < 1:
            raise KnowledgeError("invalid_record")
        choice(self.evidence_level, ("E0", "E1", "E2"))
        choice(self.assessment, ("untested", "supported", "refuted", "inconclusive", "disputed"))
        choice(self.review_state, ("draft", "published", "withdrawn"))
        object.__setattr__(self, "applicability", applicability(self.applicability))
        if not isinstance(self.failure_causes, (tuple, list)):
            raise KnowledgeError("invalid_record")
        for code in self.failure_causes:
            choice(code, FAILURE_CODES)
        if len(set(self.failure_causes)) != len(self.failure_causes):
            raise KnowledgeError("invalid_record")
        object.__setattr__(self, "failure_causes", tuple(self.failure_causes))
        if not isinstance(self.evidence, (tuple, list)) or not 1 <= len(self.evidence) <= 50:
            raise KnowledgeError("invalid_record")
        if any(type(ref) is not EvidenceReference for ref in self.evidence):
            raise KnowledgeError("invalid_record")
        object.__setattr__(self, "evidence", tuple(self.evidence))
        if self.discovery_note is not None:
            bounded_text(self.discovery_note)
        if self.evidence_level == "E0" and self.assessment != "untested":
            raise KnowledgeError("invalid_record")
