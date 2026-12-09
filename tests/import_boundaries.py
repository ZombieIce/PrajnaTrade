"""Static import checks for the V1/V2 boundary, without executing either package."""

import ast
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

CORE = "prajna_core"
LEGACY = "prajnatrade"
BRIDGE = Path(CORE, "adapters", "legacy_v1.py")


def _imports(node: ast.Import | ast.ImportFrom, package: tuple[str, ...]) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name.removeprefix("src.") for alias in node.names]

    module = node.module.split(".") if node.module else []
    if node.level:
        # Also resolve names across the top-level boundary (e.g. via src as a namespace).
        anchor = package[: max(0, len(package) + 1 - node.level)]
    else:
        anchor = ()
        if module[:1] == ["src"]:
            module = module[1:]
    base = (*anchor, *module)
    return [".".join(base), *(".".join((*base, alias.name)) for alias in node.names)]


def _core_dependencies(
    node: ast.Import | ast.ImportFrom, targets: list[str], module: str, known: set[str]
) -> set[str]:
    if isinstance(node, ast.ImportFrom):
        base, *members = targets
        if (module == base or module.startswith(base + ".")) and all(
            member in known for member in members
        ):
            # A package already on the import path just qualifies these child modules.
            targets = members
    dependencies = set()
    for target in targets:
        dependencies.add(target)
        parent = target.rpartition(".")[0]
        while parent:
            if module != parent and not module.startswith(parent + "."):
                dependencies.add(parent)
            parent = parent.rpartition(".")[0]
    return dependencies & known


def _module_name(relative: Path) -> str:
    parts = relative.with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def find_import_violations(src: Path) -> list[str]:
    """Return diagnostics for forbidden imports and a V2 cycle under a source root."""
    violations = []
    sources = sorted(
        source.relative_to(src) for root in (CORE, LEGACY) for source in (src / root).rglob("*.py")
    )
    known = {_module_name(relative) for relative in sources if relative.parts[0] == CORE}
    graph = TopologicalSorter()
    for relative in sources:
        is_core = relative.parts[0] == CORE
        dependencies = set()
        module = _module_name(relative)
        forbidden = LEGACY if is_core else CORE
        message = f"{relative.parts[0]} cannot import {forbidden}"
        if is_core:
            message += " outside adapters/legacy_v1.py"
        tree = ast.parse((src / relative).read_bytes(), filename=str(relative))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            targets = _imports(node, relative.parts[:-1])
            if relative != BRIDGE and any(target.split(".")[0] == forbidden for target in targets):
                violations.append(f"{relative}:{node.lineno}: {message}")
            if is_core:
                dependencies.update(_core_dependencies(node, targets, module, known))
        if is_core:
            graph.add(module, *sorted(dependencies))
    try:
        graph.prepare()
    except CycleError as error:
        cycle = " -> ".join(reversed(error.args[1]))
        violations.append(f"{CORE} import cycle: {cycle}")
    return violations
