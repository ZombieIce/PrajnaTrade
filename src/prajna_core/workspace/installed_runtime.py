"""Evidence for an installed research runtime, not an execution authorization."""

import csv
import sys
from base64 import urlsafe_b64encode
from hashlib import file_digest, sha256
from importlib.metadata import distributions
from importlib.resources import files
from pathlib import Path, PurePosixPath
from sysconfig import get_path

from prajna_core.contracts.schema import digest

from .roots import read_workspace_state
from .setup import owner_workspace_reference, verified_discovery_entry


def _dependency_evidence(prefix, *, synthetic):
    """Verify package-contained wheel payloads; a valid RECORD alone is not byte evidence."""
    paths = sorted({str(Path(get_path(key)).resolve()) for key in ("purelib", "platlib")})
    installed = {}
    for distribution in distributions(path=paths):
        name = distribution.metadata["Name"].lower().replace("_", "-")
        if name == "prajnatrade":
            continue  # Independently measure both actual project source trees below.
        record = distribution.read_text("RECORD")
        if name in installed or not record:
            raise ValueError(f"Missing or ambiguous installed dependency evidence: {name}")
        # Repacked synthetic fixture wheels can lack historical wheel hashes. Their
        # actual bytes are still pinned before/after a synthetic run, never real evidence.
        content = {}
        # importlib's files view can omit missing entries. Read the recorded
        # inventory itself so a missing file never passes verification.
        for filename, recorded_hash, _ in csv.reader(record.splitlines()):
            item = PurePosixPath(filename)
            if ("__pycache__" in item.parts or ".." in item.parts or item.suffix in (".pyc", ".pyo")
                    or item.name in {"RECORD", "INSTALLER", "REQUESTED", "direct_url.json", "uv_cache.json"}):
                continue
            path = Path(distribution.locate_file(filename))
            mode, _, expected = recorded_hash.partition("=")
            if (item.is_absolute() or not path.is_file() or path.is_symlink()
                    or not path.resolve().is_relative_to(prefix) or filename in content
                    or (mode != "sha256" and not (synthetic and recorded_hash == ""))):
                raise ValueError(f"Unverifiable installed dependency payload: {name}")
            with path.open("rb") as stream:
                actual = urlsafe_b64encode(file_digest(stream, "sha256").digest()).decode().rstrip("=")
            if recorded_hash and actual != expected:
                raise ValueError(f"Installed dependency payload differs from its RECORD: {name}")
            content[filename] = actual
        if not content:
            raise ValueError(f"No verified installed dependency payload: {name}")
        installed[name] = {"version": distribution.version, "content": digest(content)}
    if not installed:
        raise ValueError("No verified installed dependency stack")
    return installed


def _installed_runtime_digest(*, synthetic):
    """Measure actual installed project bytes, including worker and legacy matching code."""
    package_contents = {}
    prefix = Path(sys.prefix).resolve()
    for name in ("prajna_core", "prajnatrade"):
        root = Path(str(files(name)))
        if not root.is_dir() or not root.resolve().is_relative_to(prefix):
            raise ValueError("ETF Validation requires the installed PrajnaTrade package")
        package_contents[name] = content = {}
        for item in sorted(root.rglob("*")):
            relative = item.relative_to(root)
            if "__pycache__" in relative.parts or item.suffix in (".pyc", ".pyo"):
                continue
            if item.is_symlink():
                raise ValueError("Unexpected link in installed PrajnaTrade runtime")
            if item.is_file():
                content[relative.as_posix()] = sha256(item.read_bytes()).hexdigest()
    return digest({
        "python": sys.version, "interpreter": sha256(Path(sys.executable).read_bytes()).hexdigest(),
        "packages": package_contents, "dependencies": _dependency_evidence(prefix, synthetic=synthetic),
    })


def validation_runtime_pin(roots, data_kind):
    """Proof of a checked, actual runtime, shared by Discovery and its operator handoff."""
    state = read_workspace_state(roots.root)
    if Path(sys.prefix).resolve() != roots.environment.resolve():
        raise ValueError("Run ETF Validation from this workspace's pinned installation")
    if data_kind not in {"real", "synthetic"}:
        raise ValueError("Unknown runtime provenance")
    verified_discovery_entry(roots, state)
    return {
        "runtime_sha256": _installed_runtime_digest(synthetic=data_kind == "synthetic"),
        "revision": state["revision"], "workspace_ref": owner_workspace_reference(roots),
    }
