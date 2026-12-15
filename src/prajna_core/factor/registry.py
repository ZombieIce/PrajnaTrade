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


def _checked_strategy(roots, strategy_id):
    """Resolve one declared private package without accepting an alias or path escape."""
    safe_directory(roots.strategies)
    directory = strategies_root(roots.strategies) / identifier(strategy_id)
    private = directory / "factors"
    safe_directory(private)
    validate_private_directory(private)
    package = load_package(directory)
    if package.manifest.strategy_id != strategy_id:
        raise ValueError("Strategy Package ID does not match its directory")
    return private, package


def checked_strategy_package(roots, strategy_id):
    """Read the package only through the same checked directory used by factor scopes."""
    return _checked_strategy(roots, strategy_id)[1]


def scopes(roots, strategy_id):
    shared = {"workspace": workspace_registry(roots), "builtin": None}
    if strategy_id is None:
        return shared
    private, _ = _checked_strategy(roots, strategy_id)
    return {"strategy": private, **shared}


def change(roots, name, namespace, *, strategy_id=None, definition=None, alias=None,
           previous=None, deprecate=None, draft=False, archive=None):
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
        drafts = index.get("drafts", {}).get(name, [])
        if draft:
            version = digest(definition)
            if version in history or version in drafts:
                raise ValueError("Definition already exists")
            index.setdefault("drafts", {})[name] = [*drafts, version]
        elif archive is not None:
            if archive not in history or archive not in index.get("deprecated", {}).get(name, []):
                raise ValueError("Only a deprecated version can be archived")
            read_definition(base, name, archive)
            archived = index.setdefault("archived", {}).setdefault(name, [])
            if archive not in archived:
                archived.append(archive)
            version = archive
        elif alias is not None:
            identifier(alias)
            if not history or alias in versions or alias in aliases or alias in index.get("drafts", {}):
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
            if version in drafts:
                drafts.remove(version)
                if not drafts:
                    del index["drafts"][name]
            versions[name] = [*history, version]
    return resolve_factor(roots, alias or name, namespace=namespace, version=version,
                          strategy_id=strategy_id, inspect_only=True)


def _select(roots, name, namespace, strategy_id, *, list_drafts=False, inspect_version=None):
    identifier(name)
    path, selected, found = [], None, None
    for scope, base in scopes(roots, strategy_id).items():
        if namespace is not None and namespace != scope:
            continue
        index = catalog(base)
        canonical = index["aliases"].get(name, name)
        drafts = index.get("drafts", {}).get(canonical, [])
        if canonical not in index["versions"] and not (drafts and (list_drafts or inspect_version in drafts)):
            continue
        path.append({"namespace": scope, "factor": canonical, "status": "shadowed" if selected else "selected"})
        if not selected:
            found = base
            retired = index.get("deprecated", {}).get(canonical, [])
            archived = index.get("archived", {}).get(canonical, [])
            history = [{"version": key, "lifecycle": "Archived" if key in archived else
                        "Deprecated" if key in retired else "Registered"}
                       for key in index["versions"].get(canonical, [])]
            selected = {
                "scope": "factor_versions", "namespace": scope, "factor": canonical, "requested": name,
                "strategy_id": strategy_id if scope == "strategy" else None,
                "versions": history + [{"version": key, "lifecycle": "Draft"} for key in drafts],
            }
    if not selected:
        raise ValueError("Unknown factor in selected scope")
    return found, {**selected, "resolution_path": path}


def versions(roots, name, *, namespace=None, strategy_id=None):
    return _select(roots, name, namespace, strategy_id, list_drafts=True)[1]


def resolve_factor(roots, name, *, namespace=None, strategy_id=None, version=None, parameters=None, inspect_only=False):
    base, report = _select(roots, name, namespace, strategy_id, inspect_version=version if inspect_only else None)
    for entry in reversed(report.pop("versions")):
        if entry["version"] == version or (version is None and entry["lifecycle"] == "Registered"):
            break
    else:
        raise ValueError("No matching version in selected scope; select --scope and --version explicitly")
    if not inspect_only and entry["lifecycle"] in {"Draft", "Archived"}:
        raise ValueError("Draft and archived versions are for inspection only")
    definition = read_definition(base, report["factor"], entry["version"])
    return {
        **report, **entry, "scope": "factor_resolution", "definition": definition,
        **instance(definition, {} if parameters is None else parameters),
    }


def _upstream(root, lookup):
    """Parent-visible names and exact pins, once per binding, dependencies first."""
    ordered, active, heights = {}, set(), {}

    def visit(parent):
        # A shared definition must never bind a strategy override.
        owner = parent["strategy_id"]
        height = 0
        for symbol, pin in sorted(parent["definition"]["dependencies"]["upstream"].items()):
            key = owner, symbol, pin
            if key in active:
                raise ValueError("Cyclic upstream factor definitions")
            # A previously visited suffix still contributes its full depth to this path.
            if len(active) + 1 + heights.get(key, 0) > 64:
                raise ValueError("Upstream definition graph exceeds depth limit")
            if key not in ordered:
                if len(ordered) + len(active) >= 256:
                    raise ValueError("Upstream definition graph exceeds size limit")
                active.add(key)
                node = lookup(owner, symbol, pin)
                heights[key] = visit(node)
                active.remove(key)
                ordered[key] = node
            height = max(height, 1 + heights[key])
        return height

    visit(root)
    return ordered


def resolve_upstream(roots, resolution):
    """Read-only exact closure, shared by study locking and the expression planner."""
    def lookup(owner, symbol, pin):
        try:
            return resolve_factor(roots, symbol, strategy_id=owner, version=pin)
        except (ValueError, OSError) as error:
            raise ValueError(f"Upstream factor unavailable: {symbol} at {pin}") from error

    return list(_upstream(resolution, lookup).values())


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

    nodes = resolve_upstream(roots, resolution)
    if nodes:
        body.update(schema="factor-study-v2", upstream=nodes)
    directory = study_archive(roots, create=True)
    checked_file(directory / ".writer.lock")
    with legacy_v1.writer_lock(directory):
        study_id = publish(directory, body)
    return {"study_id": study_id, **body}


def _check_pin(node, strategy_id, *, upstream=False):
    private = node["namespace"] == "strategy"
    if (node["namespace"] not in {"strategy", "workspace", "builtin"}
            or node["strategy_id"] != (strategy_id if private else None)
            or (private and not strategy_id)):
        raise ValueError("Private study unavailable")
    definition = node["definition"]
    bound = instance(definition, {} if upstream else node["parameters"])
    if (node["lifecycle"] not in {"Registered", "Deprecated"}
            or digest(definition) != node["version"]
            or bound["calculation_id"] != node["calculation_id"]
            or digest(bound["parameters"]) != digest(node["parameters"])):
        raise ValueError("Factor study identity mismatch")


def _check_study(body, strategy_id):
    if (body["schema"] not in ("factor-study-v1", "factor-study-v2") or body["strategy_id"] != strategy_id
            or body["scope"] != "factor_study" or body["status"] != "definition_pinned"
            or body["evaluation"] != "Untested" or body["computed"] is not False):
        raise ValueError("Study unavailable in this scope")
    root = body["resolution"]
    _check_pin(root, strategy_id)
    if body["schema"] == "factor-study-v1":
        if "upstream" in body:
            raise ValueError("Legacy studies cannot carry a resolved graph")
        return

    checked_upstream(root, body["upstream"])


def checked_upstream(root, nodes):
    """Recover the declaring context for each edge without consulting live names."""
    strategy_id = root["strategy_id"]
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 256:
        raise ValueError("Invalid upstream graph")
    bindings = {}
    for node in nodes:
        _check_pin(node, strategy_id, upstream=True)
        bindings[node["strategy_id"], node["requested"], node["version"]] = node

    def lookup(owner, symbol, pin):
        return bindings.get((owner, symbol, pin)) or bindings[None, symbol, pin]

    try:
        ordered = _upstream(root, lookup)
    except KeyError as error:
        raise ValueError("Missing upstream binding") from error
    if list(ordered.values()) != nodes:
        raise ValueError("Inconsistent upstream graph")
    return ordered


def resume_study(roots, study_id, *, strategy_id=None):
    """Read an exact study, including its original alias path and version, never today's defaults."""
    directory = study_archive(roots)
    path = checked_file(directory / sha256_text(study_id, "study ID"))
    body = json.loads(legacy_v1.checked_bytes(path, study_id, "factor study"))
    try:
        _check_study(body, strategy_id)
    except (KeyError, TypeError) as error:
        raise ValueError("Invalid factor study or missing upstream") from error
    return {"study_id": study_id, **body}
