"""Shared, operator-only queue for pinned pack updates. Never a market version index."""

import fcntl
import json
import sqlite3
import stat
from argparse import Namespace
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.acquisition_progress import AcquisitionCancelled, lease_active
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.etf_increment import ETF_JOB, etf_batch, etf_job_request, revalidate_etf_job
from prajna_core.data.init_packs import update_selection
from prajna_core.data.market_versions import market_lake, read_version_manifest, require_range_input
from prajna_core.data.update_packs import update_pack

_SCOPE = {"scope": "pack_update_job", "formal_validation_eligible": False}


@contextmanager
def _queue(root):
    lake = market_lake(root)
    db = lake / "updates.sqlite"
    lease = lake / ".updates.lease"
    for path in (
        lease,
        db,
        *(lake / f"updates.sqlite-{suffix}" for suffix in ("journal", "wal", "shm")),
    ):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue  # SQLite's transient rollback journal can disappear between calls.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Unsafe market update queue")
    try:
        with closing(sqlite3.connect(db, timeout=3)) as conn:
            conn.row_factory = sqlite3.Row
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS jobs(
                    job_id TEXT PRIMARY KEY, fingerprint TEXT, plan TEXT, state TEXT,
                    attempt INTEGER DEFAULT 0, report TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS active ON jobs(fingerprint) WHERE report IS NULL;
                CREATE TABLE IF NOT EXISTS subscribers(
                    subscription TEXT PRIMARY KEY, job_id TEXT, trigger TEXT, due TEXT, cancelled INTEGER DEFAULT 0);
                CREATE INDEX IF NOT EXISTS participants ON subscribers(job_id,cancelled);
            """)
            yield conn, lease
    except sqlite3.Error as error:
        raise RuntimeError(f"Update queue unavailable: {error}") from error


def _request(roots, args):
    if args.etf_handoff:
        return etf_job_request(roots, args)
    root = roots.data
    base = read_version_manifest(root, args.base)
    require_range_input(base)
    args.catalog = args.catalog.parent.resolve() / args.catalog.name
    fingerprint, kind, _ = update_selection(Namespace(**{**vars(args), "pack": [args.pack]}))
    if kind != base["data_kind"]:
        raise ValueError("Incompatible snapshot data kind")
    return {
        **_SCOPE,
        "data_kind": base["data_kind"],
        "base": args.base,
        "catalog": str(args.catalog),
        "catalog_sha256": fingerprint,
        "pack": args.pack,
        "as_of": settlement_bound(args.as_of)[0].isoformat(),
        "monthly": args.monthly,
        "recheck": args.recheck,
        "timeout": 5.0 if args.timeout is None else args.timeout,
        "collector_port": args.collector_port,
    }


def _subscribe(conn, plan, trigger, due):
    key, subscription = digest(plan), uuid4().hex
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT job_id FROM jobs WHERE fingerprint=? AND report IS NULL", (key,)
        ).fetchone()
        if row:
            job = row["job_id"]
            if (
                conn.execute(
                    "SELECT count(*) FROM subscribers WHERE job_id=? AND NOT cancelled", (job,)
                ).fetchone()[0]
                >= 128
            ):
                raise ValueError("Too many subscribers for this job")
        else:
            if conn.execute("SELECT count(*) FROM jobs WHERE report IS NULL").fetchone()[0] >= 128:
                raise ValueError("Update queue full; wake or cancel pending requests")
            job = uuid4().hex
            conn.execute(
                "INSERT INTO jobs(job_id,fingerprint,plan,state) VALUES(?,?,?,'queued')",
                (job, key, canonical_json(plan)),
            )
        conn.execute(
            "INSERT INTO subscribers(subscription,job_id,trigger,due) VALUES(?,?,?,?)",
            (subscription, job, trigger, due),
        )
    return job, subscription


def _status(conn, lease, subscription, cancel=False):
    with conn:
        if cancel:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT *, (SELECT count(*) FROM subscribers s WHERE s.job_id=j.job_id AND NOT s.cancelled) AS subscribers
            FROM jobs j JOIN subscribers USING(job_id) WHERE subscription=?
        """,
            (subscription,),
        ).fetchone()
        if not row:
            raise ValueError("Unknown update subscription")
        job, count, state = row["job_id"], row["subscribers"], row["state"]
        if state in ("running", "publishing") and not lease_active(lease):
            state = "interrupted"
        if cancel and not row["cancelled"]:
            if row["report"]:
                raise ValueError("Job already finished")
            conn.execute("UPDATE subscribers SET cancelled=1 WHERE subscription=?", (subscription,))
            count -= 1
            if not count:
                conn.execute(
                    "UPDATE jobs SET state='cancelled', report='{}' WHERE job_id=?", (job,)
                )
            elif state == "running" and not _due(conn, job):
                conn.execute("UPDATE jobs SET state='queued' WHERE job_id=?", (job,))
            if state == "publishing" and not _due(conn, job):
                raise ValueError("Publication in progress; cannot stop the final due subscription")
        cancelled = row["cancelled"] or cancel
        plan = json.loads(row["plan"])
        if digest(plan) != row["fingerprint"]:
            raise ValueError("Update request digest mismatch")
        result = {} if cancelled else json.loads(row["report"] or "{}")
        return {
            **_SCOPE,
            "data_kind": plan["data_kind"],
            "pack": plan["pack"],
            "base": plan["base"],
            "status": "progress",
            **result,
            "subscription": subscription,
            "trigger": row["trigger"],
            "scheduled_at": row["due"] or None,
            "as_of": plan["as_of"],
            **({"job_until": plan["job_until"], "approval_id": plan["approval_id"]}
               if plan["scope"] == ETF_JOB else {"catalog_sha256": plan["catalog_sha256"]}),
            "job_id": job,
            "state": "cancelled" if cancelled else state,
            "subscribers": count,
            "attempt": row["attempt"],
        }


def _due(conn, job):
    return conn.execute(
        """
        SELECT 1 FROM subscribers WHERE job_id=? AND NOT cancelled AND due<=? LIMIT 1
    """,
        (job, datetime.now(UTC).isoformat()),
    ).fetchone()


def _run(roots, conn, job, run_etf):
    def checkpoint(*, publishing=False):
        # Serialize the last cancellation with the publication decision.
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if not _due(conn, job):
                raise AcquisitionCancelled
            if publishing:
                conn.execute("UPDATE jobs SET state='publishing' WHERE job_id=?", (job,))

    with conn:
        conn.execute("BEGIN IMMEDIATE")
        claim = conn.execute(
            "SELECT plan,fingerprint FROM jobs WHERE job_id=? AND report IS NULL", (job,)
        ).fetchone()
        if not claim or not _due(conn, job):
            return None
        conn.execute("UPDATE jobs SET state='running',attempt=attempt+1 WHERE job_id=?", (job,))
    plan = json.loads(claim["plan"])
    try:
        if digest(plan) != claim["fingerprint"]:
            raise ValueError("Update request digest mismatch")
        if plan["scope"] == ETF_JOB:
            result = run_etf(plan, checkpoint)
        else:
            args = Namespace(**plan, profile=None)
            args.catalog = Path(args.catalog)
            result = update_pack(roots.data, args, checkpoint=checkpoint)
    except AcquisitionCancelled:
        state = conn.execute("SELECT state FROM jobs WHERE job_id=?", (job,)).fetchone()[0]
        return {"job_id": job, "data_kind": plan["data_kind"], "state": state}
    except (ValueError, OSError, RuntimeError) as error:
        message = "Invalid or expired ETF job evidence" if plan["scope"] == ETF_JOB else str(error)
        result = {"status": "error", "error": message, "stage": "update-packs"}
    with conn:
        conn.execute(
            "UPDATE jobs SET state=?,report=? WHERE job_id=? AND report IS NULL AND state!='queued'",
            (result["status"], canonical_json(result), job),
        )
        state = conn.execute("SELECT state FROM jobs WHERE job_id=?", (job,)).fetchone()[0]
    return {"job_id": job, "data_kind": plan["data_kind"], "state": state}


def _dispatch(roots, conn, lease, target=None, limit=8):
    # One nonblocking process lease per data root. A killed worker releases it;
    # its unfinished job is eligible again. No SQLite transaction spans I/O.
    with lease.open("a+b") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**_SCOPE, "status": "progress", "busy": True, "processed": 0}
        with conn:
            # An earlier worker cannot still own a job under this lease.
            conn.execute(
                "UPDATE jobs SET state='interrupted' WHERE report IS NULL AND state IN ('running','publishing')"
            )
        jobs = conn.execute(
            """
            SELECT job_id FROM jobs WHERE report IS NULL AND (? IS NULL OR job_id=?)
            AND EXISTS(SELECT 1 FROM subscribers WHERE job_id=jobs.job_id AND NOT cancelled AND due<=?)
            ORDER BY rowid LIMIT ?
        """,
            (target, target, datetime.now(UTC).isoformat(), limit),
        ).fetchall()
        run_etf = etf_batch(roots)
        results = [r for job in jobs if (r := _run(roots, conn, job[0], run_etf))]
    remaining = conn.execute(
        """
        SELECT count(*) FROM jobs WHERE report IS NULL AND EXISTS(
            SELECT 1 FROM subscribers WHERE job_id=jobs.job_id AND NOT cancelled AND due<=?)
    """,
        (datetime.now(UTC).isoformat(),),
    ).fetchone()[0]
    ok = all(r["state"] == "completed" for r in results)
    return {
        **_SCOPE,
        "status": "completed" if ok else "partial",
        "processed": len(results),
        "remaining": remaining,
        "jobs": results,
    }


def manage_updates(roots, args):
    with _queue(roots.data) as (conn, lease):
        if args.command == "update-packs":
            due = ""
            trigger = args.trigger or "on-demand"
            if args.schedule_at is not None:
                due = settlement_bound(args.schedule_at)[0].astimezone(UTC).isoformat()
                trigger = "scheduled"
            job, subscription = _subscribe(conn, _request(roots, args), trigger, due)
            if not args.enqueue and not due:
                _dispatch(roots, conn, lease, job)
            return _status(conn, lease, subscription)
        if args.operation == "wake":
            if args.subscription is not None:
                raise ValueError("wake does not take --subscription")
            if args.limit is not None and not 1 <= args.limit <= 8:
                raise ValueError("Wake limit must be 1 to 8")
            return _dispatch(roots, conn, lease, limit=args.limit or 8)
        if args.limit is not None:
            raise ValueError("--limit applies only to wake")
        if args.operation == "list":
            if args.subscription is not None:
                raise ValueError("list does not take --subscription")
            rows = conn.execute("""
                SELECT subscription,job_id,trigger,due,state,attempt,plan FROM subscribers
                JOIN jobs USING(job_id) WHERE NOT cancelled
                ORDER BY subscribers.rowid DESC LIMIT 128
            """).fetchall()
            tasks = []
            for row in rows:
                info = dict(row)
                info["scheduled_at"] = info.pop("due") or None
                plan = json.loads(info.pop("plan"))
                if info["state"] in ("running", "publishing") and not lease_active(lease):
                    info["state"] = "interrupted"
                tasks.append(
                    {
                        **info,
                        "pack": plan["pack"],
                        "data_kind": plan["data_kind"],
                        "as_of": plan["as_of"],
                    }
                )
            return {**_SCOPE, "status": "progress", "subscriptions": tasks}
        if args.operation == "resume":
            row = conn.execute(
                """
                SELECT * FROM subscribers JOIN jobs USING(job_id) WHERE subscription=?
            """,
                (args.subscription,),
            ).fetchone()
            if not row or not (row["cancelled"] or row["state"] in ("error", "partial")):
                raise ValueError(
                    "Resume a cancelled, failed or partial subscription; wake interrupted jobs"
                )
            plan = json.loads(row["plan"])
            if digest(plan) != row["fingerprint"]:
                raise ValueError("Update request digest mismatch")
            if plan["scope"] == ETF_JOB:
                revalidate_etf_job(roots, plan)
            else:
                require_range_input(read_version_manifest(roots.data, plan["base"]))
            _, sub = _subscribe(conn, plan, row["trigger"], row["due"])
            return _status(conn, lease, sub)
        return _status(conn, lease, args.subscription, cancel=args.operation == "cancel")
