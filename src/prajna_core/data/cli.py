"""Operator CLI for automatic Strategy Package history and isolated Discovery.

``plan`` is read-only. ``sync`` acquires missing history, grades it, and
materializes one Development projection. ``discover`` runs a research script
in the OS-isolated Discovery boundary over that projection only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from prajna_core.workspace.roots import resolve_workspace

EXIT_CODES = {"planned": 0, "ready": 0, "completed": 0, "pending_publication": 3, "retryable_failure": 3}


def _requirement(roots, strategy_id: str):
    from prajna_core.registry.packages import load_package, strategies_root

    package = load_package(strategies_root(roots.strategies) / strategy_id)
    requirements = package.manifest.data_requirements
    if len(requirements) != 1:
        raise ValueError("Automatic history sync needs exactly one DataRequirement per Strategy Package.")
    return requirements[0]


def _discover(roots, args) -> dict:
    from prajna_core.data.discovery_workspace import DiscoveryWorkspace, run_discovery

    if not re.fullmatch(r"[0-9a-f]{64}", args.dev_snapshot) or not re.fullmatch(r"[a-z0-9_-]+", args.run):
        raise ValueError("--dev-snapshot must be a Development ID and --run a lower-case run name.")
    dev = roots.data / "dev_snapshots"
    projection = dev / args.dev_snapshot / "projection.json"
    if not projection.is_file():
        raise ValueError(f"Unknown Development snapshot: {args.dev_snapshot}")
    data_kind = json.loads(projection.read_bytes())["quality_metadata"]["data_kind"]
    run = roots.data / "research_runs" / args.run
    published = roots.data / "knowledge/published"
    for path in (run, published):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    workspace = DiscoveryWorkspace(dev_snapshots=dev, research_run=run, published=published,
                                   scope=data_kind, data_kind=data_kind)
    preamble = f"DEV_SNAPSHOT = {str(dev.resolve() / args.dev_snapshot)!r}\n"
    result = run_discovery(preamble + Path(args.script).read_text(encoding="utf-8"),
                           workspace=workspace, timeout=args.timeout)
    return {"status": "completed", "data_kind": data_kind, "research_run": args.run, "stdout": result.stdout}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prajna-data", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("plan", "Preview automatic history; no writes or fetches"),
                       ("sync", "Acquire, grade and slice automatic history"),
                       ("discover", "Run a script in isolated Discovery on one Development projection")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--workspace", help="Outer workspace; default PRAJNA_WORKSPACE_DIR, metadata or cwd")
        command.add_argument("--strategies-root", help="External Strategy Workspace override")
        command.add_argument("--data-root", help="Trusted data root override (outside Git)")
        if name == "discover":
            command.add_argument("--dev-snapshot", required=True, help="dev_snapshot_id reported by sync")
            command.add_argument("--run", required=True, help="Own research run name under research_runs/")
            command.add_argument("--script", required=True, help="Python research script; reads DEV_SNAPSHOT")
            command.add_argument("--timeout", type=float, default=300)
            continue
        command.add_argument("--strategy", required=True, help="Strategy Package ID from prajna-define")
        command.add_argument("--supporting-archive", required=True,
                             help="Calendar, listing, status and dividend evidence archive (JSON)")
        command.add_argument("--collected-at", help="Collection instant with timezone; default now")
    args = parser.parse_args(argv)
    try:
        roots = resolve_workspace(args.workspace, strategies_root=args.strategies_root, data_root=args.data_root)
        if args.command == "discover":
            report = _discover(roots, args)
        else:
            from datetime import UTC, datetime

            from prajna_core.data import auto_history

            requirement = _requirement(roots, args.strategy)
            collected_at = args.collected_at or datetime.now(UTC).isoformat()
            source = Path(args.supporting_archive).resolve()
            if args.command == "plan":
                report = auto_history.preview_history(requirement, source, collected_at=collected_at)
            else:
                roots.data.mkdir(mode=0o700, parents=True, exist_ok=True)
                report = auto_history.sync_history(roots.data, requirement, source, collected_at=collected_at)
            report = {"strategy_id": args.strategy, **report}
    except (ValueError, OSError, RuntimeError) as error:
        report = {"status": "error", "stage": args.command, "error": str(error)}
    print(json.dumps(report, indent=2, sort_keys=True))
    return EXIT_CODES.get(report["status"], 2)


if __name__ == "__main__":
    sys.exit(main())
