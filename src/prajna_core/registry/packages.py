"""External Strategy Packages: data-only loading and conservative source sealing."""

import ast
import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING

from prajna_core.contracts import (
    DataRequirement,
    DateRange,
    MonthlyEqualWeightBenchmark,
    StrategyCodeIdentity,
    StrategyManifest,
)
from prajna_core.contracts.schema import FrozenJson, digest, frozen_object, json_value

if TYPE_CHECKING:
    from .compute import ComputeEnvironment

PUBLIC_ROOT = Path(__file__).resolve().parents[3]
MAX_PACKAGE_BYTES = 8 * 1024 * 1024
MAX_PACKAGE_FILES = 512


def _is_public_repository(path: Path) -> bool:
    return (
        (path / "pyproject.toml").is_file()
        and (path / "src/prajna_core").is_dir()
        and (path / "src/prajnatrade").is_dir()
    )


def strategies_root(root: str | Path | None = None) -> Path:
    """Resolve --strategies-root / PRAJNA_STRATEGIES_DIR; there is no default."""
    selected = root if root is not None else os.environ.get("PRAJNA_STRATEGIES_DIR")
    if selected is None or not str(selected).strip():
        raise ValueError("Set --strategies-root or PRAJNA_STRATEGIES_DIR")
    path = Path(selected).expanduser().resolve(strict=True)
    if not path.is_dir() or any(_is_public_repository(parent) for parent in (path, *path.parents)):
        raise ValueError("Strategy Workspace must be outside the public platform repository")
    if _is_public_repository(PUBLIC_ROOT) and path in PUBLIC_ROOT.parents:
        raise ValueError("Strategy Workspace cannot contain the public platform repository")
    return path


def entrypoint_parts(entrypoint: str) -> tuple[str, str]:
    target, attribute = entrypoint.split(":")
    if target.endswith(".py"):
        path = PurePosixPath(target)
        if path.is_absolute() or ".." in path.parts or path.as_posix() != target:
            raise ValueError("plugin_entrypoint must be package-relative")
        module = ".".join(path.with_suffix("").parts)
    else:
        module = target
    if not module or any(not part.isidentifier() for part in module.split(".")):
        raise ValueError("plugin_entrypoint must identify a Python module")
    return module, attribute


@dataclass(frozen=True, slots=True)
class StrategyPackage:
    manifest: StrategyManifest
    sources: Mapping[str, bytes]
    parameters: Mapping[str, FrozenJson]
    environment: "ComputeEnvironment | None" = None

    def __post_init__(self):
        if not isinstance(self.manifest, StrategyManifest):
            raise ValueError("manifest must be a StrategyManifest")
        # Also validate manually constructed packages before staging any paths.
        StrategyCodeIdentity.from_sources(self.manifest.plugin_entrypoint, self.sources, {})
        if len(self.sources) > MAX_PACKAGE_FILES or sum(map(len, self.sources.values())) > MAX_PACKAGE_BYTES:
            raise ValueError("Strategy Package exceeds sealing limits")
        object.__setattr__(self, "sources", MappingProxyType(dict(self.sources)))
        object.__setattr__(self, "parameters", frozen_object(self.parameters, "parameters"))

    def normalized_parameters(
        self, parameters: Mapping[str, FrozenJson] | None = None,
    ) -> dict[str, FrozenJson]:
        """Apply declarative top-level defaults only, never a plugin callable."""
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import SchemaError, ValidationError

        values = dict(self.parameters)
        if parameters is not None:
            values.update(frozen_object(parameters, "parameters"))
        schema = self.manifest.to_json()["parameter_schema"]
        def reject_references(value):
            if isinstance(value, dict):
                if {"$ref", "$dynamicRef"} & value.keys():
                    raise ValueError("Parameter schema references are not supported")
                for item in value.values():
                    reject_references(item)
            elif isinstance(value, list):
                for item in value:
                    reject_references(item)

        reject_references(schema)
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError:
            raise ValueError("Invalid parameter_schema") from None
        if schema.get("type") != "object":
            raise ValueError("parameter_schema must declare type: object")
        for name, declaration in schema.get("properties", {}).items():
            if name not in values and isinstance(declaration, dict) and "default" in declaration:
                values[name] = declaration["default"]
        clean = json_value(frozen_object(values, "parameters"))
        try:
            Draft202012Validator(schema).validate(clean)
        except ValidationError:
            raise ValueError("Parameters do not satisfy parameter_schema") from None
        return clean

    def verified_library(self) -> Path | None:
        """Validate a frozen lock before a protected reservation or a worker launch."""
        if self.environment is not None:
            return self.environment.verify(self)[0]
        if "requirements.txt" in self.sources:
            raise ValueError("Prepare the declared strategy compute dependencies before execution")
        return None  # Original stdlib-only package, preserving historical identities.

    def identity(
        self, parameters: Mapping[str, FrozenJson] | None = None,
    ) -> StrategyCodeIdentity:
        identity = StrategyCodeIdentity.from_sources(
            self.manifest.plugin_entrypoint, self.sources, self.normalized_parameters(parameters),
        )
        if self.environment is None:
            return identity
        return replace(identity, dependencies_hash=digest({
            "sources": identity.dependencies_hash, "environment_lock": self.environment.key,
        }))


def _read_sources(directory: Path) -> dict[str, bytes]:
    sources: dict[str, bytes] = {}
    size = 0
    entries = 0

    def visit(descriptor: int, relative: PurePosixPath):
        nonlocal entries, size
        for name in sorted(os.listdir(descriptor)):
            if name in {".git", "__pycache__", "releases"}:
                continue
            entries += 1
            if entries > MAX_PACKAGE_FILES:
                raise ValueError("Strategy Package exceeds sealing limits")
            info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                raise ValueError("Strategy Packages cannot contain symlinks")
            path = relative / name
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, flags | os.O_DIRECTORY, dir_fd=descriptor)
                try:
                    visit(child, path)
                finally:
                    os.close(child)
            else:
                child = os.open(name, flags, dir_fd=descriptor)
                with os.fdopen(child, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise ValueError("Strategy Packages require regular files")
                    content = stream.read(MAX_PACKAGE_BYTES - size + 1)
                size += len(content)
                if size > MAX_PACKAGE_BYTES:
                    raise ValueError("Strategy Package exceeds sealing limits")
                if path.suffix == ".py":
                    ast.parse(content, filename=path.as_posix())
                sources[path.as_posix()] = content

    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        visit(descriptor, PurePosixPath())
    finally:
        os.close(descriptor)
    return sources


def load_package(directory: str | Path) -> StrategyPackage:
    """Seal all package assets (a conservative superset of the AST import closure).

    Explicit paths support the public synthetic template; workspace scanning does not.
    No Python is imported, evaluated, or executed here.
    """
    sources = _read_sources(Path(directory).resolve(strict=True))
    return package_from_sources(sources)


def package_from_sources(sources: Mapping[str, bytes]) -> StrategyPackage:
    """Parse the exact sealed bytes, whether from a directory or a trusted freeze."""
    import yaml

    if "manifest.yaml" not in sources:
        raise ValueError("Strategy Package requires manifest.yaml")
    manifest_source = sources["manifest.yaml"]
    try:
        if any(isinstance(token, yaml.AliasToken) for token in yaml.scan(manifest_source)):
            raise ValueError("Manifest YAML aliases are not supported")
        payload = yaml.safe_load(manifest_source)
    except yaml.YAMLError:
        raise ValueError("Invalid manifest YAML") from None
    if not isinstance(payload, dict):
        raise ValueError("manifest.yaml must be an object")
    payload = dict(payload)
    if isinstance(payload.get("benchmark"), Mapping):
        payload["benchmark"] = MonthlyEqualWeightBenchmark.from_json(payload["benchmark"])
    try:
        payload["data_requirements"] = [
            DataRequirement(**{
                **item,
                "history_range": (
                    DateRange(**item["history_range"])
                    if isinstance(item["history_range"], dict) else item["history_range"]
                ),
            })
            for item in payload["data_requirements"]
        ]
        manifest = StrategyManifest(**payload)
    except (TypeError, KeyError):
        raise ValueError("Invalid StrategyManifest fields") from None
    module, attribute = entrypoint_parts(manifest.plugin_entrypoint)
    entry = module.replace(".", "/") + ".py"
    if entry not in sources:
        raise ValueError("plugin_entrypoint source is missing")
    tree = ast.parse(sources[entry])
    if not any(isinstance(node, ast.FunctionDef) and node.name == attribute for node in tree.body):
        raise ValueError("plugin_entrypoint must declare a top-level decision function")
    parameters = json.loads(sources.get("config/parameters.json", b"{}"))
    package = StrategyPackage(
        manifest, MappingProxyType(sources), frozen_object(parameters, "parameters"),
    )
    package.identity()
    return package


def scan_packages(root: str | Path | None = None) -> tuple[StrategyPackage, ...]:
    workspace = strategies_root(root)
    packages = []
    for directory in sorted(workspace.iterdir()):
        if directory.is_symlink():
            raise ValueError("Strategy Workspace cannot contain symlink packages")
        if directory.is_dir() and (directory / "manifest.yaml").is_file():
            packages.append(load_package(directory))
    ids = [package.manifest.strategy_id for package in packages]
    if len(set(ids)) != len(ids):
        raise ValueError("Strategy Workspace contains duplicate strategy_id values")
    return tuple(packages)
