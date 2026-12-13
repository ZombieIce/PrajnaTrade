"""Content-addressed private definitions. Never put historical members into strategy packages."""

import json
import re
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.data.market_versions import archive_membership, membership_source
from prajna_core.universe.history import prepare_history, symbol_identity
from prajna_core.workspace.roots import WorkspaceRoots, contains_root
from prajna_core.workspace.storage import validate_private_directory
from prajna_core.workspace.upgrade import safe_directory


def registry(roots: WorkspaceRoots) -> Path:
    validate_market_roots(roots)
    base = roots.root / "PrajnaUniverse"
    safe_directory(base)
    validate_private_directory(base)
    for path in (roots.strategies, roots.data, roots.platform, roots.environment):
        if contains_root(base, path) or contains_root(path, base):
            raise ValueError("Universe registry must be separate from other assets")
    return base


def _target(roots, name, version):
    if not re.fullmatch("[a-z][a-z0-9_-]{0,63}", name):
        raise ValueError("Expected a lower-case universe identifier")
    base = registry(roots)
    target = base / name / sha256_text(version, "universe version")
    safe_directory(target.parent)
    for path in (target, base / ".writer.lock"):
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise ValueError("Unsafe universe path")
    return target


def read_definition(roots: WorkspaceRoots, name: str, version: str) -> dict:
    path = _target(roots, name, version)
    body = json.loads(legacy_v1.checked_bytes(path, version, "universe version"))
    if body["universe"] != name or body["schema"] != "cn-universe-v1":
        raise ValueError("Universe identity mismatch")
    if body["rule"]["type"] == "history":
        membership_source(roots.data, body["rule"]["sha256"], verify_only=True)
    return {**body, "version": version}


def create_definition(roots: WorkspaceRoots, name: str, *, symbols, market, description,
                      history=None, **provenance) -> dict:
    if not history and any(v is not None for v in provenance.values()):
        raise ValueError("Import provenance requires --history")
    if history:
        protected = (registry(roots), roots.data, roots.strategies, roots.environment, roots.state_path.parent)
        if any(contains_root(path, history) for path in protected):
            raise ValueError("Use a licensed import outside private managed assets")
        rule, raw = prepare_history(history, **provenance)
    elif symbols:
        for symbol in symbols:
            symbol_identity(symbol)
        if len(set(symbols)) != len(symbols):
            raise ValueError("Unexpected duplicate identity")
        rule = {"type": "fixed", "symbols": sorted(symbols)}
    else:
        rule = {"type": "market", "market": market}
    body = {
        "schema": "cn-universe-v1", "scope": "universe_definition", "universe": name,
        "description": description, "rule": rule,
    }
    version = digest(body)
    path = _target(roots, name, version)
    if history:
        archive_membership(roots.data, raw)
    base = legacy_v1.store_root(path.parent.parent, create=True)
    with legacy_v1.writer_lock(base):
        legacy_v1.archive_raw(base, canonical_json(body).encode("ascii"), f"{name}/{version}")
    return read_definition(roots, name, version)
