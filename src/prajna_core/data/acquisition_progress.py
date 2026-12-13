"""Operator-only observed acquisition journal, separate from frozen Build identity."""

import fcntl
import json
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest


def _tasks(root: Path) -> Path:
    directory = root / "observed_history" / "tasks"
    if directory.resolve() != directory:
        raise ValueError("Observed acquisition task storage cannot follow symlinks.")
    return directory


def lease_active(lease: Path) -> bool:
    """A kernel lease, not a wall-clock deadline, distinguishes sleep from exit."""
    if lease.is_symlink():
        raise ValueError("Invalid acquisition task lease.")
    with lease.open("rb") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def _read(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError("Observed task receipt must not be a symlink.")
    record = json.loads(path.read_bytes())
    detail = record["detail"]
    if detail["task_id"] != path.stem or digest(detail) != record["sha256"]:
        raise ValueError("Invalid observed acquisition task receipt.")
    if detail["state"] in {"running", "publishing"}:
        # A killed process releases its lease even when no cleanup code ran.
        lease = path.with_suffix(".lease")
        if not lease_active(lease):
            detail["state"] = "interrupted"
        elif path.with_suffix(".cancel").exists():
            detail["state"] = "cancel_requested"
    return detail


def acquisition_progress(data_root: Path, task_id: str | None = None, *, cancel: bool = False) -> dict:
    """Query from another session without taking the provider writer lock."""
    store = data_root / "market_data"
    if task_id is None and not store.exists():
        return {"status": "progress", "tasks": []}
    directory = _tasks(legacy_v1.store_root(store))
    if task_id is None:
        tasks = []
        for path in directory.glob("*.json"):
            detail = _read(path)
            tasks.append({k: v for k, v in detail.items() if k not in {"saved", "failed", "request", "revisions"}})
        return {"status": "progress", "tasks": sorted(tasks, key=lambda t: t["started_at"], reverse=True)}
    if not re.fullmatch("[a-f0-9]{32}", task_id):
        raise ValueError("Invalid observed acquisition task ID.")
    path = directory / f"{task_id}.json"
    detail = _read(path)
    if not cancel:
        return {"status": "progress", **detail}
    if detail["state"] not in {"running", "cancel_requested"}:
        raise ValueError("Only an active observed acquisition may be cancelled.")
    legacy_v1.write_text_atomic(path.with_suffix(".cancel"), task_id, mode=0o600, reject_symlink=True)
    return {"status": "cancel_requested", "task_id": task_id}


class AcquisitionCancelled(Exception):
    """A cooperative stop at a durable window boundary."""


class AcquisitionTask:
    def __init__(self, root: Path, report: dict, *, request: dict, strategy_id: str | None, resume: str | None):
        self.task_id = uuid4().hex
        self.refresh_id: str | None = None
        self.path = _tasks(root) / f"{self.task_id}.json"
        self.detail = {
            "task_id": self.task_id, "scope": "observed", "data_kind": report["data_kind"],
            "strategy_id": strategy_id, "resumed_from": resume, "request": request,
            "started_at": datetime.now(UTC).isoformat(), "query_interval": report["query_interval"],
            "state": "running", "current": None, "saved": [], "failed": [],
            "revisions": report["revisions"],
        }

    def _save(self) -> None:
        self.detail["saved_count"] = len(self.detail["saved"])
        self.detail["failed_count"] = len(self.detail["failed"])
        record = {"detail": self.detail, "sha256": digest(self.detail)}
        legacy_v1.write_text_atomic(self.path, canonical_json(record) + "\n", mode=0o600, reject_symlink=True)

    @contextmanager
    def active(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.path.with_suffix(".lease").open("xb") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            self._save()
            try:
                yield
            except (KeyboardInterrupt, AcquisitionCancelled):
                self.finish("cancelled")
            except Exception:
                self.finish("error")
                raise

    def checkpoint(self, *, publishing: bool = False) -> None:
        if self.path.with_suffix(".cancel").exists():
            raise AcquisitionCancelled
        if publishing:
            self.detail["state"] = "publishing"
            self._save()

    def begin(self, symbol, source, bounds, retry=0):
        self.checkpoint()
        self.detail["current"] = {
            "symbol": symbol, "source": source, "start": bounds[0], "end": bounds[1], "retry": retry,
        }
        self._save()

    def record(self, *, receipt=None, rows=0, reused=False, outcome="failed"):
        entry = self.detail["current"]
        if receipt:
            self.detail["saved"].append({
                **entry, "rows": rows, "reused": reused, "collected_at": receipt["collected_at"],
                "sha256": receipt["sha256"],
            })
        else:
            self.detail["failed"].append({**entry, "outcome": outcome})
        self.detail["current"] = None
        self._save()

    def finish(self, state):
        self.detail.update(state=state, current=None, finished_at=datetime.now(UTC).isoformat())
        self._save()
