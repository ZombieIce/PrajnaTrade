"""An in-memory budget for one serial source run; no network or receipt policy."""

from collections.abc import Callable
from contextlib import contextmanager
from math import isfinite
from threading import Lock
from time import monotonic


class SharedAcquisitionBudget:
    """Charge a whole attempt's maximum before starting it; never refund a reservation."""

    __slots__ = ("_clock", "_deadline", "_limit", "_reserved", "_stop", "_active")

    def __init__(self, max_data_queries: int, seconds: int, *, clock: Callable[[], float] = monotonic):
        if (type(max_data_queries) is not int or not 1 <= max_data_queries <= 256
                or type(seconds) is not int or not 1 <= seconds <= 180):
            raise ValueError("Expected a bounded source budget")
        self._clock = clock
        self._deadline = self._now() + seconds
        self._limit = max_data_queries
        self._reserved = 0
        self._stop = None
        self._active = Lock()

    def _now(self):
        value = self._clock()
        if not isfinite(value):
            raise ValueError("Source budget clock must be finite")
        return value

    @property
    def deadline(self):
        return self._deadline

    @property
    def reserved_queries(self):
        return self._reserved

    @property
    def remaining_queries(self):
        return self._limit - self._reserved

    @property
    def stop_reason(self):
        return self._stop

    def stop(self, reason: str):
        if reason not in {
            "rate_limit", "source_policy_stop", "timeout", "socket_timeout", "cancelled",
            "source_query_bound", "source_budget_protocol_invalid",
        }:
            raise ValueError("Unexpected shared source stop")
        if self._stop is None:
            self._stop = reason

    def available(self, required: int, *, delay: float = 0) -> str | None:
        if type(required) is not int or not 1 <= required <= 33 or not isfinite(delay) or delay < 0:
            raise ValueError("Invalid source attempt allowance")
        if self._stop is not None:
            return self._stop
        if self._now() + delay >= self._deadline:
            return "shared_source_deadline"
        if required > self.remaining_queries:
            return "shared_query_budget_exhausted"
        return None

    def reserve(self, required: int) -> str | None:
        """Immediately charge one eligible attempted launch only."""
        reason = self.available(required)
        if reason is None:
            self._reserved += required
        return reason

    @contextmanager
    def source_slot(self):
        """Refuse overlapping use of this budget without blocking or charging it."""
        acquired = self._active.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                self._active.release()
