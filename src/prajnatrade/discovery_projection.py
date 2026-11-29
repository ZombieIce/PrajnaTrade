"""Shared projection of legacy and compact Discovery report shapes."""

from typing import Any


def discovery_runs(
    discovery: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return candidate and baseline runs from either report representation."""
    if "candidate" in discovery:
        return discovery.get("candidate") or {}, discovery.get("baseline")
    run = discovery["discovery"]
    return run, (run.get("baseline_comparison") or {}).get("baseline")
