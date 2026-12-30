"""Operator CLI for automatic Strategy Package history and isolated Discovery.

``plan`` is read-only. ``sync`` acquires missing history, grades it, and
materializes Discovery data. ``discover`` runs a research script
in the OS-isolated Discovery boundary over that projection only.
"""

import argparse
import json
import re
import sys
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from prajna_core.display import daily_display
from prajna_core.registry.defaults import CASH_SETTINGS, package_defaults
from prajna_core.workspace.roots import resolve_workspace

EXIT_CODES = {
    "planned": 0, "ready": 0, "scoring_only": 0, "coverage_updated": 0, "completed": 0, "reproduced": 0, "recorded": 0,
    "observed_ready": 0, "progress": 0, "cancel_requested": 0, "cancelled": 3,
    "paused": 3, "partial": 3, "pending_publication": 3, "retryable_failure": 3,
}


class _SingleSourceOption(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            raise argparse.ArgumentError(self, "specify only once; multiple sources cannot be combined")
        setattr(namespace, self.dest, values)


SingleSourceOption = _SingleSourceOption


def _package(roots, strategy_id: str):
    from prajna_core.registry.packages import load_package, strategies_root

    if not re.fullmatch(r"[a-z][a-z0-9_]*", strategy_id):
        raise ValueError("--strategy must be a lower-case Strategy Package ID.")
    root = strategies_root(roots.strategies)
    directory = root / strategy_id
    if directory.is_symlink():
        raise ValueError("Strategy Package directory must not be a symbolic link.")
    package = load_package(directory)
    if package.manifest.strategy_id != strategy_id:
        raise ValueError("Strategy Package ID does not match its directory.")
    return package


def _requirement(package):
    requirements = package.manifest.data_requirements
    if len(requirements) != 1:
        raise ValueError("Automatic history sync needs exactly one DataRequirement per Strategy Package.")
    return requirements[0]


@contextmanager
def _new_run(run: Path):
    """Claim only a fresh run. Never reuse an older directory or erase partial work."""
    run.mkdir(mode=0o700)
    try:
        yield
    except BaseException:
        with suppress(OSError):
            run.rmdir()  # Only succeeds if this attempt left no artifacts.
        raise


def _preflight_failure(receipt: dict, boundary: str, error: Exception, *, unavailable: bool) -> dict:
    return {
        **receipt, "status": "error", "stage": f"{boundary}_preflight", "error": str(error),
        "preflight": {boundary: "unavailable" if unavailable else "failed"}, "environment_ready": False,
        "backtest_completed": False,
        "next_action": (
            "Retry the identical platform command on a client-authorized host (supported macOS); "
            "the isolation preflight must pass there. If it still fails, stop and run "
            "prajna-setup verify --require-isolation. Never disable isolation."
            if unavailable else "Stop. Inspect prajna-setup verify --require-isolation before retrying."
        ),
    }


def _discovery_policy(root, package, axis, args):
    """Resolve one execution policy and report the cost model actually used by both sides."""
    from prajna_core.contracts.schema import json_value
    from prajna_core.data.development import OBSERVED_AXIS
    from prajna_core.governance import ValidationPolicy
    from prajna_core.registry.defaults import STRATEGY_DEFAULTS

    if args.policy is None and axis != OBSERVED_AXIS:
        raise ValueError("Authority Strategy Discovery requires --policy")
    policy_data = json.loads(Path(args.policy).read_text(encoding="utf-8")) if args.policy else {}
    if not isinstance(policy_data, dict):
        raise ValueError("Discovery policy requires a JSON object")
    request = {key: policy_data[key] for key in CASH_SETTINGS if key in policy_data}
    overrides = {key: vars(args)[key] for key in CASH_SETTINGS if vars(args)[key] is not None}
    request.update(overrides)
    # A complete pre-defaults ValidationPolicy pinned zero slippage by
    # omission. Partial settings and new runs use modern defaults instead.
    complete_policy = {"runtime_revision", "initial_cash", "transaction_cost_bps"} <= policy_data.keys()
    legacy_slip = complete_policy and "slippage_bps" not in request
    if legacy_slip:
        request["slippage_bps"] = 0
    config, sources = package_defaults(root, package, request)
    if legacy_slip:
        sources["slippage_bps"] = "legacy_policy"
    # Only an explicit, verified pre-cycle replay can disambiguate an old
    # observed declaration from an otherwise identical new definition.
    stdlib_compatible = (
        complete_policy and not overrides and args.environment_lock is None
        and not {"requirements.txt", STRATEGY_DEFAULTS}.intersection(package.sources)
    )
    if args.replay_run is not None and not stdlib_compatible:
        raise ValueError("--replay-run requires the original complete policy, no overrides, dependencies or lock.")
    legacy_stdlib = stdlib_compatible and (sources["date_axis"] != "strategy" or args.replay_run is not None)
    if config["date_axis"] != axis:
        config["date_axis"], sources["date_axis"] = axis, "projection"
    policy_data.update({key: config[key] for key in CASH_SETTINGS})
    if axis == OBSERVED_AXIS:
        from prajna_core.adapters.observed_replay import OBSERVED_EXECUTION

        policy_data.setdefault("runtime_revision", OBSERVED_EXECUTION)
    try:
        policy = ValidationPolicy(**policy_data)
    except TypeError:
        raise ValueError("Invalid Discovery replay policy fields") from None
    if policy.trading_cost_policy is not None:
        if args.transaction_cost_bps is not None:
            # The CLI selects a flat fee instead of the entire dated fee/tax schedule.
            policy = replace(policy, trading_cost_policy=None)
        else:
            # Preserve the original policy for replay identity, but its scalar
            # fallback does not apply to fills when a schedule is active.
            del config["transaction_cost_bps"], sources["transaction_cost_bps"]
            config["trading_cost_policy"] = json_value(policy.trading_cost_policy)
            sources["trading_cost_policy"] = "request"
    return policy, config, sources, legacy_stdlib


def _discover(roots, args) -> dict:
    from prajna_core.adapters.legacy_v1 import write_text_atomic
    from prajna_core.adapters.ml4t_research import ML4TResearchAdapter
    from prajna_core.contracts.schema import canonical_json
    from prajna_core.data.development import OBSERVED_AXIS
    from prajna_core.data.discovery_workspace import (
        DiscoveryIsolationError,
        DiscoveryPreflightError,
        DiscoveryWorkspace,
        run_discovery,
    )
    from prajna_core.registry import (
        IsolationUnavailable,
        PluginExecutionError,
        RestrictedRunner,
        RunnerLimits,
    )
    from prajna_core.registry.worker_protocol import WorkerLimitExceeded

    if args.grid is not None:
        if args.strategy is None or args.replay_run is not None or args.variant is not None:
            raise ValueError("--grid requires --strategy and cannot use --variant or --replay-run")
        if args.jobs is not None and args.jobs <= 0:
            raise ValueError("--jobs must be a positive integer")
        if args.max_variants is not None and args.max_variants <= 0:
            raise ValueError("--max-variants must be a positive integer")
        if args.resume and args.preview:
            raise ValueError("--resume requires execution, not --preview")
    elif args.jobs is not None or args.resume or args.max_variants is not None:
        raise ValueError("--jobs, --max-variants and --resume require --grid")
    elif args.names is not None or args.preview:
        raise ValueError("--names and --preview require --grid")
    if args.worker_limits is not None and args.strategy is None:
        raise ValueError("--worker-limits requires --strategy")
    worker_overrides = RunnerLimits.parse_overrides(args.worker_limits)
    if args.strategy is None and (args.cycle is not None or args.variant is not None):
        raise ValueError("Only strategy Discovery supports --cycle and --variant.")
    if args.variant is not None and not re.fullmatch(r"[a-z0-9_-]+", args.variant):
        raise ValueError("--variant must be a lower-case research name.")
    if not re.fullmatch(r"[0-9a-f]{64}", args.dev_snapshot or "") or not re.fullmatch(r"[a-z0-9_-]+", args.run):
        raise ValueError("--dev-snapshot 须为 Discovery 数据 ID，--run 须为小写运行名。")
    if args.replay_run is not None and (args.strategy is None or args.cycle is not None or args.run == args.replay_run):
        raise ValueError("--replay-run requires --strategy, the exact --dev-snapshot and a new --run, not --cycle.")
    data = roots.data.resolve()
    dev = data / "dev_snapshots"
    selected = dev / args.dev_snapshot
    if not (selected / "projection.json").is_file():
        raise ValueError(f"找不到 Discovery 数据快照： {args.dev_snapshot}")
    checked = ML4TResearchAdapter(selected, expected_id=args.dev_snapshot)
    kind = checked.projection.quality_metadata["data_kind"]
    if kind not in {"synthetic", "real"}:
        raise ValueError("Discovery 数据来源无效。")
    research = data / "research_runs"
    published = data / "knowledge" / "published"
    receipts = data / "research_receipts"
    for parent in (research, published, receipts):
        if parent.resolve() != parent or any((path / ".git").exists() for path in (parent, *parent.parents)):
            raise ValueError("Discovery roots must be direct directories outside Git.")
    target_receipt = receipts / f"{args.run}.json"
    if target_receipt.exists() or target_receipt.is_symlink():
        raise ValueError("Existing research receipt: select a fresh --run.")
    if args.strategy is not None:
        from prajna_core.data.research_cycles import legacy_comparison, publish_comparison
        from prajna_core.data.strategy_discovery import discover_strategy
        from prajna_core.registry.compute import prepare_environment

        package = _package(roots, args.strategy)
        axis = checked.projection.quality_metadata.get("date_axis", "authority")
        policy, config, sources, legacy_stdlib = _discovery_policy(roots.root, package, axis, args)
        if args.grid is not None:
            from prajna_core.data.discovery_scan import preview_scan

            plan = {
                "scope": "development", "data_kind": kind, "strategy_id": args.strategy,
                "dev_snapshot_id": args.dev_snapshot, "batch": args.run, "effective_config": config,
                **preview_scan(package, args.grid, args.names, args.run),
            }
            if args.preview:
                return plan

        original = None
        if args.replay_run is not None:
            original = legacy_comparison(data, args.strategy, args.replay_run, checked.projection)
        try:
            if not legacy_stdlib or args.grid is not None:
                package, _ = prepare_environment(roots.root, package, environment_lock=args.environment_lock)
        except (ValueError, OSError) as error:
            return {
                "status": "error", "stage": "environment_preparation", "error": str(error),
                "scope": "development", "data_kind": kind, "dev_snapshot_id": args.dev_snapshot,
                "data_ready": True, "environment_ready": False, "backtest_completed": False,
                "next_action": (
                    "Restore the exact locked environment and interpreter; do not change the frozen lock."
                    if args.environment_lock else
                    "Check requirements.txt and run prajna-data prepare with approved offline wheels."
                ),
            }
        source = None
    else:
        if args.environment_lock is not None:
            raise ValueError("--environment-lock applies only to Strategy Package Discovery")
        if args.policy is not None or any(vars(args)[key] is not None for key in CASH_SETTINGS):
            raise ValueError("--policy and cost settings apply only to Strategy Package Discovery")
        source = Path(args.script).read_text(encoding="utf-8")
        published.mkdir(mode=0o700, parents=True, exist_ok=True)
    research.mkdir(mode=0o700, parents=True, exist_ok=True)
    run = research / args.run
    boundary = "strategy" if args.strategy is not None else "script"
    receipt = {"data_ready": True, "scope": "development", "data_kind": kind,
               "dev_snapshot_id": args.dev_snapshot, "research_run": args.run}
    if args.strategy is not None:
        # The full cycle identity commits to Validation data. Only the operator can see it.
        labels = {"strategy_id": args.strategy, "variant": args.variant or "default"}
        receipt.update(cycle_id=args.cycle, **labels)
    if checked.projection.quality_metadata.get("date_axis") == OBSERVED_AXIS:
        receipt.update(date_axis=OBSERVED_AXIS, formal_validation_eligible=False)
    try:
        if args.grid is not None:
            from prajna_core.data.discovery_scan import run_scan

            limits = replace(RunnerLimits.compute_defaults(), **worker_overrides)
            runner = RestrictedRunner()
            runner.check_available()
            return run_scan(data, plan, package, checked, policy, receipt, sources, limits,
                            jobs=args.jobs or 2, resume=args.resume, maximum=args.max_variants)
        with _new_run(run):
            if args.strategy is not None:
                defaults = RunnerLimits.compute_defaults() if package.environment else RunnerLimits()
                runner = RestrictedRunner(replace(defaults, **worker_overrides))
                comparison = discover_strategy(
                    package, checked, policy, runner=runner,
                    expected_identity=original["research_identity"] if original is not None else None,
                )
                receipt["worker"] = runner.stats
                if original is not None:
                    if canonical_json(comparison) != canonical_json(original):
                        raise ValueError("Replay result differs from the original legacy comparison.")
                    receipt["replay_of"] = args.replay_run
                return publish_comparison(data, comparison, receipt, config, sources, package.environment)
            else:
                workspace = DiscoveryWorkspace(dev_snapshots=dev, research_run=run, published=published,
                                               scope=kind, data_kind=kind, snapshot_id=args.dev_snapshot)
                result = run_discovery(source, workspace=workspace, timeout=args.timeout)
            receipt.update(status="completed", preflight={boundary: "passed"}, environment_ready=True,
                           backtest_completed=False)
            write_text_atomic(target_receipt, canonical_json(receipt) + "\n", mode=0o600)
            return {**receipt, "stdout": result.stdout}
    except (IsolationUnavailable, DiscoveryPreflightError) as error:
        unavailable = isinstance(error, IsolationUnavailable) or error.unavailable
        return _preflight_failure(receipt, boundary, error, unavailable=unavailable)
    except WorkerLimitExceeded as error:
        return {
            **receipt, "status": "error", "stage": "strategy_execution", "error": str(error),
            "worker_limit": error.detail, "worker": runner.stats,
            "preflight": {"strategy": "passed" if runner.preflight_passed else "incomplete"},
            "environment_ready": runner.preflight_passed, "backtest_completed": False,
            "next_action": "Reduce workload or revise --worker-limits and replay from the start.",
        }
    except (DiscoveryIsolationError, PluginExecutionError) as error:
        if boundary == "strategy":
            receipt["worker"] = runner.stats
            if not runner.preflight_passed:
                return _preflight_failure(receipt, boundary, error, unavailable=False)
        return {
            **receipt, "status": "error", "stage": f"{boundary}_execution", "error": str(error),
            "preflight": {boundary: "passed"}, "environment_ready": True, "backtest_completed": False,
            "next_action": (
                f"Inspect the {boundary} and retry. Use a new run name if partial artifacts remain."
            ),
        }


def main(argv: list[str] | None = None, *, discovery_only: bool = False) -> int:
    if discovery_only:
        parser = argparse.ArgumentParser(
            prog="prajna-discovery", description="Compare strategies on Discovery data or resume an existing scan."
        )
    else:
        parser = argparse.ArgumentParser(prog="prajna-data", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    if discovery_only:
        from prajna_core.market import stock_discovery

        stock_discovery.register(commands, SingleSourceOption)
        if (sys.argv[1:] if argv is None else argv)[:1] == ["stock"]:
            return stock_discovery.dispatch(parser.parse_args(argv))
        from prajna_core.data import etf_research

        etf_research.register(commands, SingleSourceOption)
        comparison = commands.add_parser("etf-thresholds", allow_abbrev=False,
                                         help="Compare fixed thresholds on an authorized synthetic ETF cycle")
        comparison.add_argument("--workspace", action=SingleSourceOption)
        for key in ("strategy", "name", "cycle", "research-grant"):
            comparison.add_argument("--" + key, required=True, action=SingleSourceOption)
        comparison.add_argument("--l3-price-replay", action="store_true",
                                help="Opt into authorized BaoStock L3 paper pricing; never confirmed fills")
        comparison.add_argument("--run", action=SingleSourceOption, help="Store a named trial privately")
        restore = comparison.add_mutually_exclusive_group()
        restore.add_argument("--resume", action="store_true", help="Reopen the exact named, authorized trial")
        restore.add_argument("--export", action="store_true", help="Print only the authorized aggregate report")
    if not discovery_only:
        from prajna_core.data import etf_delayed_raw_cli, etf_income_intake
        from prajna_core.data.field_catalog import PACKAGES, PURPOSES

        etf_income_intake.register(commands, SingleSourceOption)
        etf_delayed_raw_cli.register(commands, SingleSourceOption)
        financials = commands.add_parser("financials", help="Check licensed ordinary-company filings offline")
        financials.add_argument("--sample", required=True, type=Path)
        financials.add_argument("--sha256", help="Independent sample digest (required outside synthetic)")
        financials.add_argument("--period", required=True, help="Exact report end, YYYY-MM-DD")
        financials.add_argument("--as-of", required=True, help="ISO timestamp with timezone")
        financials.add_argument("--symbols", nargs="+")
        financials.add_argument("--company", choices=("consolidated", "parent"), default="consolidated")
        financials.add_argument("--flow", choices=("ytd", "quarter"), default="ytd")
        financials.add_argument("--fields", nargs="+")
        financials.add_argument("--purpose", choices=("decision", "forward", "review"), default="decision")
        financials.add_argument("--delay-sessions", type=int, default=0)
        calendar = commands.add_parser("calendar", help="Preview synthetic exchange sessions offline")
        calendar.add_argument("--sample", type=Path, required=True, help="Local synthetic calendar JSON")
        calendar.add_argument("--as-of", required=True, help="Settlement clock: ISO timestamp with timezone")
    for name, text in (("diagnose", "Inspect daily market fields offline"),
                       ("acquire-daily", "Plan or collect a bounded free daily source shard"),
                       ("init-packs", "Initialize licensed Standard, Full or selected market packages"),
                       ("update-jobs", "Inspect, cancel or wake shared market updates"),
                       ("update-packs", "Catch up and audit one pinned package with a licensed catalog"),
                       ("import-daily", "Validate and publish a licensed local daily JSON package"),
                       ("directory", "Inspect historical main-board membership and status on one open day"),
                       ("import-membership", "Pin licensed whole-roster and industry snapshots"),
                       ("membership", "Intersect a historical index or classification with the main board"),
                       ("build-daily", "Pin an operator read list over a daily version or an ETF handoff"),
                       ("read-build", "Read an operator daily Build or a narrower selection"),
                       ("cycle-daily", "Freeze a named research cycle over a daily Build"),
                       ("project-daily", "Issue only the frozen Discovery rows of a named cycle"),
                       ("recalculate-daily", "Compare a revision against frozen Discovery inputs"),
                       ("revision-impact", "Trace a completed market update to pinned Builds and daily cycles"),
                       ("indicators", "Explain public indicator formulas and dated inputs (operator only)"),
                       ("capital", "Reconstruct market cap from known share events and unadjusted closes"),
                       ("actions-daily", "Explain one ex-date against pinned daily closes (operator only)"),
                       ("version", "Verify one pinned market data version offline"),
                       ("etf-history", "Sync or inspect private daily histories for 1–16 authorized ETFs"),
                       ("etf-dataset", "Preview, freeze or withdraw the source of a fresh personal ETF dataset"),
                       ("minimal-etf", "Acquire selected ETFs by date, import one package or inspect a pinned version"),
                       ("storage", "Inspect and maintain private daily market storage offline"),
                       ("plan", "Preview automatic history; no writes or fetches"),
                       ("prepare", "Prepare a locked, offline strategy compute environment"),
                       ("sync", "Acquire, grade and slice automatic history"),
                       ("runs", "Find completed research by strategy, variant, cycle or run"),
                       ("cycles", "List frozen observed cycles and Validation overlap"),
                       ("progress", "List observed acquisitions or inspect Discovery batches"),
                       ("cancel", "Request an observed acquisition or Discovery batch stop"),
                       ("receipt", "Read a frozen snapshot receipt without writing or fetching"),
                       ("rebuild", "Reproduce an archived automatic-history Build offline"),
                       ("authorize-etf-research", "Issue a legacy study Grant (not for named personal datasets)"),
                       ("revoke-etf-research", "Revoke a workspace-local ETF research grant"),
                       ("discover", "在隔离环境中仅使用 Discovery 数据进行研究")):
        if discovery_only:
            if name not in {"discover", "runs", "progress", "cancel"}:
                continue
            if name == "progress":
                text = "List or inspect Discovery batches"
            elif name == "cancel":
                text = "Request a Discovery batch stop"
        route = "run" if discovery_only and name == "discover" else name
        command = commands.add_parser(route, help=text)
        command.set_defaults(command=name)
        protected_options = {"etf-history", "etf-dataset", "acquire-daily", "diagnose", "membership", "import-membership", "import-daily", "version", "minimal-etf",
                             "revision-impact", "recalculate-daily", "storage", "init-packs", "update-packs", "update-jobs",
                             "actions-daily", "directory", "capital", "indicators", "authorize-etf-research",
                             "revoke-etf-research"}
        root_option = _SingleSourceOption if name in protected_options else "store"
        command.add_argument("--workspace", action=root_option,
                             help="Outer workspace; default PRAJNA_WORKSPACE_DIR, metadata or cwd")
        command.add_argument("--strategies-root", action=root_option, help="External Strategy Workspace override")
        command.add_argument("--data-root", action=root_option, help="Trusted data root override (outside Git)")
        if name == "etf-history":
            from prajna_core.data.etf_history import add_options

            add_options(command, root_option)
            continue
        if name == "etf-dataset":
            command.allow_abbrev = False
            command.add_argument("--name", required=True, action=root_option)
            command.add_argument("--source-version", action=root_option)
            command.add_argument("--warmup", type=int, action=root_option)
            command.add_argument("--confirm", metavar="PREVIEW_ID", action=root_option)
            choose = command.add_mutually_exclusive_group(required=True)
            choose.add_argument("--discovery-end", action=root_option)
            choose.add_argument("--holdout-years", type=int, action=root_option)
            choose.add_argument("--discovery-percent", type=int, action=root_option)
            choose.add_argument("--explore", action="store_true",
                                help="New family only: use open history in sample, without a new holdout")
            choose.add_argument("--withdraw-source", action="store_true")
            choose.add_argument("--fixture", metavar="RECIPE", action=root_option,
                                help="Record only the named vendor-independent synthetic ETF fixture")
            continue
        if name == "acquire-daily":
            from prajna_core.data.acquisition import add_options

            add_options(command, root_option)
            continue
        if name == "diagnose":
            command.allow_abbrev = False
            evidence = command.add_mutually_exclusive_group()
            evidence.add_argument("--sample", type=Path, action=root_option, help="Synthetic field evidence JSON")
            evidence.add_argument("--action-version", action=root_option, help="Single action response review only")
            evidence.add_argument("--nav-version", action=root_option, help="Reported unit NAV review only")
            evidence.add_argument("--filing-version", action=root_option, help="Original filing history review only")
            evidence.add_argument("--membership-version", action=root_option, help="Whole snapshot review only")
            evidence.add_argument("--event-version", action=root_option, help="Pinned original share events, review only")
            evidence.add_argument("--version", action=root_option, help="Pinned Market Data Version (requires --symbols)")
            command.add_argument("--fields", nargs="+", action=root_option, help="Specific field names")
            command.add_argument("--package", choices=tuple(PACKAGES), action=root_option)
            command.add_argument("--symbols", nargs="+", action=root_option)
            command.add_argument("--purpose", choices=PURPOSES, action=root_option)
            command.add_argument("--start", action=root_option, help="First date, YYYY-MM-DD (requires --end)")
            command.add_argument("--end", action=root_option, help="Last date, YYYY-MM-DD (requires --start)")
            continue
        if name == "import-membership":
            command.allow_abbrev = False
            command.add_argument("--file", type=Path, required=True, action=_SingleSourceOption)
            command.add_argument("--sha256", required=True, action=_SingleSourceOption)
            continue
        if name in {"directory", "membership", "capital", "indicators"}:
            if name == "membership":
                command.add_argument("--snapshots", required=True, action=_SingleSourceOption)
                command.add_argument("--series", required=True, action=_SingleSourceOption)
                command.add_argument("--purpose", choices=("decision", "review"), action=_SingleSourceOption)
                command.add_argument("--max-age-days", type=int, action=_SingleSourceOption)
            command.allow_abbrev = False
            for option in ("--version", "--date", "--as-of"):
                command.add_argument(option, required=True, action=_SingleSourceOption)
            if name == "indicators":
                command.add_argument("--assess-use", choices=("decision", "forward"), action=_SingleSourceOption)
                command.add_argument("--fields", nargs="+", action=_SingleSourceOption,
                                     help="Distinct public formulas; default all")
                command.add_argument("--filings", type=Path, action=_SingleSourceOption)
                command.add_argument("--filings-sha256", action=_SingleSourceOption)
                command.add_argument("--period", action=_SingleSourceOption, help="Exact filing period end")
                command.add_argument("--delay-sessions", type=int, action=_SingleSourceOption)
            if name in {"capital", "indicators"}:
                command.add_argument("--reported-version", action=_SingleSourceOption,
                                     help="Review only: compare a reported universe snapshot, never fill gaps")
                command.add_argument("--file", type=Path, required=True, action=_SingleSourceOption)
                command.add_argument("--sha256", required=True, action=_SingleSourceOption)
            continue
        if name == "update-jobs":
            command.allow_abbrev = False
            command.add_argument("operation", choices=("wake", "status", "cancel", "resume", "list"))
            command.add_argument("--subscription", action=_SingleSourceOption)
            command.add_argument("--limit", type=int, action=_SingleSourceOption, help="Jobs per wake (1 to 8)")
            continue
        if name == "storage":
            command.allow_abbrev = False
            command.add_argument("operation", choices=("space", "backup", "restore", "migrate", "cleanup"))
            command.add_argument("--to", action=_SingleSourceOption, type=Path, help="New private data root")
            command.add_argument("--from", dest="archive", action=_SingleSourceOption, type=Path, help="Backup root")
            command.add_argument("--sha256", action=_SingleSourceOption, help="Independent backup snapshot digest")
            continue
        if name in {"init-packs", "update-packs"}:
            from prajna_core.data.init_packs import FULL

            command.allow_abbrev = False
            if name == "init-packs":
                from prajna_core.data.sourced_packs import add_options

                add_options(command, _SingleSourceOption)
            else:
                from prajna_core.data.etf_increment import add_options

                add_options(command, _SingleSourceOption)
            command.add_argument("--collector-port", type=int, action=_SingleSourceOption,
                                 help="Opt in to an independent collector on 127.0.0.1")
            command.add_argument("--timeout", type=float, action=_SingleSourceOption,
                                 help="Seconds per collector transfer (0.1 to 30; default 5)")
            if name == "update-packs":
                command.add_argument("--base", required=True, action=_SingleSourceOption, help="Pinned version ID")
                command.add_argument("--as-of", required=True, action=_SingleSourceOption, help="ISO with timezone")
                command.add_argument("--pack", required=True, choices=FULL, action=_SingleSourceOption)
                audit = command.add_mutually_exclusive_group()
                audit.add_argument("--monthly", action="store_true", help="Expand prior sample to 20 sessions")
                audit.add_argument("--recheck", nargs=2, action=_SingleSourceOption, metavar=("START", "END"),
                                   help="Audit an inclusive historical interval only")
                trigger = command.add_mutually_exclusive_group()
                trigger.add_argument("--trigger", action=_SingleSourceOption, choices=("manual", "on-demand"))
                trigger.add_argument("--schedule-at", action=_SingleSourceOption, help="One-shot ISO timestamp with zone")
                command.add_argument("--enqueue", action="store_true", help="Submit only; dispatch with update-jobs wake")
                command.set_defaults(preview=False, profile=None)
                continue
            selection = command.add_mutually_exclusive_group()
            selection.add_argument("--profile", choices=("standard", "full"), action=_SingleSourceOption,
                                   help="Default: standard")
            selection.add_argument("--pack", action="append", choices=FULL, help="Repeat for additional packages")
            continue
        if name in {"revision-impact", "recalculate-daily"}:
            command.allow_abbrev = False
            if name == "recalculate-daily":
                command.add_argument("--name", required=True, action=_SingleSourceOption)
                command.add_argument("--cycle", required=True, action=_SingleSourceOption)
            command.add_argument("--receipt", action=_SingleSourceOption, required=True, help="Completed update ID")
            continue
        if name in {"import-daily", "minimal-etf", "version"}:
            command.allow_abbrev = False
        if name in {"import-daily", "minimal-etf"}:
            command.add_argument("--source", action=_SingleSourceOption,
                                 help="Independent source ID (required with real/replay --file)")
            command.add_argument("--license-reference", action=_SingleSourceOption,
                                 help="Independent archival license ID (required with real/replay --file)")
            command.add_argument("--expect-data-kind", choices=("synthetic", "replay", "real"), action=_SingleSourceOption,
                                 help="Expected label from the operator record (required with real/replay --file)")
        if name == "import-daily":
            command.add_argument("--file", type=Path, required=True, action=root_option)
            command.add_argument("--sha256", required=True, action=root_option, help="Independent package SHA-256")
            continue
        if name in {"cycle-daily", "project-daily"}:
            command.allow_abbrev = False
            command.add_argument("--name", action=_SingleSourceOption, required=True)
            command.add_argument("--research-grant", action=_SingleSourceOption)
            if name == "project-daily":
                for field in ("start", "end"):
                    command.add_argument("--" + field, action=_SingleSourceOption)
                for field in ("symbols", "fields"):
                    command.add_argument("--" + field, nargs="+", action=_SingleSourceOption)
                command.add_argument("--cycle", action=_SingleSourceOption, required=True)
                command.add_argument("--label-from", action=_SingleSourceOption, help="First Discovery session")
                command.add_argument("--horizon", type=int, action=_SingleSourceOption, help="Forward sessions")
                continue
        if name in {"authorize-etf-research", "revoke-etf-research"}:
            from prajna_core.data.etf_research_grants import PURPOSES as RESEARCH_PURPOSES

            if name == "revoke-etf-research":
                command.add_argument("--research-grant", action=_SingleSourceOption, required=True)
            else:
                command.allow_abbrev = False
                lifetime = command.add_mutually_exclusive_group(required=True)
                lifetime.add_argument("--expires-at", action=_SingleSourceOption)
                lifetime.add_argument("--confirm-source-until-revoked", action="store_true",
                                      help="Explicitly confirm source rights for ongoing personal local Discovery")
                lifetime.add_argument("--reuse-etf-discovery-preference", action="store_true",
                                      help="Reuse the original local Discovery purpose, source and lifetime")
                command.add_argument("--remember-etf-discovery-preference", action="store_true",
                                     help="Keep this personal purpose and source for compatible future ETF research")
                for key in ("etf-handoff-version", "start", "end", "as-of"):
                    command.add_argument("--" + key, action=_SingleSourceOption, required=True)
                for key in ("symbols", "fields"):
                    command.add_argument("--" + key, nargs="+", action=_SingleSourceOption, required=True)
                command.add_argument("--research-purpose", choices=RESEARCH_PURPOSES, required=True)
                command.add_argument("--allow-l3", action="store_true")
            continue
        if name in {"build-daily", "read-build", "cycle-daily"}:
            create = name == "build-daily"
            command.allow_abbrev = False
            if create:
                origin = command.add_mutually_exclusive_group(required=True)
                origin.add_argument("--version", action=_SingleSourceOption)
                command.add_argument("--cycle-reference", action="store_true",
                                     help="Register a synthetic research-cycle reference without market reads")
            else:
                command.add_argument("--build", action=_SingleSourceOption, required=True)
            if name != "cycle-daily":
                (origin if create else command).add_argument("--etf-handoff-version", action=_SingleSourceOption)
                (origin if create else command).add_argument("--research-grant", action=_SingleSourceOption)
                command.add_argument("--purpose", choices=PURPOSES, action=_SingleSourceOption)
                command.add_argument("--expect-data-kind", choices=("real", "synthetic"), action=_SingleSourceOption)
                for key in ("archive-reference", "grant-start", "grant-end", "grant-as-of"):
                    command.add_argument("--" + key, action=_SingleSourceOption)
                for key in ("grant-symbols", "grant-fields"):
                    command.add_argument("--" + key, nargs="+", action=_SingleSourceOption)
            if name == "cycle-daily":
                command.add_argument("--warmup", type=int, action=_SingleSourceOption, help="Prior complete sessions")
                command.add_argument("--signal-cutoff", action=_SingleSourceOption, help="Shanghai HH:MM (15:31)")
            for selector in ("--symbols", "--fields"):
                command.add_argument(selector, action=_SingleSourceOption, nargs="+", required=create)
            for bound in ("--start", "--end"):
                command.add_argument(bound, action=_SingleSourceOption, required=create)
            command.add_argument("--as-of", action=_SingleSourceOption, required=create,
                                 help="Availability cutoff with timezone")
            continue
        if name == "actions-daily":
            from prajna_core.data.field_catalog import ACTION_BASES

            command.allow_abbrev = False
            for flag in ("--build", "--sha256"):
                command.add_argument(flag, action=_SingleSourceOption, required=True)
            command.add_argument("--file", type=Path, action=_SingleSourceOption, required=True)
            command.add_argument("--basis", choices=ACTION_BASES,
                                 action=_SingleSourceOption, required=True)
            command.add_argument("--reported-version", action=_SingleSourceOption,
                                 help="Corroborate per-share dividend in a reported actions version (review only)")
            command.add_argument("--separate-cash", action="store_true", help="Show a separate cash leg (raw only)")
            command.add_argument("--purpose", choices=PURPOSES, action=_SingleSourceOption, required=True)
            command.add_argument("--assess-use", choices=PURPOSES, action=_SingleSourceOption)
            continue
        if name == "version":
            command.add_argument("--version", required=True, action=root_option, help="Exact Market Data Version ID")
            continue
        if name == "minimal-etf":
            from prajna_core.data.acquisition import add_options

            source = add_options(command, root_option, selected_etfs_only=True)
            source.add_argument("--file", type=Path, action=_SingleSourceOption,
                                help="Licensed daily package containing exactly these ETFs")
            source.add_argument("--version", action=_SingleSourceOption, help="Exact Market Data Version ID")
            command.add_argument("--sha256", action=_SingleSourceOption,
                                 help="Supplier SHA-256, required with --file only")
            continue
        if name == "prepare":
            command.add_argument("--strategy", required=True)
            command.add_argument("--environment-lock")
            command.add_argument("--wheelhouse", help="Operator-approved directory of offline binary wheels")
            continue
        if name in {"runs", "discover"}:
            command.add_argument("--variant", help="Research nickname, e.g. pct5_rebalance")
            command.add_argument("--cycle", help="Exact research cycle ID")
        if name == "runs":
            command.add_argument("--strategy", required=True)
            command.add_argument("--run", help="Exact completed run name")
            continue
        if name == "cycles":
            command.add_argument("--strategy", required=True)
            continue
        if name in {"progress", "cancel"}:
            target = command.add_mutually_exclusive_group(required=name == "cancel")
            if not discovery_only:
                target.add_argument("--task", help="Observed acquisition task ID")
            target.add_argument("--batch", help="Discovery --run batch name")
            if name == "progress":
                target.add_argument("--batches", action="store_true", help="Discovery batch history")
            continue
        if name == "sync":
            command.add_argument("--new-cycle", action="store_true", help="Explicitly open a fresh observed 70/30 cut")
            command.add_argument("--refresh", action="store_true", help="Recheck a bounded observed archive interval")
            command.add_argument("--resume", help="Resume an interrupted observed acquisition task")
        if name == "receipt":
            command.add_argument("--receipt", required=True, help="Previously reported snapshot_receipt_id")
            continue
        if name == "rebuild":
            command.add_argument("--build", required=True, help="Previously reported automatic-history Build ID")
            command.add_argument("--replay-data-root", required=True, help="Separate private data root for replay")
            continue
        if name == "discover":
            command.add_argument("--dev-snapshot", help="dev_snapshot_id reported by sync")
            command.add_argument("--run", required=True, help="Own research run name under research_runs/")
            mode = command.add_mutually_exclusive_group(required=True)
            mode.add_argument("--script", help="Python research script; reads DEV_SNAPSHOT")
            mode.add_argument("--strategy", help="用 Discovery 数据回放策略代码和基准")
            command.add_argument("--resume", action="store_true", help="Resume this --run with the same grid and inputs")
            command.add_argument("--max-variants", type=int, help="Pause after attempting this many queued variants")
            command.add_argument("--jobs", type=int, help="Concurrent Discovery workers (default cap: 2)")
            command.add_argument("--grid", help="Discovery-only JSON map of lists or inclusive integer ranges")
            command.add_argument("--names", nargs="+", help="One nickname per combination in product order")
            command.add_argument("--preview", action="store_true", help="List combinations without executing")
            command.add_argument("--replay-run", help="Reproduce a pre-cycle strategy run with its original policy")
            command.add_argument("--environment-lock", help="Require this exact previously prepared lock")
            command.add_argument("--policy", help="JSON A-share execution and cost policy for --strategy")
            for key in CASH_SETTINGS:
                command.add_argument("--" + key.replace("_", "-"), type=float)
            command.add_argument("--timeout", type=float, default=300)
            command.add_argument("--worker-limits", help="Strategy replay limits as a JSON object")
            continue
        command.add_argument("--strategy", required=True, help="Strategy Package ID from prajna-define")
        command.add_argument("--supporting-archive",
                             help="Optional archived authority evidence for offline/replay use (JSON)")
        command.add_argument("--symbols", nargs="+", help="Target these symbols without changing the Strategy Package")
        command.add_argument("--date-axis", choices=("authority", "observed_union"),
                             help="Override the Strategy Package for this request; unselected new requests use observed_union")
        command.add_argument("--start", help="Inclusive target start, YYYY-MM-DD (requires --end)")
        command.add_argument("--end", help="Inclusive target end, YYYY-MM-DD (requires --start)")
        command.add_argument("--collected-at", help="Archived or isolated-test collection instant; default now")
    args = parser.parse_args(argv)
    if args.command == "project-daily" and args.research_grant is None:
        unsupported = [
            word
            for key in ("symbols", "fields", "start", "end")
            if (value := getattr(args, key)) is not None
            for word in ("--" + key, *(value if isinstance(value, list) else (value,)))
        ]
        if unsupported:
            parser.error("unrecognized arguments: " + " ".join(unsupported))
    if discovery_only and args.command == "etf":
        if args.action == "run" and args.preview_id is None and not etf_research.named_price_request(args):
            parser.error("--preview-id is required for this ETF run")
        return etf_research.dispatch(args)
    if args.command == "etf-thresholds":
        from prajna_core.data.etf_threshold import HistoryScopeError, compare

        try:
            if (args.resume or args.export) and not args.run:
                raise ValueError("--resume and --export require --run")
            roots = resolve_workspace(args.workspace)
            return EXIT_CODES[compare(roots, args, _package(roots, args.strategy))]
        except HistoryScopeError as error:
            print(json.dumps({"status": "blocked", "stage": args.command, "error": str(error)}))
            return 2
        except (ValueError, OSError, RuntimeError, KeyError, TypeError, OverflowError):
            print(json.dumps({"status": "blocked", "stage": args.command,
                              "error": "Check the fixed example, frozen ETF authority, evidence and worker isolation"}))
            return 2
    if args.command == "etf-raw-daily":
        return etf_delayed_raw_cli.dispatch(args)
    if args.command == "etf-income":
        try:
            report = etf_income_intake.prepare(resolve_workspace(args.workspace), args)
        except (ValueError, RuntimeError, OSError, TypeError, KeyError, ArithmeticError):
            print(json.dumps({"status": "error", "stage": "etf-income",
                              "error": "Check the local evidence packet, source digests, scope and permissions"}))
            return 2
        print(json.dumps(report, sort_keys=True))
        return 0
    acquisition = args.command == "acquire-daily" or (args.command == "minimal-etf" and args.mode is not None)
    try:
        if args.command == "update-packs":
            from prajna_core.data.etf_increment import check_options

            check_options(args)
        if args.command not in {"calendar", "diagnose", "financials"}:
            roots = resolve_workspace(args.workspace, strategies_root=args.strategies_root, data_root=args.data_root)
        if args.command == "diagnose":
            selection = args.fields, args.package, args.symbols, args.purpose, args.start, args.end
            if any(v is not None for v in (
                args.version, args.event_version, args.membership_version, args.filing_version, args.action_version,
                args.nav_version,
            )):
                from prajna_core.data.market_storage import validate_market_roots
                from prajna_core.data.published_fields import diagnose_events, diagnose_published

                roots = resolve_workspace(args.workspace, strategies_root=args.strategies_root, data_root=args.data_root)
                validate_market_roots(roots)
                if args.action_version is not None:
                    from prajna_core.data.action_publication import diagnose_action

                    report = diagnose_action(roots.data, args.action_version, *selection)
                elif args.nav_version is not None:
                    from prajna_core.data.nav_publication import diagnose_nav

                    report = diagnose_nav(roots, args.nav_version, *selection)
                elif args.filing_version is not None:
                    from prajna_core.data.filing_publication import diagnose_filings

                    report = diagnose_filings(roots.data, args.filing_version, *selection)
                elif args.membership_version is not None:
                    from prajna_core.data.membership_publication import diagnose_membership

                    report = diagnose_membership(roots.data, args.membership_version, *selection)
                elif args.event_version is not None:
                    report = diagnose_events(roots.data, args.event_version, *selection)
                else:
                    report = diagnose_published(roots.data, args.version, *selection)
            else:
                from prajna_core.data.field_diagnostics import diagnose_fields

                report = diagnose_fields(args.sample, *selection)
        elif args.command == "etf-history":
            from prajna_core.data.etf_history import history

            report = history(roots, args)
            if (args.dataset is None and args.mode == "execute" and args.personal_research
                    and report["status"] in {"recorded", "completed"}
                    and report.get("etf_handoff_version")):
                from prajna_core.data.etf_prepare import register_remembered_history

                if entry := register_remembered_history(roots, report, args.start, args.end):
                    report["discovery_registration"] = entry
        elif args.command == "etf-dataset":
            from prajna_core.data.etf_personal_dataset import (
                DatasetIntakeError,
                prepare_personal_dataset_cut,
                record_personal_dataset_fixture,
                withdraw_personal_dataset_source,
            )

            if args.fixture is not None:
                if any(value is not None for value in (args.source_version, args.confirm, args.warmup)):
                    raise DatasetIntakeError("Synthetic fixture intake cannot be combined with source or cut options")
                report = record_personal_dataset_fixture(roots, args.name, args.fixture)
            elif args.withdraw_source:
                if args.confirm is not None or args.warmup is not None:
                    raise DatasetIntakeError("Source withdrawal cannot be combined with cut options")
                report = withdraw_personal_dataset_source(roots, args.name, source_version=args.source_version)
            else:
                split = {"explore": True} if args.explore else {
                    key: value for key in ("discovery_end", "holdout_years", "discovery_percent")
                    if (value := getattr(args, key)) is not None
                }
                warmup = 120 if args.warmup is None else args.warmup
                report = prepare_personal_dataset_cut(roots, args.name, confirm=args.confirm,
                                                      source_version=args.source_version, warmup=warmup, split=split)
        elif args.command in {"import-membership", "membership"}:
            from prajna_core.data.market_storage import validate_market_roots
            from prajna_core.data.membership import import_membership, read_membership

            validate_market_roots(roots)
            if args.command == "import-membership":
                report = import_membership(roots.data, args.file, args.sha256)
            else:
                report = read_membership(roots.data, args)
        elif args.command == "directory":
            from prajna_core.data.historical_directory import read_directory
            from prajna_core.data.market_storage import validate_market_roots

            validate_market_roots(roots)
            report = read_directory(roots.data, args.version, day=args.date, as_of=args.as_of)
        elif args.command in {"capital", "indicators"}:
            from prajna_core.data.capital import capital_snapshot
            from prajna_core.data.market_storage import validate_market_roots
            from prajna_core.workspace.roots import contains_root

            validate_market_roots(roots)
            protected = (roots.strategies, roots.environment, roots.state_path.parent, roots.root / "PrajnaUniverse")
            if any(contains_root(root, args.file) for root in protected):
                raise ValueError("Supply event evidence outside managed assets")
            report, identities, calendar = capital_snapshot(
                roots.data, args.version, args.file, args.sha256, day=args.date,
                as_of=args.as_of, reported_version=args.reported_version,
            )
            if args.command == "indicators":
                from prajna_core.data.indicators import explain_indicators

                if args.filings and any(contains_root(root, args.filings) for root in (*protected, roots.data)):
                    raise ValueError("Supply filings outside managed assets")
                report = explain_indicators(report, identities, calendar, args, data_root=roots.data)
                if args.assess_use:
                    from prajna_core.data.use_evidence import assess_indicators

                    report = assess_indicators(report, args.assess_use)
        elif args.command == "actions-daily":
            from prajna_core.data.daily_actions import explain_actions
            from prajna_core.data.market_storage import validate_market_roots
            from prajna_core.workspace.roots import contains_root

            validate_market_roots(roots)
            protected = (roots.strategies, roots.environment, roots.state_path.parent, roots.root / "PrajnaUniverse")
            if any(contains_root(root, args.file) for root in protected):
                raise ValueError("Supply action evidence outside managed assets")
            if args.assess_use and args.assess_use not in (args.purpose, "decision"):
                raise ValueError("Use assessment cannot widen the requested action purpose")
            report = explain_actions(roots.data, args.build, args.file, args.sha256, args.basis, args.purpose,
                                     separate_cash=args.separate_cash, reported_version=args.reported_version)
            if args.assess_use:
                from prajna_core.data.use_evidence import assess_action

                report = assess_action(report, args.assess_use, separate_cash=args.separate_cash)
        elif args.command == "storage":
            from prajna_core.data.market_storage import market_storage

            report = market_storage(roots, args.operation, args.to, args.archive, args.sha256)
        elif args.command in {"revision-impact", "recalculate-daily"}:
            from prajna_core.data.daily_revisions import recalculate_daily, revision_impact
            from prajna_core.data.market_storage import validate_market_roots

            validate_market_roots(roots)
            if args.command == "revision-impact":
                report = revision_impact(roots.data, args.receipt)
            else:
                report = recalculate_daily(roots.data, args.receipt, args.name, args.cycle)
        elif args.command == "financials":
            from prajna_core.data.financials import query_financials

            report = query_financials(args)
        elif args.command == "calendar":
            from prajna_core.data.calendar_preview import preview_calendar

            report = preview_calendar(args.sample, args.as_of)
        elif args.command in {"authorize-etf-research", "revoke-etf-research"}:
            from prajna_core.data.etf_research_builds import manage_research_grants
            from prajna_core.data.market_storage import validate_market_roots

            validate_market_roots(roots)
            report = manage_research_grants(roots, args)
        elif args.command in {"acquire-daily", "import-daily", "version", "minimal-etf", "build-daily", "read-build",
                              "cycle-daily", "project-daily", "init-packs", "update-packs", "update-jobs"}:
            from prajna_core.data.market_storage import validate_market_roots
            from prajna_core.data.market_versions import (
                import_daily,
                source_assurance,
                version_report,
            )

            validate_market_roots(roots)

            if args.command in {"import-daily", "minimal-etf"} and args.file is not None:
                from prajna_core.workspace.roots import contains_root

                protected = (roots.strategies, roots.environment, roots.state_path.parent, roots.root / "PrajnaUniverse")
                if any(contains_root(root, args.file) for root in protected):
                    raise ValueError("Supply a daily package outside managed assets")

            if acquisition:
                from prajna_core.data.acquisition import acquire_daily, acquire_selected_etfs

                acquire = acquire_selected_etfs if args.command == "minimal-etf" else acquire_daily
                report = acquire(roots, args)
            elif (args.command == "update-packs" and args.etf_handoff
                  and (args.preview or args.etf_job_until is None)):
                from prajna_core.data.etf_increment import update_etf

                report = update_etf(roots, args)
            elif args.command in {"update-packs", "update-jobs"}:
                from prajna_core.data.update_jobs import manage_updates

                report = manage_updates(roots, args)
            elif args.command == "init-packs":
                from prajna_core.data.sourced_packs import initialize_packs
                from prajna_core.data.standard_references import compose_references

                compose = any(v is not None for v in (
                    args.daily_collection, args.standard_version, args.share_event_versions, args.share_report_versions,
                ))
                initialize = compose_references if compose else initialize_packs
                selection = args.stock_reference is not None or args.selected_standard_version is not None
                etf_only = any(v is not None for v in (
                    args.publish_etf, args.etf_handoff_version, args.derive_etf_date_view,
                ))
                if (args.etf_evidence_purpose is not None or args.etf_field_references is not None) and not etf_only:
                    raise ValueError("ETF field references require the ETF-only handoff")
                if args.standard_source is not None:
                    if args.derive_etf_date_view is not None:
                        raise ValueError("An ETF date view cannot use any source transport")
                    from prajna_core.data.standard_plan import initialize_standard_plan

                    initialize = initialize_standard_plan
                elif any(getattr(args, key) is not None for key in (
                    "stock_archive_reference", "etf_archive_reference", "stock_collection", "etf_price_version",
                    "query_budget", "source_time_budget", "standard_transport",
                )):
                    raise ValueError("Standard source options require --standard-source")
                elif args.publish_standard is not None or args.standard_handoff_version is not None:
                    from prajna_core.data.standard_handoff import initialize_standard_handoff

                    initialize = initialize_standard_handoff
                elif etf_only:
                    from prajna_core.data.etf_handoff import initialize_etf_handoff

                    initialize = initialize_etf_handoff
                elif selection:
                    from prajna_core.data.standard_selection import initialize_selection

                    initialize = initialize_selection
                elif args.etf_symbols is not None or args.etf_price_versions is not None:
                    raise ValueError("ETF price options require a Selected Standard inventory")
                elif any(v is not None for v in (args.standard_windows, args.history_version, args.resume_history)):
                    from prajna_core.data.standard_history import initialize_history

                    initialize = initialize_history
                report = initialize(roots, args, lambda event: print(json.dumps(event), file=sys.stderr, flush=True))
            elif args.command == "project-daily":
                options = {key: getattr(args, key) for key in ("symbols", "fields", "start", "end")}
                if args.research_grant is not None:
                    from prajna_core.data.etf_research_cycles import project_native_etf_cycle

                    report = project_native_etf_cycle(roots, args, options)
                else:
                    from prajna_core.data.daily_cycles import read_daily_projection

                    report = read_daily_projection(
                        roots.data, args.name, args.cycle, label_from=args.label_from, horizon=args.horizon,
                    )
            elif args.command in {"build-daily", "read-build", "cycle-daily"}:
                from prajna_core.data.daily_builds import build_daily, read_daily_build

                selection = dict(symbols=args.symbols, fields=args.fields, start=args.start, end=args.end,
                                 as_of=args.as_of)
                review = args.command != "cycle-daily" and any(getattr(args, key) is not None for key in (
                    "etf_handoff_version", "purpose", "expect_data_kind", "archive_reference", "grant_start",
                    "grant_end", "grant_as_of", "grant_symbols", "grant_fields",
                ))
                if args.command == "build-daily" and args.cycle_reference and args.research_grant is None:
                    raise ValueError("Cycle reference requires a synthetic ETF research grant")
                if args.command != "cycle-daily" and args.research_grant is not None:
                    from prajna_core.data.etf_research_builds import operate_research_build

                    if review:
                        raise ValueError("Research grants cannot be combined with Review authority options")
                    report = operate_research_build(roots, args, selection)
                elif review:
                    from prajna_core.data.etf_builds import operate_etf_build

                    report = operate_etf_build(roots, args, selection)
                elif args.command == "build-daily":
                    report = build_daily(roots.data, args.version, **selection)
                elif args.command == "cycle-daily":
                    if args.research_grant is not None:
                        from prajna_core.data.etf_research_cycles import freeze_native_etf_cycle

                        report = freeze_native_etf_cycle(roots, args, selection)
                    else:
                        from prajna_core.data.daily_cycles import freeze_daily_cycle

                        report = freeze_daily_cycle(
                            roots.data, args.name, args.build, warmup=args.warmup or 0,
                            signal_cutoff=args.signal_cutoff, **selection,
                        )
                else:
                    # A short-lived operator process must exit after projecting the report.
                    # Leave the default reader policy unchanged for research workers.
                    report = read_daily_build(roots.data, args.build, use_threads=False, **selection)
            elif args.command == "minimal-etf":
                from prajna_core.data.minimal_etf import minimal_etf

                if args.no_retry or any(v is not None for v in (
                    args.start, args.end, args.synthetic_sdk, args.synthetic_sha256,
                    args.archive_reference, args.confirm_private_archive,
                )):
                    raise ValueError("Do not combine acquisition options with --file or --version")
                report = minimal_etf(roots.data, args.symbols, args.file, args.sha256, args.version,
                                     source=args.source, license_reference=args.license_reference,
                                     expected_data_kind=args.expect_data_kind)
            elif args.command == "import-daily":
                report = import_daily(roots.data, args.file, args.sha256, source=args.source,
                                      license_reference=args.license_reference, expected_data_kind=args.expect_data_kind)
            else:
                report = version_report(roots.data, args.version)

            # Presentation only: never change a pack's persisted receipt or its digest.
            if args.command in {"import-daily", "version"} and report["status"] == "recorded":
                report["source_assurance"] = source_assurance(report)
        elif args.command == "prepare":
            from prajna_core.registry.compute import prepare_environment

            _, report = prepare_environment(
                roots.root, _package(roots, args.strategy), environment_lock=args.environment_lock,
                wheelhouse=args.wheelhouse,
            )
        elif args.command in {"progress", "cancel"}:
            from prajna_core.data.acquisition_progress import acquisition_progress

            if discovery_only or args.batch is not None or getattr(args, "batches", False):
                from prajna_core.data.scan_schedule import batch_progress

                report = batch_progress(roots.data, args.batch, cancel=args.command == "cancel")
            else:
                report = acquisition_progress(roots.data, args.task, cancel=args.command == "cancel")
        elif args.command == "discover":
            if args.strategy is not None and args.replay_run is None:
                from prajna_core.data.research_cycles import resolve_projection

                args.cycle, args.dev_snapshot = resolve_projection(
                    roots.data, args.strategy, args.cycle, args.dev_snapshot,
                )
            report = _discover(roots, args)
            if args.grid is not None and report["status"] != "error":
                report = daily_display(report)
        elif args.command == "runs":
            from prajna_core.data.research_cycles import find_runs

            report = find_runs(roots.data, args.strategy, variant=args.variant, cycle_id=args.cycle, run=args.run)
            report = daily_display(report)
        elif args.command == "cycles":
            from prajna_core.data.research_cycles import cycle_records

            report = {"status": "recorded", "cycles": cycle_records(roots.data / "market_data", args.strategy)}
        elif args.command == "receipt":
            from prajna_core.data.history_receipts import read_snapshot_receipt

            report = read_snapshot_receipt(roots.data, args.receipt)
        elif args.command == "rebuild":
            from prajna_core.data.auto_history import rebuild_history

            report = rebuild_history(roots.data, Path(args.replay_data_root).expanduser(), args.build)
        else:
            from prajna_core.adapters import legacy_v1
            from prajna_core.contracts.data import DateRange
            from prajna_core.data import auto_history

            package = _package(roots, args.strategy)
            declared = _requirement(package)
            resume = getattr(args, "resume", None)
            refresh = getattr(args, "refresh", False)
            if resume:
                from prajna_core.data.acquisition_progress import acquisition_progress

                previous = acquisition_progress(roots.data, resume)
                saved = previous["request"]["requirement"]
                refresh = refresh or previous["request"]["refresh"]
                args.new_cycle = args.new_cycle or "new_cycle_clock" in previous["request"]
                args.date_axis = args.date_axis or saved["date_axis"]
                args.symbols = args.symbols or saved["universe"]
                if not args.start and not args.end and saved["history_range"] != "auto":
                    args.start, args.end = saved["history_range"]["start"], saved["history_range"]["end"]
                if args.date_axis != "observed_union":
                    raise ValueError("Resume requires observed_union.")
            if bool(args.start) != bool(args.end):
                raise ValueError("--start and --end must be supplied together.")
            target = (DateRange(args.start, args.end) if args.start is not None else declared.history_range)
            request = {"date_axis": args.date_axis} if args.date_axis is not None else {}
            config, sources = package_defaults(roots.root, package, request)
            if args.start is not None:
                config["history_range"], sources["history_range"] = target.to_json(), "request"
            axis = config["date_axis"]
            requirement = replace(declared, universe=args.symbols or declared.universe, history_range=target, date_axis=axis)
            if refresh and (axis != "observed_union" or not args.start):
                raise ValueError("--refresh requires observed_union and explicit --start and --end.")
            coverage_only = (
                refresh or set(requirement.universe) != set(declared.universe)
                or (axis == "authority" and target != declared.history_range)
            )
            new_cycle = getattr(args, "new_cycle", False)
            if new_cycle and (coverage_only or axis != "observed_union"):
                raise ValueError("--new-cycle requires full-strategy observed sync.")
            if not coverage_only and requirement.universe != declared.universe:
                requirement = replace(requirement, universe=declared.universe)
            collected_at = args.collected_at or datetime.now(UTC).isoformat()
            source = Path(args.supporting_archive).resolve() if args.supporting_archive else None
            if source is None and args.collected_at and not legacy_v1.provider_test_url():
                raise ValueError("--collected-at requires a support archive or isolated loopback provider.")
            if axis == "observed_union":
                from prajna_core.data.observed_history import (
                    preview_observed_history,
                    sync_observed_history,
                )
                from prajna_core.market.pit import observed_signal_clock

                if source is not None:
                    raise ValueError("Observed history does not take a supporting authority archive.")
                clock = observed_signal_clock(package.manifest.schedule_policy)
                if args.command == "plan":
                    report = preview_observed_history(requirement, collected_at=collected_at)
                else:
                    report = sync_observed_history(
                        roots.data, requirement, collected_at=collected_at, coverage_only=coverage_only,
                        cycle_clock=clock, new_cycle=new_cycle,
                        strategy_id=args.strategy, resume=resume, refresh=refresh,
                    )
                report.setdefault("observed_signal_clock", clock)
            elif args.command == "plan":
                report = auto_history.preview_history(
                    roots.data, requirement, source, collected_at=collected_at, coverage_only=coverage_only,
                )
            else:
                report = auto_history.sync_history(
                    roots.data, requirement, source, collected_at=collected_at, coverage_only=coverage_only,
                )
            report = daily_display({
                "strategy_id": args.strategy, "effective_config": config, "config_sources": sources, **report,
            })
            if coverage_only:
                report["request_scope"] = "shared_data_only"
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError):
        if (args.command not in {"etf-history", "etf-dataset", "authorize-etf-research", "revoke-etf-research"}
                and (args.command not in {"build-daily", "read-build", "cycle-daily", "project-daily"} or args.research_grant is None)):
            raise
        report = {"status": "error", "stage": args.command, "error": "Invalid ETF research scope or evidence"}
    except (ValueError, OSError, RuntimeError) as error:
        sourced_run = args.command == "init-packs" and (args.source or (
            args.standard_source and args.standard_transport and args.execute
        ))
        if args.command == "etf-history":
            from prajna_core.contracts.acquisition import AcquisitionRejected
            from prajna_core.data.etf_history import HistoryError
            from prajna_core.data.etf_research_grants import ResearchBuildError

            reason = (error.issue.value if isinstance(error, AcquisitionRejected)
                      else str(error) if isinstance(error, (HistoryError, ResearchBuildError))
                      else "Invalid ETF history scope, storage or evidence")
        elif args.command == "etf-dataset":
            from prajna_core.data.etf_personal_dataset import DatasetIntakeError

            reason = str(error) if isinstance(error, DatasetIntakeError) else "Cannot verify the personal ETF dataset or cut"
        elif acquisition or sourced_run:
            from prajna_core.contracts.acquisition import AcquisitionIssue, AcquisitionRejected

            reason = AcquisitionIssue.UNKNOWN
            if type(error) is AcquisitionRejected and type(error.issue) is AcquisitionIssue:
                reason = error.issue
        elif args.command == "update-packs" and args.etf_handoff:
            from prajna_core.data.etf_handoff import ETFHandoffError

            reason = str(error) if isinstance(error, ETFHandoffError) else "Invalid ETF update scope, clock or evidence"
        elif (args.command in {"authorize-etf-research", "revoke-etf-research"}
              or (args.command in {"build-daily", "read-build", "cycle-daily", "project-daily"} and args.research_grant is not None)):
            from prajna_core.data.etf_research_grants import ResearchBuildError
            from prajna_core.data.etf_research_preferences import ETFPreferenceError

            reason = (str(error) if isinstance(error, (ResearchBuildError, ETFPreferenceError))
                      else "Invalid ETF research scope or evidence")
        elif args.command == "cycle-daily":
            from prajna_core.data.daily_cycles import CycleProtectionError

            # Do not distinguish shared protection from an ordinary scope refusal.
            reason = "Selection outside daily Build" if isinstance(error, CycleProtectionError) else str(error)
        elif args.command in {"build-daily", "read-build"} and args.etf_handoff_version is not None:
            reason = "Invalid ETF Build scope, grant, cutoff or evidence"
        elif args.command == "init-packs" and any(v is not None for v in (
            args.publish_etf, args.etf_handoff_version, args.derive_etf_date_view,
        )):
            from prajna_core.data.etf_handoff import ETFHandoffError

            reason = str(error) if isinstance(error, ETFHandoffError) else "Invalid ETF scope, permission or evidence"
        else:
            reason = str(error)
        report = {"status": "error", "stage": args.command, "error": reason}
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii="display_labels" not in report))
    return EXIT_CODES.get(report["status"], 2)


if __name__ == "__main__":
    sys.exit(main())
