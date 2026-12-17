"""Evidence for an installed research runtime, not an execution authorization."""

import sys
from hashlib import sha256
from importlib.metadata import distributions
from importlib.resources import files
from pathlib import Path

from prajna_core.contracts.schema import digest

from .roots import read_workspace_state
from .setup import owner_workspace_reference, verified_discovery_entry


def _installed_runtime_digest():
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
    installed = {
        d.metadata["Name"].lower().replace("_", "-"): {
            "version": d.version, "record": sha256((d.read_text("RECORD") or "").encode()).hexdigest(),
        }
        for d in distributions() if d.metadata.get("Name")
    }
    return digest({
        "python": sys.version, "interpreter": sha256(Path(sys.executable).read_bytes()).hexdigest(),
        "packages": package_contents, "dependencies": installed,
    })


def validation_runtime_pin(roots, data_kind):
    """Proof of a checked, actual runtime, shared by Discovery and its operator handoff."""
    state = read_workspace_state(roots.root)
    if data_kind != "synthetic":
        if Path(sys.prefix).resolve() != roots.environment.resolve():
            raise ValueError("Run ETF Validation from this workspace's pinned installation")
        verified_discovery_entry(roots, state)
    return {
        "runtime_sha256": _installed_runtime_digest(),
        "revision": state["revision"], "workspace_ref": owner_workspace_reference(roots),
    }

