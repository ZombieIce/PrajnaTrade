"""Operator-side batch scheduling. Only a separate RestrictedRunner executes each strategy."""

import fcntl
import json
import os
import re
import subprocess
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import UTC, datetime
from math import ceil
from time import monotonic
from uuid import uuid4

from prajna_core.adapters.legacy_v1 import write_text_atomic
from prajna_core.contracts.schema import canonical_json, digest


def _available_memory():
    # Darwin's standard estimate includes reclaimable inactive pages; speculative
    # and purgeable counts overlap those categories, so don't add them again.
    try:
        vm = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=5)
        pages = dict(re.findall(r"Pages (free|inactive):\s+(\d+)", vm))
        return os.sysconf("SC_PAGE_SIZE") * (int(pages["free"]) + int(pages["inactive"]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return None


def capacity(count, jobs, limits):
    if jobs <= 0:
        raise ValueError("--jobs must be a positive integer")
    available = _available_memory()
    cpus = os.cpu_count() or 1
    memory = available // limits.memory_bytes if available is not None else 1
    if not memory:
        raise ValueError(f"Insufficient memory: available {available}, worker budget {limits.memory_bytes}; "
                         "free memory or adjust --worker-limits")
    return {
        "cpu_slots": cpus, "memory_slots": memory, "available_bytes": available, "jobs": jobs,
        "workers": min(count, cpus, memory, jobs), "peak_active": 0,
    }


class ScanCancelled(Exception):
    """An interrupted replay is not a strategy failure or a validated completion."""


def _stop(path, state):
    return path.with_suffix(f".{state['attempt']}.cancel")


def dispatch(items, state, path, execute):
    """Bound in-flight work; publish an atomic snapshot from the scheduler thread."""
    schedule = state["schedule"]
    waiting = iter(items)
    active, results = {}, []
    cancel = _stop(path, state)
    started = monotonic()
    schedule["scheduled"] = 0
    measured_count, measured_seconds = 0, 0.0

    def invoke(item, cursor):
        def check(day=None):
            if cancel.exists():
                raise ScanCancelled
            if day:
                cursor["date"] = day

        since = monotonic()
        try:
            check()
            result = execute(item, check)
            return result, monotonic() - since
        except ScanCancelled:
            return {**item, "status": "interrupted"}, None

    with ThreadPoolExecutor(max_workers=schedule["workers"]) as pool:
        while True:
            while len(active) < schedule["workers"] and not cancel.exists() and (item := next(waiting, None)):
                cursor = {"variant": item["variant"], "research_run": item["research_run"], "date": None}
                active[pool.submit(invoke, item, cursor)] = cursor
                schedule["scheduled"] += 1
            schedule["peak_active"] = max(schedule["peak_active"], len(active))
            state.update(current=[dict(c) for c in active.values()], elapsed_seconds=monotonic() - started,
                         eta_seconds=None, timed_replays=measured_count)
            if measured_count >= 2 and active and not cancel.exists():
                # Fresh successful replays only. Elapsed time for aliases and prior launches is not a sample.
                waves = ceil((len(items) - len(results)) / schedule["workers"])
                state.update(eta_seconds=waves * measured_seconds / measured_count)
            save_batch(path, state)
            if not active:
                break
            done, _ = wait(active, timeout=0.25, return_when=FIRST_COMPLETED)
            for future in done:
                cursor = active.pop(future)
                if cursor["date"] is not None:
                    state["last_decision_date"] = cursor["date"]
                row, seconds = future.result()
                results.append(row)
                if row["status"] == "completed":
                    state["completed"] += 1
                    if not row["reused_from"]:
                        measured_count += 1
                        measured_seconds += seconds
    return results, cancel.exists()


def save_batch(path, body):
    write_text_atomic(path, canonical_json(body) + "\n", mode=0o600, reject_symlink=True)


def _read(path):
    if path.resolve() != path:
        raise ValueError("Unsafe Discovery batch path")
    return json.loads(path.read_bytes())


def _store(data):
    store = data / "research_receipts" / "scans"
    if store.resolve() != store:
        raise ValueError("Unsafe Discovery batch storage")
    return store


def _reserved(data, run):
    for path in (data / "research_runs" / run, data / "research_receipts" / f"{run}.json"):
        if path.exists() or path.is_symlink():
            raise ValueError("Existing research run or receipt: select a fresh --run")


@contextmanager
def batch_session(data, plan, cycle_id, resume):
    """One writer per workspace, so concurrent launches cannot multiply the host budget."""
    store = _store(data)
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    lease = store / ".scheduler.lease"
    if lease.is_symlink():
        raise ValueError("Unsafe Discovery lease")
    with lease.open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Discovery scheduler already active; query progress before resuming") from None
        batch = plan["batch"]
        directory = data / "research_runs" / batch
        path = store / f"{batch}.json"
        if resume:
            state = _read(path)
            if (state["plan_digest"] != digest(plan) or state["cycle_id"] != cycle_id
                    or digest(_read(directory / "plan.json")) != digest(plan)):
                raise ValueError("Changed Discovery plan or cycle; restore exact inputs or start a new --run")
        else:
            if path.exists() or path.is_symlink():
                raise ValueError("Existing Discovery batch; use --resume or a new --run")
            for item in plan["variants"]:
                _reserved(data, item["research_run"])
            directory.mkdir(mode=0o700)
            save_batch(directory / "plan.json", plan)
            state = {
                "batch": batch, "batch_id": uuid4().hex, "cycle_id": cycle_id, "plan_digest": digest(plan),
                "scope": plan["scope"], "data_kind": plan["data_kind"], "strategy_id": plan["strategy_id"],
                "state": "interrupted", "completed": 0, "current": [], "attempt": 0,
                "runs": [item["research_run"] for item in plan["variants"]],
            }
            save_batch(path, state)
        marker = path.with_suffix(".lease")
        if marker.is_symlink():
            raise ValueError("Unsafe Discovery batch lease")
        with marker.open("a+b") as current:
            fcntl.flock(current, fcntl.LOCK_EX)
            state.update(started_at=datetime.now(UTC).isoformat())
            yield state, path


def remaining(data, plan, state, recover):
    """Restore from committed operator receipts even if the process died before its summary."""
    done, waiting = {}, []
    for index, (item, run) in enumerate(zip(plan["variants"], state["runs"], strict=True)):
        base = item["research_run"]
        if run != base and not re.fullmatch(base + r"_retry_[0-9]+", run):
            raise ValueError("Invalid Discovery retry name")
        receipt = data / "research_receipts" / f"{run}.json"
        if receipt.exists():
            done[run] = recover({**item, "research_run": run})
            continue
        folder = data / "research_runs" / run
        outcome = data / "research_runs" / plan["batch"] / f"{run}.json"
        if folder.exists() or outcome.exists():
            if outcome.exists() and _read(outcome).get("status") == "completed":
                raise ValueError("Missing committed Discovery receipt; restore the original or start a new --run")
            # Leave diagnostics and uncommitted ledgers intact.
            run = f"{base}_retry_{state['attempt'] + 1}"
            state["runs"][index] = run
        _reserved(data, run)
        waiting.append({**item, "research_run": run})
    return done, waiting


def _progress(data, path, cancel):
    from prajna_core.data.research_cycles import find_runs

    state = _read(path)
    runs = state.pop("runs")
    if state["batch"] != path.stem or not re.fullmatch("[a-z0-9_-]+", path.stem):
        raise ValueError("Invalid Discovery batch")
    if state["state"] == "running":
        lease = path.with_suffix(".lease")
        if lease.is_symlink():
            raise ValueError("Unsafe Discovery lease")
        with lease.open("rb") as current:
            try:
                fcntl.flock(current, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                if _stop(path, state).exists():
                    state.update(state="cancel_requested")
            else:
                # A dead launcher cannot report completion. A receipt can have been
                # committed just before it died, ahead of the last progress checkpoint.
                complete = 0
                for run in runs:
                    if (data / "research_receipts" / f"{run}.json").exists():
                        records = find_runs(data, state["strategy_id"], run=run)["runs"]
                        if len(records) == 1 and records[0].get("batch_id") == state["batch_id"]:
                            complete += 1
                state.update(state="interrupted", completed=complete, current=[], eta_seconds=None)
    if cancel:
        if state["state"] not in ("running", "cancel_requested"):
            raise ValueError("Only an active Discovery batch can be cancelled")
        save_batch(_stop(path, state), {key: state[key] for key in ("batch", "scope", "data_kind", "attempt")})
        return {"status": "cancel_requested", "batch": state["batch"]}
    return {"status": "progress", **state, "count": len(runs)}


def batch_progress(data, batch=None, *, cancel=False):
    store = _store(data)
    if batch is None and not cancel:
        history = [_progress(data, path, False) for path in store.glob("*.json")]
        return {"status": "progress", "batches": sorted(history, key=lambda item: item.get("started_at", ""), reverse=True)}
    if not batch or not re.fullmatch("[a-z0-9_-]+", batch):
        raise ValueError("Select a Discovery --batch by name")
    return _progress(data, store / f"{batch}.json", cancel)
