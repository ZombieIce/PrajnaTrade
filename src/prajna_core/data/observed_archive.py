"""Mutable provider-query index; published observed Builds pin immutable receipts."""

import json
from collections.abc import Iterable, Iterator
from datetime import date, timedelta
from pathlib import Path

from prajna_core.adapters import a_stock_data, legacy_v1
from prajna_core.contracts.schema import canonical_json, digest, session

Range = tuple[str, str]


def requested_range(ref: dict) -> Range:
    first, last = session(ref["request"]["start"], "window start"), session(ref["request"]["end"], "window end")
    lo, hi = ref.get("slice", (first, last))
    if not first <= lo <= hi <= last:
        raise ValueError("Archived window slice is outside the original request.")
    return lo, hi


def remaining_ranges(bounds: Range, replaced: Range) -> Iterator[Range]:
    """Keep both unaffected ends when only part of a saved request is revised."""
    first, last = bounds
    lo, hi = replaced
    if first < lo:
        yield first, (date.fromisoformat(lo) - timedelta(days=1)).isoformat()
    if last > hi:
        yield (date.fromisoformat(hi) + timedelta(days=1)).isoformat(), last


def overlaps(left: Range, right: Range) -> bool:
    return left[0] <= right[1] and right[0] <= left[1]


def missing_windows(target: Range, completed: Iterable[Range]) -> Iterator[Range]:
    """Cover only uncovered dates, irrespective of which request originally covered them."""
    cursor, through = map(date.fromisoformat, target)
    for first, last in sorted(completed):
        start, end = map(date.fromisoformat, (first, last))
        if end < cursor:
            continue
        if start > through:
            break
        if start > cursor:
            yield from a_stock_data.tencent_daily_windows(cursor.isoformat(), (start - timedelta(days=1)).isoformat())
        if end >= through:
            return
        cursor = end + timedelta(days=1)
    yield from a_stock_data.tencent_daily_windows(cursor.isoformat(), through.isoformat())


class ObservedArchive:
    """An origin-, symbol- and scope-bound resume index, under the provider writer lock."""

    def __init__(self, root: Path, *, origin: str, data_kind: str, exchange: str, symbol: str, etf: bool):
        self.identity = {
            "scope": "observed", "data_kind": data_kind, "origin": origin,
            "exchange": exchange, "symbol": symbol, "security_type": "etf" if etf else "stock",
        }
        self.path = root / "observed_history" / "requests" / f"{digest(self.identity)}.json"
        self.state = self._read() if self.path.exists() else {
            "identity": self.identity, "windows": [], "failed": [], "factors": None,
        }

    def _read(self) -> dict:
        record = json.loads(self.path.read_bytes())
        state = record["state"]
        if state["identity"] != self.identity or record["sha256"] != digest(state):
            raise ValueError("Observed provider index does not match its declared identity.")
        return state

    def _save(self) -> None:
        record = {"state": self.state, "sha256": digest(self.state)}
        legacy_v1.write_text_atomic(self.path, canonical_json(record) + "\n", mode=0o600)

    @property
    def windows(self) -> list[dict]:
        return self.state["windows"]

    @property
    def factors(self) -> dict | None:
        return self.state["factors"]

    def failed(self, target: Range) -> list[list[str]]:
        """Return clipped, previously interrupted ranges so resumed bars are never backdated."""
        return sorted([max(first, target[0]), min(last, target[1])] for first, last in self.state["failed"]
                      if overlaps((first, last), target))

    def retries(self, target: Range) -> int:
        return max((count for first, last, count in self.state.get("attempts", [])
                    if overlaps((first, last), target)), default=int(bool(self.failed(target))))

    def start_window(self, target: Range) -> None:
        """Record an in-flight query before requesting it, including crash recovery."""
        attempts = self.state.setdefault("attempts", [])
        count = self.retries(target) + 1
        attempts[:] = [row for row in attempts if tuple(row[:2]) != target]
        attempts.append([*target, count])
        if list(target) not in self.state["failed"]:
            self.state["failed"].append(list(target))
        self._save()

    @property
    def revisions(self) -> list[dict]:
        return self.state.get("revisions", [])

    def needs_refresh(self, key: Range | str, refresh_id: str | None) -> bool:
        return refresh_id is not None and self.state.get("checked", {}).get(digest(key)) != refresh_id

    def _replace(self, source, old, new, changed_dates):
        if legacy_v1.evidence_instant(new["collected_at"], "collection") <= legacy_v1.evidence_instant(
            old["collected_at"], "prior collection",
        ):
            raise ValueError("A revision must postdate the prior acquisition.")
        self.state.setdefault("revisions", []).append({
            "symbol": self.identity["symbol"], "source": source,
            "previous_sha256": old["sha256"], "previous_collected_at": old["collected_at"],
            "sha256": new["sha256"], "collected_at": new["collected_at"], "changed_dates": changed_dates,
        })

    def finish_window(self, receipt, *, refresh_id=None, old=None, changed_dates=None):
        bounds = requested_range(receipt)
        if old is None:
            self.windows.append(receipt)
        elif changed_dates:
            self._replace("tencent", old, receipt, changed_dates)
            self.windows.remove(old)
            for part in remaining_ranges(requested_range(old), bounds):
                self.windows.append({**old, "slice": list(part)})
            self.windows.append(receipt)
        self.state.setdefault("checked", {})[digest(bounds)] = refresh_id
        for key in ("attempts", "failed"):
            remaining = []
            for row in self.state.get(key, []):
                if overlaps(tuple(row[:2]), bounds):
                    for part in remaining_ranges(tuple(row[:2]), bounds):
                        remaining.append([*part, *row[2:]])
                else:
                    remaining.append(row)
            self.state[key] = remaining
        self._save()

    @property
    def factor_retries(self) -> int:
        return self.state.get("factor_retries", 0)

    def start_factors(self) -> None:
        self.state["factor_retries"] = self.factor_retries + 1
        self._save()

    def finish_factors(self, receipt: dict, *, refresh_id=None, changed_dates=None) -> None:
        if self.factors and changed_dates:
            self._replace("sina", self.factors["receipt"], receipt["receipt"], changed_dates)
        self.state.setdefault("checked", {})[digest("sina")] = refresh_id
        self.state["factor_retries"] = 0
        self.state["factors"] = receipt
        self._save()
