"""Trusted aggregate-only E3/E4 output; never a projection of legacy round detail."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Context, Decimal
from sys import float_info
from types import MappingProxyType
from typing import Literal, cast

from prajna_core.contracts.schema import JsonContract

type EvidenceScope = Literal["synthetic", "replay", "real"]
type EvidenceLevel = Literal["E3", "E4"]
type EvidenceVerdict = Literal["passed", "failed", "insufficient_evidence"]

SCOPES = frozenset({"synthetic", "replay", "real"})
FAILURE_CODES = frozenset({
    "excess_drawdown", "cost_drag", "low_fill_completion", "data_gap",
    "rule_violation", "regime_degradation", "other_policy_block",
})
APPLICABILITY_TAGS = frozenset({
    "cn_etf", "cn_a_share_main_board", "crypto_spot", "crypto_perpetual",
    "1m", "5m", "15m", "30m", "60m", "1h", "4h", "1d", "1w", "1mo",
})
METRICS = frozenset({"excess_return", "max_drawdown", "cost_drag"})
INPUT_FIELDS = frozenset({
    "evidence_level", "data_kind", "verdict", "metric_buckets",
    "failure_codes", "applicability_tags",
})


def _enum(value: object, allowed: frozenset[str]) -> bool:
    return type(value) is str and value in allowed


def _tags(value: object, allowed: frozenset[str]) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)) or any(not _enum(item, allowed) for item in value):
        raise ValueError("Invalid evidence vocabulary")
    if len(set(value)) != len(value):
        raise ValueError("Duplicate evidence vocabulary")
    return tuple(value)


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class RedactedEvidenceSummary(JsonContract):
    """Safe wire schema, not proof of trusted origin; intake must authenticate its caller."""

    evidence_level: EvidenceLevel
    scope: EvidenceScope
    data_kind: EvidenceScope
    verdict: EvidenceVerdict
    metric_buckets: Mapping[str, float | None]
    failure_codes: Sequence[str]
    applicability_tags: Sequence[str]

    def __post_init__(self) -> None:
        if not _enum(self.evidence_level, frozenset({"E3", "E4"})):
            raise ValueError("Invalid evidence level")
        if not _enum(self.scope, SCOPES) or not _enum(self.data_kind, SCOPES):
            raise ValueError("Invalid evidence scope")
        if self.scope != self.data_kind:
            raise ValueError("Evidence scope must match data kind")
        if self.evidence_level == "E4" and self.data_kind == "real":
            raise ValueError("Phase 1 has no trusted real Shadow")
        if not _enum(self.verdict, frozenset({"passed", "failed", "insufficient_evidence"})):
            raise ValueError("Invalid evidence verdict")
        if not isinstance(self.metric_buckets, Mapping) or self.metric_buckets.keys() != METRICS:
            raise ValueError("Invalid evidence metrics")
        metrics = {}
        for name, value in self.metric_buckets.items():
            if value is None and (
                self.evidence_level == "E3" and self.data_kind == "synthetic"
                and self.verdict == "insufficient_evidence" and "data_gap" in self.failure_codes
            ):
                metrics[name] = None
                continue
            if type(value) not in (int, float) or not -float_info.max <= value <= float_info.max:
                raise ValueError("Invalid evidence metric value")
            metrics[name] = float(Decimal(str(value)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP, context=Context(prec=330),
            ))
        object.__setattr__(self, "metric_buckets", MappingProxyType({
            name: 0.0 if value == 0 else value for name, value in metrics.items()
        }))
        object.__setattr__(self, "failure_codes", _tags(self.failure_codes, FAILURE_CODES))
        object.__setattr__(self, "applicability_tags", _tags(
            self.applicability_tags, APPLICABILITY_TAGS,
        ))


def redact_evidence(
    aggregate: Mapping[str, object], *, scope: EvidenceScope,
) -> RedactedEvidenceSummary:
    """Called only by the trusted orchestrator with aggregate metrics and assigned scope."""
    if not isinstance(aggregate, Mapping) or aggregate.keys() != INPUT_FIELDS:
        raise ValueError("Invalid evidence fields")
    return RedactedEvidenceSummary(
        scope=scope,
        evidence_level=cast(EvidenceLevel, aggregate["evidence_level"]),
        data_kind=cast(EvidenceScope, aggregate["data_kind"]),
        verdict=cast(EvidenceVerdict, aggregate["verdict"]),
        metric_buckets=cast(Mapping[str, float | None], aggregate["metric_buckets"]),
        failure_codes=cast(Sequence[str], aggregate["failure_codes"]),
        applicability_tags=cast(Sequence[str], aggregate["applicability_tags"]),
    )
