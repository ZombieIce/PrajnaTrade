"""Resolve the outer workspace without changing registry or V1 defaults."""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from unicodedata import normalize

STATE_PATH = Path(".prajna/workspace.json")


@dataclass(frozen=True)
class WorkspaceRoots:
    root: Path
    platform: Path
    strategies: Path
    data: Path
    environment: Path

    @property
    def state_path(self) -> Path:
        return self.root / STATE_PATH

    @property
    def python(self) -> Path:
        return self.environment / "bin/python"

    def to_json(self) -> dict[str, str]:
        return {
            name: str(getattr(self, name))
            for name in ("platform", "strategies", "data", "environment")
        }


def contains_root(parent: Path, path: Path) -> bool:
    """Include physical aliases and planned roots, without creating either path."""
    parent, path = parent.resolve(), path.resolve()
    if path.is_relative_to(parent):
        return True
    if parent.exists():
        # resolve() need not canonicalize the spelling on case-insensitive volumes.
        return any(p.exists() and p.samefile(parent) for p in (path, *path.parents))

    # Two not-yet-created paths can share an existing ancestor under different
    # spellings. Reserve ambiguous missing suffixes, not distinct existing trees.
    base = next(p for p in parent.parents if p.exists())
    anchor = next(p for p in (path, *path.parents) if p.exists())
    if not base.samefile(anchor):
        return False

    def suffix(value: Path, root: Path) -> tuple[str, ...]:
        return tuple(normalize("NFD", part.casefold()) for part in value.relative_to(root).parts)

    prefix = suffix(parent, base)
    return suffix(path, anchor)[:len(prefix)] == prefix


def read_workspace_state(root: Path) -> dict:
    path = root / STATE_PATH
    if not path.exists():
        return {}
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError(f"Workspace metadata cannot be a symlink: {path}")
    try:
        state = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid workspace metadata at {path}: {error.msg}") from error
    if (
        not isinstance(state, dict)
        or state.get("schema_version") != 1
        or not isinstance(state.get("roots"), dict)
        or set(state["roots"]) != {"platform", "strategies", "data", "environment"}
        or any(
            not isinstance(value, str) or not Path(value).is_absolute()
            for value in state["roots"].values()
        )
        or not isinstance(state.get("repository"), str)
        or not isinstance(state.get("revision"), str)
        or not isinstance(state.get("installation", {}), dict)
    ):
        raise ValueError(f"Incompatible workspace metadata: {path}")
    return state


def resolve_workspace(
    workspace: str | Path | None = None,
    *,
    platform_root: str | Path | None = None,
    strategies_root: str | Path | None = None,
    data_root: str | Path | None = None,
) -> WorkspaceRoots:
    """CLI > PRAJNA_WORKSPACE_DIR > nearest workspace metadata > current directory.

    Relative asset overrides are relative to the outer root. Recorded roots win
    over asset environment defaults; changing an established root is refused.
    """
    selected = workspace if workspace is not None else os.environ.get("PRAJNA_WORKSPACE_DIR")
    if selected is None:
        here = Path.cwd()
        selected = next(
            (path for path in (here, *here.parents) if (path / STATE_PATH).is_file()),
            here,
        )
    root = Path(selected).expanduser().absolute()
    state = read_workspace_state(root)
    stored = state.get("roots", {})
    overrides = {
        "platform": platform_root,
        "strategies": strategies_root,
        "data": data_root,
        "environment": None,
    }
    defaults = {
        "platform": "PrajnaTrade",
        "strategies": os.environ.get("PRAJNA_STRATEGIES_DIR", "PrajnaStrategies"),
        "data": os.environ.get("PRAJNA_DATA_DIR", "PrajnaData"),
        "environment": ".venv",
    }
    paths = {}
    for name, override in overrides.items():
        path = Path(
            override if override is not None else stored.get(name, defaults[name])
        ).expanduser()
        path = path if path.is_absolute() else root / path
        if (
            override is not None
            and name in stored
            and path.resolve() != Path(stored[name]).resolve()
        ):
            raise ValueError(f"Cannot change recorded {name} root: {stored[name]} -> {path}")
        paths[name] = path
    return WorkspaceRoots(root=root, **paths)
