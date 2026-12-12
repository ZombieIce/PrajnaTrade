"""Prepare pinned generations side by side; activate only after installation succeeds."""

import os
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp

from .migration import ManifestEdit
from .roots import WorkspaceRoots

CLIENTS = (".agents", ".github")
BASE_SKILLS = ("prajna-data", "prajna-research", "prajna-define")
V2_SKILLS = (*BASE_SKILLS, "prajna-validation", "prajna-shadow")
RETRO = "prajna-retro"
LEGACY = "prajnatrade-research"


def safe_directory(path: Path) -> None:
    for parent in (path, *path.parents):
        if parent.is_symlink():
            # /var -> /private/var is an OS alias on macOS, not a workspace link.
            if parent == Path("/var"):
                continue
            raise ValueError(
                f"Workspace paths cannot contain symlinks: {parent}; "
                "select a direct, owner-managed directory"
            )
        if parent.exists() and not parent.is_dir():
            raise ValueError(f"Path conflict: expected directory: {parent}")


def release_directory(roots: WorkspaceRoots) -> Path:
    releases = roots.state_path.parent / "releases"
    safe_directory(releases)
    for private in (roots.data, roots.strategies):
        if releases.resolve().is_relative_to(private.resolve()) or private.resolve().is_relative_to(releases.resolve()):
            raise ValueError(f"Release directory {releases} must be separate from private assets: {private}")
    if releases.resolve().is_relative_to(roots.platform.resolve()):
        raise ValueError(f"Release directory {releases} cannot be inside the current checkout")
    if releases.exists() and (releases.stat().st_uid != os.geteuid() or releases.stat().st_mode & 0o077):
        raise ValueError(f"Review owner and permissions of {releases}; expected 0700")
    return releases


def stage(roots: WorkspaceRoots, revision: str) -> WorkspaceRoots:
    releases = release_directory(roots)
    releases.mkdir(mode=0o700, exist_ok=True)
    directory = Path(mkdtemp(prefix=f"{revision}-", dir=releases))
    return replace(roots, platform=directory / "PrajnaTrade", environment=directory / ".venv")


def registrations(roots: WorkspaceRoots, state: dict, retro: bool) -> tuple[tuple[str, ...], dict]:
    """Only the exact relative link created by setup is a managed registration."""
    registered = state["installation"].get("skills")
    if registered is not None and (
        not isinstance(registered, list) or any(not isinstance(name, str) for name in registered)
    ):
        raise ValueError(f"Invalid skill registrations: {roots.state_path}")
    old = roots.platform / ".github/skills"
    # Pre-allowlist versions installed every available skill in both clients.
    managed = {}
    for client in CLIENTS:
        directory = roots.root / client / "skills"
        safe_directory(directory)
        for name in (*V2_SKILLS, RETRO, LEGACY):
            link = directory / name
            saved = (old / name / "SKILL.md").is_file() if registered is None else name in registered
            target = os.path.relpath(old / name, directory)
            if saved and link.is_symlink() and os.readlink(link) == target:
                managed[link] = target
    retro = retro or RETRO in (registered or ()) or any(link.name == RETRO for link in managed)
    names = (*V2_SKILLS, RETRO) if retro else V2_SKILLS
    changes = dict(managed)
    for client in CLIENTS:
        for name in names:
            link = roots.root / client / "skills" / name
            if link not in managed and (link.is_symlink() or link.exists()):
                raise ValueError(f"Skill path conflict: {link}; preserve user registration")
            changes[link] = managed.get(link)
    return names, changes


def atomic_write(path: Path, data: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(data)
    os.replace(stream.name, path)


def _restore(link: Path, before: str | None, after: str | None) -> None:
    if after is not None:
        if not link.is_symlink() or os.readlink(link) != after:
            raise ValueError(f"Registration changed during upgrade; review manually: {link}")
        link.unlink()
    if before is not None:
        link.symlink_to(before, target_is_directory=True)


def activate(
    previous: WorkspaceRoots, staged: WorkspaceRoots, changes: dict, before: bytes, after: bytes,
    edits: list[ManifestEdit],
) -> None:
    with ExitStack() as undo:
        for link, old in changes.items():
            safe_directory(link.parent)
            link.parent.mkdir(parents=True, exist_ok=True)
            if old is not None:
                if not link.is_symlink() or os.readlink(link) != old:
                    raise ValueError(f"Registration changed during upgrade: {link}")
                link.unlink()
                undo.callback(_restore, link, old, None)
            if link.name != LEGACY:
                target = os.path.relpath(staged.platform / ".github/skills" / link.name, link.parent)
                link.symlink_to(target, target_is_directory=True)
                undo.callback(_restore, link, None, target)
        for edit in edits:
            safe_directory(edit.path.parent)
            edit.check()
            atomic_write(edit.path, edit.replacement)
            undo.callback(atomic_write, edit.path, edit.package.sources["manifest.yaml"])
        if previous.state_path.read_bytes() != before:
            raise ValueError(f"Workspace state changed during upgrade: {previous.state_path}")
        atomic_write(previous.state_path, after)
        undo.pop_all()
