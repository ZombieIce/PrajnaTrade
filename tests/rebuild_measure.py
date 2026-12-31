"""Run with the installed test interpreter (-IB). One fresh process per Shadow open.

SQL counts cover Python sqlite3 (including transaction and setup statements).
History bytes are UTF-8 phase bodies returned to Python, not disk I/O.
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def run():
    from prajna import app

    metrics = dict(sql=0, usage_sql=0, history_rows=0, history_bytes=0)
    usage = re.compile(r"\busage\b", re.I)
    connect = sqlite3.connect

    def trace(statement):
        metrics["sql"] += 1
        if usage.search(statement):
            metrics["usage_sql"] += 1

    def observe(cursor, row):
        for col, value in zip(cursor.description, row, strict=True):
            if col[0] == "body" and isinstance(value, str) and '"benchmark":' in value:
                metrics["history_rows"] += 1
                metrics["history_bytes"] += len(value.encode())
        return row

    def instrument(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(trace)
        db.row_factory = observe
        return db

    sqlite3.connect = instrument
    start = time.perf_counter()
    app.main()
    metrics["main_seconds"] = round(time.perf_counter() - start, 4)
    print(json.dumps(metrics), file=sys.stderr)


def measure(operation):
    # Only the seeding process needs fixtures. The CLI subprocess never sees tests or src.
    script = Path(__file__).resolve()
    sys.path.append(str(script.parent))
    import test_rebuild_integrity

    for count in (0, 100, 1000, 5000):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = base / "account"
            vault = base / "data"
            vault.mkdir(mode=0o700)
            os.environ["PRAJNA_DATA_DIR"] = str(vault)
            day = test_rebuild_integrity._prefix(root, count)
            start = time.perf_counter()
            result = subprocess.run(
                [sys.executable, "-IB", script, "--root", root, operation, "prefix",
                 "--mode", "shadow", *(["--day", day, "--phase", "open"] if operation == "advance"
                                        else ["--stop-after-open", day])],
                cwd=root, capture_output=True, text=True, timeout=120,
            )
            elapsed = time.perf_counter() - start
            if result.returncode:
                raise RuntimeError(result.stderr)
            metrics = json.loads(result.stderr.splitlines()[-1])
            report = json.loads(result.stdout)
            rows = report["rows"]
            assert report["phases"] == count * 2 + 1 and report["data_kind"] == "synthetic"
            last = rows[-1]
            assert len(rows) == (1 if operation == "advance" else count * 2 + 1)
            assert (last["day"], last["phase"]) == (day, "open")
            nav = last["state"]["nav"]
            assert nav == ("9999.00" if count else "10000.00")
            assert metrics["sql"] > 0
            if operation == "advance":
                assert metrics["history_rows"] == metrics["history_bytes"] == 0
            print(json.dumps(dict(days=count, **metrics, process_seconds=round(elapsed, 4),
                                  nav=nav)), flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        measure("advance")
    elif sys.argv[1] == "--report":
        measure("run")
    elif sys.argv[1] == "--root":
        run()
    else:
        raise SystemExit("Run without arguments to generate synthetic prefixes")
