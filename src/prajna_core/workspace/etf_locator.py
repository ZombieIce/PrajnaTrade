"""Find an existing ETF workspace. No registration, market reads or full-home search."""

import json
import os
import sys
from pathlib import Path

from .roots import STATE_PATH, read_workspace_state, resolve_workspace
from .upgrade import RUNTIME_DIRECTORY, safe_directory


def _locations():
    if os.getenv("PRAJNA_WORKSPACE_DIR") is not None:
        return [resolve_workspace().root]
    configured = os.getenv("PRAJNA_ETF_WORKSPACES_DIR")
    if configured is None:
        selected = resolve_workspace()
        if selected.state_path.is_file():
            return [selected.root]
        # Check only the setup-defined installation layouts, never arbitrary
        # ancestors of a development interpreter or another user's collection.
        prefix = Path(sys.prefix).resolve()
        generation = prefix.parent
        if prefix.name == ".venv":
            owner = (generation.parents[2] if generation.parent.name == "releases"
                     and generation.parent.parent.name == ".prajna" else generation)
            if generation.parent.name == RUNTIME_DIRECTORY:
                owner = generation.parent.parent
            if (owner / STATE_PATH).is_file():
                if resolve_workspace(owner).environment.resolve() != prefix:
                    raise ValueError("Current installation is not the registered active generation")
                return [owner]
    collection = Path(configured if configured is not None else Path.home() / ".prajna-etf").expanduser()
    if not collection.is_absolute():
        raise ValueError("ETF workspace collection must be an absolute owner-managed directory")
    safe_directory(collection)
    if not collection.exists():
        return []
    if any(path.exists() and collection.samefile(path) for path in (Path.home(), Path(collection.anchor))):
        raise ValueError("Use a dedicated ETF workspace collection, not the home or filesystem root")
    info = collection.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError("ETF workspace collection is not owner-managed")
    if (collection / STATE_PATH).is_file():
        return [collection]
    return sorted(p for p in collection.iterdir() if not p.is_symlink() and p.is_dir()
                  and not (p / STATE_PATH).parent.is_symlink() and (p / STATE_PATH).is_file())


def _baskets(roots, args):
    from prajna_core.data.etf_research_grants import (
        PORTFOLIO_DISCOVERY_FIELDS,
        discovery_grants,
        permitted,
    )

    if args.symbols is None and args.asset_count is None:
        return [()]
    if not (roots.state_path.parent / "etf-research").exists():
        return []
    baskets = set()
    try:
        for key in discovery_grants(roots, PORTFOLIO_DISCOVERY_FIELDS, symbols=args.symbols):
            basket = tuple(permitted(roots, key, portfolio=True)["selection"]["symbols"])
            if args.asset_count is None or len(basket) == args.asset_count:
                baskets.add(basket)
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("Incomplete local ETF permission record; restore the original verified grant "
                         "or stop without opening the study.") from error
    return sorted(baskets)


def locate_etf(args):
    """Local operator metadata. Reopening the receipt still requires the original grant and cut."""
    from prajna_core.data.etf_research_grants import IncompleteGrantRecord

    from .setup import owner_workspace_reference, verified_discovery_entry

    choices = []
    damaged = False
    for path in _locations():
        roots = resolve_workspace(path)
        owner_workspace_reference(roots)
        state = read_workspace_state(path)
        try:
            baskets = _baskets(roots, args)
        except IncompleteGrantRecord:
            damaged = True
            continue
        for basket in baskets:
            choices.append({"workspace": str(path), "revision": state["revision"], "symbols": list(basket)})
    if not choices:
        if damaged:
            raise ValueError("Incomplete local ETF permission record; no usable grant was verified.")
        raise ValueError("No matching registered ETF workspace or current basket permission in the allowed scope")
    if len(choices) > 1:
        return {"status": "choose", "candidates": choices,
                "next": "Choose a workspace and basket before reopening a study; do not choose the latest."}
    choice, = choices
    roots = resolve_workspace(choice["workspace"])
    state = read_workspace_state(roots.root)
    entry = verified_discovery_entry(roots, state)
    argv = [str(entry), "etf", "--workspace", str(roots.root), "resume"]
    if choice["symbols"]:
        argv.extend(["--symbols", *choice["symbols"]])
    return {"status": "ready", "stage": "installation", **choice, "resume_argv": argv}
