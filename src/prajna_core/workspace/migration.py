"""Explicit editable Strategy Package migration; never inspect or edit frozen stores."""

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

from prajna_core.registry.defaults import package_defaults
from prajna_core.registry.packages import StrategyPackage, load_package, scan_packages

from .roots import WorkspaceRoots


@dataclass(frozen=True)
class ManifestEdit:
    path: Path
    package: StrategyPackage
    replacement: bytes

    def archive(self, destination: Path) -> None:
        """Archive sealed bytes, not symlinks, private Git metadata or arbitrary user files."""
        copy = destination / self.path.parent.name
        for name, data in self.package.sources.items():
            target = copy / name
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            target.write_bytes(data)
        if load_package(copy).identity() != self.package.identity():
            raise ValueError(f"Archived strategy identity mismatch: {copy}")

    def check(self) -> None:
        info = self.path.lstat()
        if (self.path.is_symlink() or self.path.parent.is_symlink()
                or info.st_uid != os.geteuid() or not info.st_mode & 0o200 or info.st_nlink != 1
                or load_package(self.path.parent).sources != self.package.sources):
            raise ValueError(f"Expected an unchanged, owner-writable editable strategy: {self.path}")


def _add_axis(source: bytes, axis: str) -> bytes:
    # Insert a single field without reserializing user comments, ordering or formatting.
    document = source.decode()
    tree = yaml.compose(document, Loader=yaml.SafeLoader)
    requirements, = (value for key, value in tree.value if key.value == "data_requirements")
    entry, = requirements.value
    offset = entry.start_mark.index
    insertion = f"date_axis: {axis}"
    if entry.flow_style:
        offset += 1
        insertion += ", "
    else:
        insertion += ("\r\n" if "\r\n" in document else "\n") + " " * entry.start_mark.column
    result = document[:offset] + insertion + document[offset:]
    expected = yaml.safe_load(document)
    expected["data_requirements"][0]["date_axis"] = axis
    if yaml.safe_load(result) != expected:
        raise ValueError("Cannot insert date_axis without changing other manifest fields")
    return result.encode()


def migration_plan(roots: WorkspaceRoots, selected: list[str]) -> tuple[list[dict], list[ManifestEdit]]:
    packages = scan_packages(roots.strategies)
    by_source = {package.sources["manifest.yaml"]: package for package in packages}
    remaining = set(selected)
    changes = []
    edits = []
    for path in sorted(roots.strategies.glob("*/manifest.yaml")):
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            raise ValueError(f"Expected a direct editable manifest: {path}")
        package = by_source.get(path.read_bytes())
        if package is None:
            raise ValueError(f"Strategy changed during upgrade preview: {path}")
        manifest = package.manifest
        identity = manifest.strategy_id
        source = package.sources["manifest.yaml"]
        entries = yaml.safe_load(source)["data_requirements"]
        if len(entries) != 1 or "date_axis" in entries[0] or manifest.market != "cn_etf":
            continue
        settings, _ = package_defaults(roots.root, package, {})
        axis = settings["date_axis"]
        changes.append({
            "strategy_id": identity, "before": "authority", "after": axis,
            "selected": identity in remaining, "benchmark": settings["benchmark"],
        })
        if identity in remaining:
            edit = ManifestEdit(path, package, _add_axis(source, axis))
            edit.check()
            edits.append(edit)
            remaining.remove(identity)
    if remaining:
        raise ValueError(f"Not an editable legacy single-requirement ETF strategy: {sorted(remaining)}")
    return changes, edits
