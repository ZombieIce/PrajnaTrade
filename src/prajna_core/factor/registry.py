"""Trusted operator resolution. This registry contains no research observations."""

import json
import re

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import digest, sha256_text, text
from prajna_core.factor.definitions import instance
from prajna_core.factor.storage import (
    catalog,
    checked_file,
    edit,
    publish,
    read_definition,
    study_archive,
    workspace_registry,
)
from prajna_core.registry.packages import load_package, strategies_root
from prajna_core.workspace.storage import validate_private_directory
from prajna_core.workspace.upgrade import safe_directory


def identifier(name):
    if not re.fullmatch("[a-z][a-z0-9_]{0,63}", text(name, "factor name")):
        raise ValueError("Expected lower-case factor identifier")
    return name


def scopes(roots, strategy_id):
    shared = {"workspace": workspace_registry(roots), "builtin": None}
    if strategy_id is None:
        return shared
    directory = strategies_root(roots.strategies) / identifier(strategy_id)
    private = directory / "factors"
    safe_directory(private)
    validate_private_directory(private)
    if load_package(directory).manifest.strategy_id != strategy_id:
        raise ValueError("Strategy Package ID does not match its directory")
    return {"strategy": private, **shared}


def change(roots, name, namespace, *, strategy_id=None, definition=None, alias=None, previous=None, deprecate=None):
    identifier(name)
    if (namespace == "strategy") != (strategy_id is not None):
        raise ValueError("Private writes require both --scope strategy and --for-strategy ID")
    base = scopes(roots, strategy_id)[namespace]
    if definition is not None:
        instance(definition, {})
    with edit(base, definition, private=strategy_id is not None) as index:
        aliases, versions = index["aliases"], index["versions"]
        if name in aliases:
            raise ValueError("Use the canonical factor name, not an alias")
        history = versions.get(name, [])
        if alias is not None:
            identifier(alias)
            if not history or alias in versions or alias in aliases:
                raise ValueError("Expected an existing local factor and an unused alias")
            version = history[-1]
            read_definition(base, name, version)
            aliases[alias] = name
        elif deprecate is not None:
            if deprecate not in history:
                raise ValueError("Unknown version")
            read_definition(base, name, deprecate)
            retired = index.setdefault("deprecated", {}).setdefault(name, [])
            if deprecate not in retired:
                retired.append(deprecate)
            version = deprecate
        else:
            if previous is None and history:
                raise ValueError("Already registered; upgrade explicitly")
            if previous is not None and (not history or history[-1] != previous):
                raise ValueError("Upgrade requires the last registered version")
            if previous is not None:
                read_definition(base, name, previous)
            version = digest(definition)
            if version in history:
                raise ValueError("Definition already registered")
            versions[name] = [*history, version]
    return resolve_factor(roots, alias or name, namespace=namespace, version=version, strategy_id=strategy_id)


def _select(roots, name, namespace, strategy_id):
    identifier(name)
    path, selected, found = [], None, None
    for scope, base in scopes(roots, strategy_id).items():
        if namespace is not None and namespace != scope:
            continue
        index = catalog(base)
        canonical = index["aliases"].get(name, name)
        if canonical not in index["versions"]:
            continue
        path.append({"namespace": scope, "factor": canonical, "status": "shadowed" if selected else "selected"})
        if not selected:
            found = base
            retired = index.get("deprecated", {}).get(canonical, [])
            selected = {
                "scope": "factor_versions", "namespace": scope, "factor": canonical, "requested": name,
                "strategy_id": strategy_id if scope == "strategy" else None,
                "versions": [{"version": key, "lifecycle": "Deprecated" if key in retired else "Registered"}
                             for key in index["versions"][canonical]],
            }
    if not selected:
        raise ValueError("Unknown factor in selected scope")
    return found, {**selected, "resolution_path": path}


def versions(roots, name, *, namespace=None, strategy_id=None):
    return _select(roots, name, namespace, strategy_id)[1]


def resolve_factor(roots, name, *, namespace=None, strategy_id=None, version=None, parameters=None):
    base, report = _select(roots, name, namespace, strategy_id)
    for entry in reversed(report.pop("versions")):
        if entry["version"] == version or (version is None and entry["lifecycle"] == "Registered"):
            break
    else:
        raise ValueError("No matching version in selected scope; select --scope and --version explicitly")
    definition = read_definition(base, report["factor"], entry["version"])
    return {
        **report, **entry, "scope": "factor_resolution", "definition": definition,
        **instance(definition, {} if parameters is None else parameters),
    }


def start_study(roots, name, *, hypothesis=None, strategy_id=None, namespace=None, version=None, parameters=None):
    """Pin a study request only. A declaration is not data, execution or eligibility."""
    if hypothesis is not None:
        text(hypothesis, "hypothesis")
    resolution = resolve_factor(roots, name, namespace=namespace, strategy_id=strategy_id,
                                version=version, parameters=parameters)
    body = {
        "schema": "factor-study-v1", "scope": "factor_study", "status": "definition_pinned",
        "strategy_id": strategy_id, "hypothesis": hypothesis, "resolution": resolution,
        "evaluation": "Untested", "computed": False,
    }
    directory = study_archive(roots, create=True)
    checked_file(directory / ".writer.lock")
    with legacy_v1.writer_lock(directory):
        study_id = publish(directory, body)
    return {"study_id": study_id, **body}


def resume_study(roots, study_id, *, strategy_id=None):
    """Read an exact study, including its original alias path and version, never today's defaults."""
    directory = study_archive(roots)
    path = checked_file(directory / sha256_text(study_id, "study ID"))
    body = json.loads(legacy_v1.checked_bytes(path, study_id, "factor study"))
    if body["schema"] != "factor-study-v1" or body["strategy_id"] != strategy_id:
        raise ValueError("Study unavailable in this scope")
    resolved = body["resolution"]
    if resolved["namespace"] == "strategy" and (not strategy_id or resolved["strategy_id"] != strategy_id):
        raise ValueError("Private study unavailable")
    if (digest(resolved["definition"]) != resolved["version"]
            or instance(resolved["definition"], resolved["parameters"])["calculation_id"] != resolved["calculation_id"]):
        raise ValueError("Factor study identity mismatch")
    return {"study_id": study_id, **body}
