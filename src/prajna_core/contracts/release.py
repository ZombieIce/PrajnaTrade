"""Immutable admission artifacts and separate lifecycle events."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from .schema import FrozenJson, JsonContract, frozen_object, sha256_text, text

type ReleaseLifecycleStatus = Literal["approved_tracking", "paused", "retired"]
type ReleaseDataKind = Literal["synthetic", "real"]


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyRelease(JsonContract):
    release_id: str
    candidate_digest: str
    validation_receipt_id: str
    admission_record: Mapping[str, FrozenJson]
    scope: ReleaseDataKind
    data_kind: ReleaseDataKind

    def __post_init__(self) -> None:
        text(self.release_id, "release_id")
        if self.data_kind not in ("synthetic", "real"):
            raise ValueError("Unsupported release data_kind")
        if self.scope != self.data_kind:
            raise ValueError("Invalid release provenance: scope must match data_kind")
        sha256_text(self.candidate_digest, "candidate_digest")
        text(self.validation_receipt_id, "validation_receipt_id")
        record = frozen_object(self.admission_record, "admission_record")
        if not record:
            raise ValueError("admission_record must not be empty")
        object.__setattr__(self, "admission_record", record)


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseLifecycleEvent(JsonContract):
    release_id: str
    status: ReleaseLifecycleStatus

    def __post_init__(self) -> None:
        text(self.release_id, "release_id")
        if self.status not in ("approved_tracking", "paused", "retired"):
            raise ValueError("Unsupported release lifecycle status")
