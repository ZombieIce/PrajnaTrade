"""Content-addressed private definitions. Never put historical members into strategy packages."""

import json
import re
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest, sha256_text, text
from prajna_core.data.calendar_preview import unique_sample_keys
from prajna_core.data.daily_package import daily_decimal, daily_units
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
                      history=None, selection=None, **provenance) -> dict:
    if not history and any(v is not None for v in provenance.values()):
        raise ValueError("Import provenance requires --history")
    if history:
        protected = (registry(roots), roots.data, roots.strategies, roots.environment, roots.state_path.parent)
        if any(contains_root(path, history) for path in protected):
            raise ValueError("Use a licensed import outside private managed assets")
        rule, raw = prepare_history(history, **provenance)
    elif selection is not None or market == "cn_main_board_filtered":
        rule = {"type": "selection", "steps": _steps(selection, market)}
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


def _check_leaf(node):
    if not isinstance(node, dict):
        raise ValueError("Expected selection object")
    if node.get("market") == "cn_main_board_filtered" and node.keys() <= {"market", "exclude", "min_listing_days"}:
        defaults = ["delisting_period", "st", "suspended"]
        flags, minimum = node.get("exclude", defaults), node.get("min_listing_days", 60)
        if (type(minimum) is not int or minimum < 0 or not isinstance(flags, list)
                or any(v not in defaults for v in flags) or len(set(flags)) != len(flags)):
            raise ValueError("Expected distinct status exclusions and nonnegative session count")
        return {"market": node["market"], "exclude": sorted(flags), "min_listing_days": minimum}
    if node.keys() == {"market"} and node["market"] in ("cn_all", "cn_main_board", "cn_etf"):
        return node
    if node.keys() == {"universe", "version"}:
        if not re.fullmatch("[a-z][a-z0-9_-]{0,63}", text(node["universe"], "universe")):
            raise ValueError("Expected a universe identifier")
        sha256_text(node["version"], "universe version")
        return node
    if "snapshots" in node:
        sha256_text(node["snapshots"], "snapshots")
        age = node.get("max_age_days", 0)
        if type(age) is not int or age < 0:
            raise ValueError("Expected nonnegative snapshot age")
        keys = node.keys() - {"snapshots", "max_age_days"}
        if keys == {"index"} and node["index"] in ("hs300", "zz500", "sz50"):
            return {**node, "max_age_days": age}
        if keys == {"industry"} and text(node["industry"], "industry"):
            return {**node, "max_age_days": age}
    if node.keys() == {"field", "op", "value"}:
        field, value = node["field"], node["value"]
        allowed = daily_units({"stock", "etf"}, historical=True).keys() - {"calendar", "security"}
        if not isinstance(field, str) or field not in allowed:
            raise ValueError("Unknown daily field")
        if field in ("st", "suspended", "delisting_period"):
            if type(value) is not bool or node["op"] != "eq":
                raise ValueError("Expected equality to a boolean")
        else:
            daily_decimal(value, "threshold")
            if node["op"] not in ("eq", "lt", "le", "gt", "ge"):
                raise ValueError("Unknown comparison")
        return node
    raise ValueError("Unknown selection")


def _steps(selection, market):
    """Compile bounded binary set expressions to an immutable postorder trace."""
    steps = []

    def add(node, depth=0):
        if depth > 12 or len(steps) >= 63 or not isinstance(node, dict):
            raise ValueError("Expected a bounded selection tree")
        if node.keys() == {"complement", "within"}:
            node = {"complement": [node["within"], node["complement"]]}
            op = "complement"
        elif len(node) == 1 and next(iter(node)) in ("union", "intersection", "difference"):
            op = next(iter(node))
        else:
            steps.append(_check_leaf(node))
            return len(steps) - 1
        if not isinstance(node[op], list) or len(node[op]) != 2:
            raise ValueError("Expected two set operands")
        inputs = [add(child, depth + 1) for child in node[op]]
        steps.append({"operation": op, "inputs": inputs})
        return len(steps) - 1

    try:
        add({"market": market} if selection is None else json.loads(selection, object_pairs_hook=unique_sample_keys))
    except RecursionError:
        raise ValueError("Selection too deep") from None
    if len(steps) > 63:
        raise ValueError("Too many selection steps")
    return steps
