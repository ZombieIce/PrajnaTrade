"""Independent price-only Discovery using the standard planner, runner and report store."""

import re
from datetime import UTC, datetime

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data import etf_research_reports as reports
from prajna_core.data import etf_threshold_reports as store
from prajna_core.data.development_prices import (
    active,
    first_use,
    open_prices,
    price_version,
    projection,
)
from prajna_core.data.etf_scoring_window import scoring_sessions, window_spec
from prajna_core.data.market_objects import direct_identity, file_identity
from prajna_core.market.pit import observed_signal_clock
from prajna_core.registry.packages import load_package, strategies_root
from prajna_core.workspace.storage import validate_private_directory

SCHEMA = "development-prices-v1"


def summary(data):
    from prajna_core.data.etf_events import native_etf_coverage

    return native_etf_coverage(
        data["selection"],
        data["observations"],
        data["warmup"] + data["dev_calendar"],
        data["data_kind"],
    )


def dispatch(roots, args, *, plan_for_schedule, attempt, split_options, error):
    if (
        not args.dataset
        or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.dataset)
        or any(
            getattr(args, k, None)
            for k in (
                "cycle",
                "name",
                "research_grant",
                "from_study",
                "study_run",
                "dataset_run",
                "inherit_cycle",
                "validation_evidence",
                "validation_original_run",
                "dividends",
                "income_version",
                "template",
                "selected_basket",
                "renew_from",
            )
        )
        or getattr(args, "warmup", None) is not None
        or getattr(args, "format", None) == "html"
        or args.action not in ("run", "preview", "resume", "compare")
        or (args.action == "preview" and split_options(args))
    ):
        raise error("Expected a named Development price request")
    metadata = roots.state_path.parent
    control = metadata / "price-windows" / (args.dataset + ".json")
    validate_private_directory(metadata)
    validate_private_directory(control.parent)
    if (
        roots.data != roots.root / "PrajnaData"
        or roots.strategies != roots.root / "PrajnaStrategies"
        or roots.data.resolve() != roots.data
        or roots.strategies.resolve() != roots.strategies
    ):
        raise error("Use direct private roots for price Discovery")
    original = control.lstat()
    window = active(control)
    if "snapshot" not in window:
        if args.action != "run" or args.dataset_version is not None or args.preview_id is not None:
            raise error("Run the authorized named portfolio first")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", args.strategy) or not re.fullmatch(
            r"[a-z][a-z0-9_-]{0,63}", args.run
        ):
            raise error("Expected a strategy and a new trial name")
        if args.symbols and not set(args.symbols) <= set(window["symbols"]):
            raise error("Unexpected ETF selection")
        if args.score_start:
            scoring_sessions(
                window["warmup"], window["development"], args.score_start, args.score_end
            )
        first_use(roots.data, control, window)
        original = control.lstat()
        window = active(control)
    version = price_version(window)
    if args.dataset_version not in (None, version):
        raise error("Unknown price version")
    parent = metadata / "price-reports" / version
    binding = {"version": version, "name": args.dataset, "snapshot": window["snapshot"]}

    initial = direct_identity(control)
    if initial != file_identity(original):
        raise PermissionError("Changed authorization")

    def checkpoint():
        if direct_identity(control) != initial or (
            window["expires"] and datetime.fromisoformat(window["expires"]) <= datetime.now(UTC)
        ):
            raise PermissionError("Development window expired or changed")

    files = {}

    def pin(path):
        checkpoint()
        if path.stem not in window["objects"]:
            raise PermissionError("Unbound price file")
        files[path] = direct_identity(path)

    def path(run):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", run):
            raise ValueError("Invalid trial name")
        return parent / run

    def restore(run):
        row = store.reopen_trial(path(run), binding, checkpoint, schema=SCHEMA)
        if row["run_name"] != run or row["version_id"] != version or row["scope"] != "development":
            raise ValueError("Wrong trial")
        return row

    def output(value):
        text = canonical_json(value)
        checkpoint()
        print(text)
        return 0

    if args.action in ("compare", "resume") and args.symbols:
        raise ValueError("Use the original named receipt")
    if args.action == "resume":
        if args.run is None:
            return output(
                {
                    "dataset": args.dataset,
                    "runs": sorted(
                        p.name
                        for p in parent.glob("*")
                        if p.is_dir() and not p.name.startswith(".")
                    ),
                }
            )
        report = restore(args.run)
        if args.verify_inputs:
            verified = projection(open_prices(roots.data, window), window, report, before_read=pin)
            if digest(verified) != report["input_digest"]:
                raise ValueError("Input evidence changed")
        return output(report)
    if args.action == "compare":
        if not args.run or not 2 <= len(args.run) <= 20:
            raise ValueError("Expected two to twenty trials")
        return output(
            reports.compare_trials(
                [restore(run) for run in args.run], robustness=args.robustness, price_windows=True
            )
        )
    if not re.fullmatch(r"[a-z][a-z0-9_]*", args.strategy):
        raise ValueError("Invalid strategy")
    warmup, days = window["warmup"], window["development"]
    if args.score_start:
        warmup, days = scoring_sessions(warmup, days, args.score_start, args.score_end)
    symbols = sorted(args.symbols or window["symbols"])
    if len(set(symbols)) != len(symbols) or not set(symbols) <= set(window["symbols"]):
        raise ValueError("Unexpected ETF selection")
    if args.action == "run":
        target = path(args.run)
        store.require_fresh(target)
    checkpoint()
    lake = open_prices(roots.data, window)
    data = projection(
        lake,
        window,
        dict(symbols=symbols, warmup=warmup, development=days, version_id=version, share_events=[]),
        before_read=pin,
    )
    checkpoint()
    coverage = summary(data)
    if any(
        item["first_session"] != warmup[0]
        or any(issue["session"] == warmup[0] for issue in item.get("session_issues", ()))
        for item in coverage.values()
    ):
        raise error("Unverified starting prices or trading status")
    schedule = dict(
        name=args.dataset,
        status="planned",
        selection={"symbols": symbols},
        coverage=coverage,
        data_kind="real",
        version_id=version,
        warmup=warmup,
        development=days,
        score_start=days[0],
        reused_cycle=False,
        boundary_source="development_window",
        inherited_cycle_id=None,
        validation_overlap_status="unknown",
        validation_overlap_count=None,
    )
    if args.score_start:
        schedule["scoring_window"] = window_spec(args.score_start, args.score_end)
    plan, package = plan_for_schedule(roots, args, schedule, {}, binding)
    plan.update(dataset=args.dataset, data_layout="ducklake", snapshot=window["snapshot"])
    for key in ("reused_cycle", "inherited_cycle_id"):
        del plan[key]
    if args.action == "preview":
        return output(plan)
    if args.preview_id not in (None, plan["preview_id"]):
        raise error("Preview no longer matches")
    data["share_events"] = plan["share_events"]

    def final():
        checkpoint()
        if active(control) != window or any(direct_identity(p) != pin for p, pin in files.items()):
            raise PermissionError("Changed inputs")
        latest = load_package(strategies_root(roots.strategies) / args.strategy)
        if latest.identity(plan["parameters"]).to_json() != plan["package"]:
            raise PermissionError("Changed package")

    final()
    result = attempt(roots, args, plan, package, data, checkpoint)
    if result["status"] == "failed":
        raise error(result["reason"])
    report = {
        **plan,
        "run_name": args.run,
        "dev_calendar": days,
        "frozen_warmup": window["warmup"],
        "frozen_development": window["development"],
        "clock": observed_signal_clock(),
        "gaps": data["gaps"],
        "exploration_only": True,
        "input_digest": digest(data),
        **result,
    }
    store.seal_trial(target, report, binding, final, schema=SCHEMA)
    return output(report)
