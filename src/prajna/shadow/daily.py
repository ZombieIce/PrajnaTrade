"""Retry only a known missing delivery from a named, offline Shadow intake."""

import fcntl
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from prajna import etf_window, stock_window
from prajna.contracts.schema import digest
from prajna.data.daily_lake import DailyLake
from prajna.data.maintenance import prepare
from prajna.data.stock_terms import open_existing_directory


def _now():
    return datetime.now(UTC)


class PendingDay(RuntimeError):
    reason = "missing_delivery"

    def __init__(self, source, retry_at):
        self.source, self.retry_at = source, retry_at
        super().__init__(f"Waiting for {source} delivery until {retry_at.isoformat()}")


def _lake(workspace):
    path = workspace / "PrajnaData"
    if stock_window._direct(path, directory=True).st_mode & 0o077:
        raise PermissionError("Expected a private data root")
    return DailyLake(path, lambda *_: False)


def prepare_day(workspace, label, *, etf=False, check_only=False):
    """Use an admitted window first. Only missing pinned packets are retryable."""
    stock_window._name(label)
    folder = "price-windows" if etf else "stock-windows"
    if os.path.lexists(workspace / ".prajna" / folder / (label + ".json")):
        return (etf_window if etf else stock_window).load_window(workspace, label, mode="shadow")
    inbox = workspace / ".prajna" / "intake"
    fd = open_existing_directory(inbox)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        plan = stock_window._control(workspace, label, "intake", 32 << 20)
        spec = plan["admission"]
        if (plan["etf"] is not etf or stock_window._mode(spec) != "shadow"
                or spec.get("expires") and datetime.fromisoformat(spec["expires"]) <= _now()):
            raise PermissionError("Unapproved daily intake")
        if check_only:
            stock_window.declaration_dates(label, spec["symbols"], spec["warmup"], spec["development"], 1,
                                           datetime.fromisoformat(spec["approved"]),
                                           datetime.fromisoformat(spec["expires"]) if spec.get("expires") else None,
                                           spec["data_kind"], spec.get("study"))
            return
        items = {digest(item): item for item in plan["deliveries"] if "path" in item}
        if any(Path(item["path"]).is_absolute() or ".." in Path(item["path"]).parts
               for item in items.values()):
            raise PermissionError("Expected local intake paths")
        gaps = {}
        if items and os.path.lexists(workspace / "PrajnaData"):
            with _lake(workspace).connect() as db:
                if ("daily_gaps",) in db.execute("show tables").fetchall():
                    for key, delay, until in db.execute(
                            "select id,delay,retry_at from daily_gaps where id in (select unnest(?))",
                            [list(items)]).fetchall():
                        item = items[key]
                        if until > _now() and not os.path.lexists(inbox / item["path"]):
                            raise PendingDay(item["kind"], until)
                        gaps[key] = delay
        try:
            window = prepare(workspace, label, mode="shadow", etf=etf)
        except FileNotFoundError as error:
            missing = next((k for k, item in items.items()
                            if error.filename and inbox / item["path"] == Path(error.filename)), None)
            if not missing:
                raise
            plan.check()
            delay = min(1800, gaps.get(missing, 15) * 2)
            until = _now() + timedelta(seconds=delay)
            lake = _lake(workspace)
            with lake.writer(), lake.connect() as db:
                db.execute("begin")
                db.execute("create table if not exists daily_gaps (id varchar, delay integer, retry_at timestamptz)")
                db.execute("delete from daily_gaps where id=?", [missing])
                db.execute("insert into daily_gaps values (?, ?, ?)", [missing, delay, until])
                db.execute("commit")
            raise PendingDay(items[missing]["kind"], until) from None
        # Do not advance the lake snapshot between two accounts sharing this receipt.
        # A present packet bypasses its delay and a published window bypasses the inbox.
        return window
    finally:
        os.close(fd)
