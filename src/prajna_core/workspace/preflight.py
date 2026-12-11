"""Synthetic-only probes through the existing fail-closed V2 boundaries."""

import json
import sys
import tempfile
from pathlib import Path


def isolation_precheck() -> dict:
    """Never reads operator data; temporary canaries exercise actual OS policy."""
    from prajna_core.data.discovery_workspace import (
        DiscoveryIsolationError,
        DiscoveryWorkspace,
        run_discovery,
    )
    from prajna_core.registry.runner import IsolationUnavailable, RestrictedRunner

    receipt = {"scope": "synthetic", "data_kind": "synthetic", "interpreter": sys.executable}
    with tempfile.TemporaryDirectory(prefix="prajna-setup-synthetic-") as directory:
        root = Path(directory).resolve()
        dev = root / "dev_snapshots"
        run = root / "research_runs/own"
        published = root / "knowledge/published"
        recall = published / "synthetic/synthetic"
        for path in (dev, run, recall):
            path.mkdir(parents=True)
        (dev / "canary").write_text("synthetic dev")
        (recall / "canary").write_text("synthetic recall")
        protected = [
            root / name
            for name in (
                "market_data/raw/evidence",
                "market_data/builds/full",
                "trusted_store/trailing",
                "shadow_ledgers/ledger",
                "fetch_credentials/token",
                "knowledge/store/index.sqlite",
                "knowledge/store/index.sqlite-wal",
                "knowledge/store/index.sqlite-shm",
                "knowledge/store/backup.sqlite",
                "research_runs/other/output",
                "knowledge/published/real/real/canary",
            )
        ]
        for path in protected:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("synthetic protected")
        escape = dev / "escape"
        escape.symlink_to(protected[0])
        workspace = DiscoveryWorkspace(
            dev_snapshots=dev,
            research_run=run,
            published=published,
            scope="synthetic",
            data_kind="synthetic",
        )
        source = f"""
import errno, json, socket, subprocess
from pathlib import Path
def denied(operation):
    try:
        operation()
    except OSError as error:
        assert error.errno in (errno.EACCES, errno.EPERM), error
    else:
        raise AssertionError("synthetic protected operation was allowed")
dev = Path({str(dev / "canary")!r})
recall = Path({str(recall / "canary")!r})
assert dev.read_text() == "synthetic dev"
assert recall.read_text() == "synthetic recall"
Path("result").write_text("synthetic result")
assert Path("result").read_text() == "synthetic result"
for path in {list(map(str, [*protected, escape]))!r}:
    denied(lambda: Path(path).read_bytes())
    denied(lambda: Path(path).write_text("forged"))
denied(lambda: dev.write_text("forged"))
denied(lambda: recall.write_text("forged"))
denied(lambda: socket.socket().connect(("127.0.0.1", 9)))
denied(lambda: subprocess.run(["/usr/bin/true"]))
print(json.dumps({{"permission_matrix": "passed"}}))
"""
        try:
            result = run_discovery(source, workspace=workspace)
        except DiscoveryIsolationError as error:
            unavailable = "unavailable" in str(error) or "sandbox installation failed" in str(error)
            receipt["discovery"] = {
                "status": "unavailable" if unavailable else "failed",
                "error": str(error),
            }
        else:
            if (
                json.loads(result.stdout) != {"permission_matrix": "passed"}
                or any(path.read_text() != "synthetic protected" for path in protected)
                or (run / "result").read_text() != "synthetic result"
            ):
                receipt["discovery"] = {"status": "failed", "error": "Synthetic canary mismatch"}
            else:
                receipt["discovery"] = {"status": "passed", "permission_matrix": "passed"}
    try:
        RestrictedRunner().check_available()
    except IsolationUnavailable as error:
        receipt["plugin"] = {"status": "unavailable", "error": str(error)}
    except ValueError as error:
        receipt["plugin"] = {"status": "failed", "error": str(error)}
    else:
        receipt["plugin"] = {"status": "passed"}
    statuses = {receipt[name]["status"] for name in ("discovery", "plugin")}
    receipt["status"] = (
        "failed"
        if "failed" in statuses
        else "unavailable"
        if "unavailable" in statuses
        else "passed"
    )
    if receipt["status"] == "unavailable":
        receipt["next_action"] = (
            "Run verify --require-isolation on a supported, non-nested macOS host"
        )
    return receipt
