"""Immutable trusted receipt for one completed Formal Trailing Validation."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from .schema import JsonContract, digest, number, session, sha256_text, text

type ValidationDataKind = Literal["synthetic", "real"]
type ValidationVerdict = Literal["passed", "failed", "insufficient_evidence"]


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class ValidationReceipt(JsonContract):
    candidate_digest: str
    split_identity: str
    reservation_id: str
    direction_id: str
    manual_admission_id: str | None
    scope: ValidationDataKind
    data_kind: ValidationDataKind
    scoring_sessions: Sequence[str]
    warmup_sessions: Mapping[str, Sequence[str]]
    metrics: Mapping[str, float | None]
    verdict: ValidationVerdict
    failure_codes: Sequence[str]
    applicability_tags: Sequence[str]
    validation_receipt_id: str = field(init=False, default="")

    def __post_init__(self) -> None:
        for name in ("candidate_digest", "split_identity", "reservation_id", "direction_id"):
            sha256_text(getattr(self, name), name)
        if self.manual_admission_id is not None:
            text(self.manual_admission_id, "manual_admission_id")
        if self.scope != self.data_kind or self.data_kind not in ("synthetic", "real"):
            raise ValueError("Invalid Validation provenance")
        if self.verdict not in ("passed", "failed", "insufficient_evidence"):
            raise ValueError("Invalid Validation verdict")
        scoring = _sessions(self.scoring_sessions)
        warmup = {text(name, "history requirement"): _sessions(days) for name, days in self.warmup_sessions.items()}
        if any(days[-1] >= scoring[0] for days in warmup.values()):
            raise ValueError("Warmup sessions must precede scoring")
        if self.metrics.keys() != {
            "strategy_return", "benchmark_return", "excess_return", "excess_max_drawdown", "cost_drag",
        }:
            raise ValueError("Invalid Validation metrics")
        object.__setattr__(self, "scoring_sessions", scoring)
        object.__setattr__(self, "warmup_sessions", MappingProxyType(warmup))
        allow_missing = (
            self.scope == "synthetic" and self.verdict == "insufficient_evidence" and "data_gap" in self.failure_codes
        )
        object.__setattr__(self, "metrics", MappingProxyType({
            name: None if value is None and allow_missing else number(value, name)
            for name, value in self.metrics.items()
        }))
        for name in ("failure_codes", "applicability_tags"):
            object.__setattr__(self, name, tuple(text(tag, name) for tag in getattr(self, name)))
        body = self.to_json()
        del body["validation_receipt_id"]
        object.__setattr__(self, "validation_receipt_id", digest(body))


def _sessions(values: Sequence[str]) -> tuple[str, ...]:
    sessions = tuple(session(day, "session") for day in values)
    if not sessions or tuple(sorted(set(sessions))) != sessions:
        raise ValueError("Validation sessions must be nonempty, unique and ordered")
    return sessions
