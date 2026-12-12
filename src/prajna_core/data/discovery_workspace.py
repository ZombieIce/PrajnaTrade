"""Fail-closed Discovery process identity using the macOS kernel sandbox."""

import ctypes.util
import json
import re
import subprocess
import sys
import sysconfig
import tempfile
from dataclasses import dataclass
from pathlib import Path

from prajna_core.knowledge.models import SCOPES


class DiscoveryIsolationError(RuntimeError):
    """No research code may run without the OS boundary."""


class DiscoveryPreflightError(DiscoveryIsolationError):
    """The trusted bootstrap failed before calling the research script."""

    def __init__(self, message: str, *, unavailable: bool = False):
        super().__init__(message)
        self.unavailable = unavailable


@dataclass(frozen=True)
class DiscoveryWorkspace:
    dev_snapshots: Path
    research_run: Path
    published: Path
    scope: str
    data_kind: str
    snapshot_id: str | None = None

    @property
    def development_grant(self) -> Path:
        """Limit operator-selected runs to one Development projection."""
        if self.snapshot_id is None:
            return self.dev_snapshots
        if not re.fullmatch(r"[0-9a-f]{64}", self.snapshot_id):
            raise ValueError("Invalid Development snapshot ID")
        path = self.dev_snapshots / self.snapshot_id
        if path.is_symlink() or not path.is_dir() or path.resolve() != path:
            raise ValueError("Development snapshot must be a direct directory")
        return path

    @property
    def recall_partition(self) -> Path:
        """The only Recall projection directory this Discovery run may read."""
        return self.published / self.scope / self.data_kind

    def __post_init__(self) -> None:
        if self.scope not in SCOPES or self.data_kind != self.scope:
            raise ValueError("Discovery must be granted exactly one Recall partition")
        for field in ("dev_snapshots", "research_run", "published"):
            path = getattr(self, field).resolve(strict=True)
            if not path.is_dir():
                raise ValueError(f"{field} must be a directory")
            if any((parent / ".git").exists() for parent in (path, *path.parents)):
                raise ValueError("Discovery data and research must be outside Git")
            object.__setattr__(self, field, path)
        if self.dev_snapshots.name != "dev_snapshots":
            raise ValueError("Development root must be dev_snapshots")
        _ = self.development_grant
        if self.research_run.parent.name != "research_runs":
            raise ValueError("Grant only an own run beneath research_runs")
        if self.published.name != "published" or self.published.parent.name != "knowledge":
            raise ValueError("Recall must be knowledge/published, never knowledge/store")
        roots = (self.dev_snapshots, self.research_run, self.published)
        for index, first in enumerate(roots):
            for second in roots[index + 1:]:
                if first.is_relative_to(second) or second.is_relative_to(first):
                    raise ValueError("Discovery workspace grants must not overlap")
        # The partition may not be published yet; it must still never escape published/.
        if not self.recall_partition.resolve().is_relative_to(self.published):
            raise ValueError("Recall partition must stay inside knowledge/published")


_WORKER = r"""
import ctypes
import errno
import json
import sys

request = json.loads(sys.stdin.buffer.read())
library = ctypes.CDLL(request["library"])
install = library.sandbox_init
install.argtypes = [ctypes.c_char_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_char_p)]
install.restype = ctypes.c_int
error = ctypes.c_char_p()
if install(request["profile"].encode(), 0, ctypes.byref(error)) != 0:
    raise SystemExit(request["install_failure"])
try:
    open(request["canary"], "rb").read()
except OSError as denied:
    if denied.errno not in (errno.EACCES, errno.EPERM):
        raise RuntimeError("Discovery sandbox preflight failed") from denied
else:
    raise RuntimeError("Discovery sandbox preflight failed: protected read allowed")
# Use the same pinned platform checkout as the operator, not an unrelated
# wheel that happens to be installed in the reused workspace environment.
sys.path.insert(0, request["source_root"])
sys.path.extend(request["python_paths"])
sys.dont_write_bytecode = True
namespace = {"__name__": "__main__"}
if request["snapshot"] is not None:
    namespace["DEV_SNAPSHOT"] = request["snapshot"]
# The trusted bootstrap speaks first. Never infer a failed preflight from
# exception text or exit codes that can also be produced by research code.
sys.stderr.write(request["ready"])
sys.stderr.flush()
exec(compile(request["source"], "<discovery>", "exec"), namespace)
"""


def run_discovery(
    source: str, *, workspace: DiscoveryWorkspace, timeout: float = 30,
) -> subprocess.CompletedProcess[str]:
    """Run Python research with RO Dev/Recall, own-run RW, and no credentials/network.

    Unsupported platforms and failed sandbox installation raise, with no ordinary
    subprocess fallback. The policy also denies process creation and execution.
    """
    if sys.platform != "darwin" or not (library := ctypes.util.find_library("sandbox")):
        raise DiscoveryPreflightError("Discovery OS isolation unavailable", unavailable=True)
    # Resolve again immediately before granting paths, not only at construction.
    workspace = DiscoveryWorkspace(
        dev_snapshots=workspace.dev_snapshots,
        research_run=workspace.research_run, published=workspace.published,
        scope=workspace.scope, data_kind=workspace.data_kind, snapshot_id=workspace.snapshot_id,
    )
    recall = workspace.recall_partition.resolve()
    development = workspace.development_grant
    python_paths = sorted({
        str(Path(value).resolve()) for key, value in sysconfig.get_paths().items()
        if key in {"stdlib", "platstdlib", "purelib", "platlib"}
    })
    source_root = Path(__file__).resolve().parents[2]
    read_roots = [Path("/System/Library"), Path("/usr/lib"), *map(Path, python_paths)]
    code = source_root / "prajna_core"
    for grant in (workspace.dev_snapshots, workspace.research_run, workspace.published):
        if any(grant.is_relative_to(root) or root.is_relative_to(grant) for root in read_roots):
            raise ValueError("Workspace grants must not overlap interpreter libraries")
    rules = [
        "(version 1)", "(deny default)", "(deny network*)",
        "(deny process-fork)", "(deny process-exec)",
        "(allow system-info)", "(allow sysctl-read)",
    ]
    for root in (*read_roots, code, development, recall):
        rules.append(f"(allow file-read* (subpath {json.dumps(str(root))}))")
    ancestors = {
        parent for root in (
            *read_roots, code, development, recall, workspace.research_run,
        ) for parent in root.parents
    }
    for parent in sorted(ancestors):
        rules.append(f"(allow file-read-metadata (literal {json.dumps(str(parent))}))")
    rules.extend([
        f"(allow file-read* (literal {json.dumps(str(source_root))}))",
        '(allow file-read* (literal "/dev/urandom") (literal "/dev/random"))',
        f"(allow file-read* file-write* (subpath {json.dumps(str(workspace.research_run))}))",
    ])
    with tempfile.TemporaryDirectory(prefix="prajna-discovery-preflight-") as directory:
        canary = Path(directory) / "protected"
        canary.write_text("synthetic isolation canary", encoding="ascii")
        ready = "discovery-isolation-ready\n"
        request = {
            "ready": ready, "install_failure": 78,
            "library": library, "profile": "".join(rules), "source": source,
            "canary": str(canary), "python_paths": python_paths, "source_root": str(source_root),
            "snapshot": str(development) if workspace.snapshot_id is not None else None,
        }
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-c", _WORKER],
                input=json.dumps(request), text=True, capture_output=True,
                cwd=workspace.research_run, env={"PYTHONHASHSEED": "0", "TZ": "UTC"},
                close_fds=True, timeout=timeout, check=True,
            )
        except subprocess.CalledProcessError as error:
            if not error.stderr.startswith(ready):
                if error.returncode == request["install_failure"]:
                    raise DiscoveryPreflightError(
                        "Discovery OS isolation unavailable: sandbox installation failed", unavailable=True,
                    ) from error
                raise DiscoveryPreflightError("Discovery isolation permission probe failed") from error
            raise DiscoveryIsolationError(
                f"Discovery process failed ({error.returncode}): {error.stderr.removeprefix(ready)}",
            ) from error
        except subprocess.TimeoutExpired as error:
            if not (error.stderr or b"").startswith(ready.encode()):
                raise DiscoveryPreflightError("Discovery isolation preflight timed out") from error
            raise DiscoveryIsolationError("Discovery process exceeded its timeout") from error
        if not result.stderr.startswith(ready):
            raise DiscoveryPreflightError("Discovery isolation failed: no bootstrap confirmation")
        result.stderr = result.stderr.removeprefix(ready)
        return result
