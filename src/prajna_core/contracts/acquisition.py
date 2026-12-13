"""Closed operator diagnostics for daily acquisition failures."""

from enum import StrEnum, auto


class AcquisitionIssue(StrEnum):
    WORKER_INCOMPLETE = auto()
    WORKER_ENVELOPE_INVALID = auto()
    WORKER_COUNT_INVALID = auto()
    WORKER_TRANSFER_REJECTED = auto()
    NORMALIZATION_REJECTED = auto()
    PLAN_REJECTED = auto()
    PERMISSION_REJECTED = auto()
    FIXTURE_REJECTED = auto()
    PUBLICATION_INCOMPLETE = auto()
    ARCHIVE_REJECTED = auto()
    ISOLATION_UNAVAILABLE = auto()
    UNKNOWN = auto()


class AcquisitionRejected(ValueError):
    def __init__(self, issue: AcquisitionIssue):
        super().__init__(issue)
        self.issue = issue
