"""Closed operator diagnostics for daily acquisition failures."""

from enum import StrEnum, auto


class AcquisitionIssue(StrEnum):
    WORKER_INCOMPLETE = auto()
    WORKER_ENVELOPE_INVALID = auto()
    WORKER_COUNT_INVALID = auto()
    WORKER_TRANSFER_REJECTED = auto()
    NORMALIZATION_REJECTED = auto()
    DIRECTORY_SCHEMA_INVALID = auto()
    DIRECTORY_CODE_INVALID = auto()
    DIRECTORY_STATUS_INVALID = auto()
    LISTING_DATE_INVALID = auto()
    DELISTING_DATE_INVALID = auto()
    LISTING_INTERVAL_INVALID = auto()
    IDENTITY_AMBIGUOUS = auto()
    IDENTITY_MISSING = auto()
    DAILY_SCHEMA_INVALID = auto()
    DAILY_DATE_MISMATCH = auto()
    DAILY_DUPLICATE = auto()
    DAILY_CODE_INVALID = auto()
    DAILY_EMPTY = auto()
    DAILY_BASIS_INVALID = auto()
    DAILY_VOLUME_INVALID = auto()
    DAILY_FLAGS_INVALID = auto()
    SUSPENSION_CONFLICT = auto()
    TURNOVER_INVALID = auto()
    WEEKEND_LISTING = auto()
    PRICE_INVALID = auto()
    OHLC_INCONSISTENT = auto()
    AMOUNT_INVALID = auto()
    AMOUNT_VOLUME_INCONSISTENT = auto()
    EVIDENCE_OUTSIDE_LISTING = auto()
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
