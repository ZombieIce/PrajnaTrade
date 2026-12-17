"""Find an existing ETF workspace. No registration, market reads or full-home search."""

import os
import sys
from pathlib import Path

from .roots import STATE_PATH, read_workspace_state, resolve_workspace
from .upgrade import safe_directory


def _locations():
    selected = resolve_workspace()
    if os.getenv("PRAJNA_WORKSPACE_DIR") is not None or selected.state_path.is_file():
        return [selected.root]
    prefix = Path(sys.prefix).resolve()
    for parent in prefix.parents:
        if (parent / STATE_PATH).is_file():
            if resolve_workspace(parent).environment.resolve() != prefix:
                raise ValueError("Current installation is not the registered active generation")
            return [parent]
    collection = Path(os.environ.get("PRAJNA_ETF_WORKSPACES_DIR", Path.home() / ".prajna-etf")).expanduser()
    if not collection.is_absolute():
        raise ValueError("ETF workspace collection must be an absolute owner-managed directory")
    safe_directory(collection)
    if not collection.exists():
        return []
    info = collection.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError("ETF workspace collection is not owner-managed")
    if (collection / STATE_PATH).is_file():
        return [collection]
    return sorted(p for p in collection.iterdir() if not p.is_symlink() and p.is_dir()
                  and not (p / STATE_PATH).parent.is_symlink() and (p / STATE_PATH).is_file())


def _baskets(roots, args):
    from prajna_core.data.etf_research import _FIELDS
    from prajna_core.data.etf_research_grants import discovery_grants, permitted

    if args.symbols is None and args.asset_count is None:
        return [()]
    if not (roots.state_path.parent / "etf-research").exists():
        return []
    baskets = set()
    for key in discovery_grants(roots, _FIELDS, symbols=args.symbols):
        basket = tuple(permitted(roots, key)["selection"]["symbols"])
        if args.asset_count is None or len(basket) == args.asset_count:
            baskets.add(basket)
    return sorted(baskets)


def locate_etf(args):
    """Local operator metadata. Reopening the receipt still requires the original grant and cut."""
    from .setup import _platform_check, _python_check, check_installation, owner_workspace_reference

    choices = []
    for path in _locations():
        roots = resolve_workspace(path)
        owner_workspace_reference(roots)
        state = read_workspace_state(path)
        for basket in _baskets(roots, args):
            choices.append({"workspace": str(path), "revision": state["revision"], "symbols": list(basket)})
    if not choices:
        raise ValueError("No matching registered ETF workspace or current basket permission in the allowed scope")
    if len(choices) > 1:
        return {"status": "choose", "candidates": choices,
                "next": "Choose a workspace and basket before reopening a study; do not choose the latest."}
    choice, = choices
    roots = resolve_workspace(choice["workspace"])
    state = read_workspace_state(roots.root)
    _platform_check(roots, state["repository"], state["revision"])
    check_installation(roots, state, _python_check(roots))
    entry = roots.environment / "bin/prajna-discovery"
    if entry.is_symlink() or not entry.is_file() or not os.access(entry, os.X_OK):
        raise ValueError("Missing recorded Discovery executable; no fallback installation selected")
    argv = [str(entry), "etf", "--workspace", str(roots.root), "resume"]
    if choice["symbols"]:
        argv.extend(["--symbols", *choice["symbols"]])
    return {"status": "ready", "stage": "installation", **choice, "resume_argv": argv}
