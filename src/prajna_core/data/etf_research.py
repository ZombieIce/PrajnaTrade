"""Operator-only ETF portfolio research using a fixed Development projection."""

import json
import os
import re
from contextlib import contextmanager

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data import etf_research_reports as reports
from prajna_core.data.etf_scoring_window import ScoringWindowError, window_spec
from prajna_core.workspace.roots import resolve_workspace

_TEMPLATES = ("permanent", "fixed", "all_weather", "inverse_volatility", "erc")


def register(commands, single):
    parser = commands.add_parser("etf", allow_abbrev=False,
                                 help="Preview, run or reopen private ETF portfolio Discovery")
    parser.add_argument("--workspace", action=single)
    actions = parser.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("preview", "Read-only coverage, portfolio, cost and schedule preview"),
        ("run", "Run a named price portfolio directly or confirm a preview, storing a new private trial"),
        ("compare", "Compare named trials without rerunning strategies"),
        ("resume", "List trials or reopen one without rerunning strategies"),
        ("freeze-cut", "Legacy Grant only. Preview or confirm a first custom cut. Named datasets use prajna-data etf-dataset"),
    ):
        command = actions.add_parser(action, allow_abbrev=False, help=help_text)
        if action == "freeze-cut":
            command.add_argument("--name", required=True, action=single)
            command.add_argument("--research-grant", required=True, action=single)
            command.add_argument("--warmup", type=int, action=single, help="Shared history sessions (default 120)")
            command.add_argument("--preview-id", action=single, help="Confirm the exact cut from this action's preview")
            _register_split(command, single, required=True)
            continue
        command.add_argument("--name", action=single, help="Study name; omit to recover a unique frozen study")
        authority = command.add_mutually_exclusive_group()
        authority.add_argument("--research-grant", action=single, help="Explicit local authority; omit to recover")
        authority.add_argument("--dataset", action=single, help="Name of an authorized frozen personal ETF dataset")
        command.add_argument("--dataset-version", action=single, help="Require this exact personal dataset version")
        command.add_argument("--symbols", nargs="+", action=single, help="Exact ETF basket for recovery")
        command.add_argument("--cycle", action=single, help="Exact cycle returned by a prior study selection")
        if action in ("preview", "run"):
            for bound in ("start", "end"):
                command.add_argument(f"--score-{bound}", action=single,
                                     help=f"Inclusive scoring {bound} session in the named frozen dataset")
            command.add_argument("--strategy", required=True, action=single, help="External Strategy Package ID")
            command.add_argument("--template", choices=_TEMPLATES, action=single,
                                 help="New package only; omit to load existing Python")
            command.add_argument("--parameters", action=single, help="JSON parameter overrides")
            command.add_argument("--warmup", type=int, action=single, help="Shared history sessions (default 120)")
            command.add_argument("--dividends", choices=("reviewed", "research"), action=single,
                                 help="Choose strict reviewed or personal research income; incomplete coverage stays price-only")
            command.add_argument("--income-version", action=single, help="Pinned prajna-data etf-income version for research")
            command.add_argument("--validation-original-run", action=single,
                                 help="Require exactly reproduced ledgers from this selected prior named Development run")
            command.add_argument("--validation-evidence", action="store_true",
                                 help="Pin this newly executed named price-only Discovery for later inspection")
            command.add_argument("--include-cash", action="store_true", help="Include zero-interest CASH in controls")
            command.add_argument("--from-study", action=single, help="Name a previous ETF study supplying only its frozen cut")
            command.add_argument("--inherit-cycle", action=single,
                                 help="Require a compatible earlier boundary; never inherit its read grant")
            command.add_argument("--label", action=single, help="Human-readable study name")
        if action == "preview":
            _register_split(command, single)
        if action == "run":
            command.add_argument("--preview-id", action=single,
                                 help="Confirm the exact preview. Optional only for a price-only --dataset run "
                                      "without Validation evidence.")
            command.add_argument("--run", required=True, action=single)
        if action == "resume":
            command.add_argument("--run", action=single)
            command.add_argument("--verify-inputs", action="store_true",
                                 help="With --dataset, also reopen and verify the original input metadata")
        if action == "compare":
            command.add_argument("--robustness", action="store_true",
                                 help="Report period returns and recorded parameter coverage")
            which = command.add_mutually_exclusive_group(required=True)
            which.add_argument("--run", nargs="+", action=single)
            which.add_argument("--dataset-run", action="append", help="Compare saved named dataset/run pairs; repeat 2–20 times")
            which.add_argument("--study-run", action="append", help="Compare saved baskets by study/run; repeat 2–20 times")
        if action in ("resume", "compare"):
            command.add_argument("--format", choices=("json", "html"), action=single,
                                 help="Print a private offline HTML report or the original JSON")


def _register_split(command, single, *, required=False):
    split = command.add_mutually_exclusive_group(required=required)
    split.add_argument("--discovery-end", action=single, help="Preview an inclusive Discovery cutoff (YYYY-MM-DD)")
    split.add_argument("--holdout-years", type=int, action=single, help="Preview N recent calendar years reserved")
    split.add_argument("--discovery-percent", type=int, action=single,
                       help="Preview Discovery percentage of post-warmup sessions (1–99)")


def _split_options(args):
    return {key: value for key in ("discovery_end", "holdout_years", "discovery_percent")
            if (value := getattr(args, key, None)) is not None}


_OVERLAP = ("validation_overlap_status", "validation_overlap_count")


class TrialError(ValueError):
    """Public operator guidance, never worker output or a local path."""


class StudyChoice(TrialError):
    def __init__(self, choices):
        super().__init__("Multiple matching ETF studies. Choose by study, basket, strategy and Development dates.")
        self.choices = choices


def _parameters(raw):
    def unique(items):
        if len(dict(items)) != len(items):
            raise TrialError("Duplicate parameter; supply each value once")
        return dict(items)

    value = {} if raw is None else json.loads(raw, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise TrialError("Expected a JSON parameter object")
    return value


@contextmanager
def _allocation_errors(template):
    """Only expose known configuration rules, never raw parser or storage errors."""
    try:
        yield
    except SyntaxError:
        raise TrialError("Fix the Python syntax in your Strategy Package (start with strategy/decision.py).") from None
    except ValueError as error:
        key = str(error)
        if key == "Asset and CASH weights must sum to 1 and be within [0, 1]" and template == "all_weather":
            raise TrialError("Group budgets plus cash_weight must sum to 1.") from None
        hint = {
            "Weights include assets outside the declared ETFs":
                "Use only the declared ETFs and CASH in weights.",
            "Asset and CASH weights must sum to 1 and be within [0, 1]":
                "Set ETF and CASH weights within [0, 1] and make them sum to 1.",
            "weights has an invalid amount or symbol":
                "Set nonnegative weights for the declared ETFs and optionally CASH.",
            "groups must allocate the full budget within each sleeve":
                "Set one within fraction per group member; within fractions must sum to 1.",
            "groups must be disjoint subsets of the declared ETFs":
                "Use only declared ETFs, once each across groups; set cash_weight separately.",
            "groups must cover the declared ETFs":
                "Include every declared ETF in the groups.",
        }.get(key)
        if key == "Parameters do not satisfy parameter_schema":
            hint = ("Set groups with members and a positive budget, and cash_weight in [0, 1)."
                    if template == "all_weather" else "Check --parameters and the strategy's parameter schema.")
        if hint is None:
            raise
        raise TrialError(hint) from None


def _split_advisory(schedule):
    """Serialize only a prospective Discovery window, never a run or protected history."""
    keys = ("status", "data_kind", "version_id", "formal_validation_eligible", "shadow_eligible",
            "split_preview_only", "advisory")
    report = {"scope": "development", **{key: schedule[key] for key in keys}}
    if schedule["status"] == "partial":
        return {**report, "reason": schedule["reason"]}
    window = schedule["window"]
    return {
        **report, "name": schedule["name"], "symbols": sorted(schedule["coverage"]),
        "window": {key: window[key] for key in ("warmup_start", "score_start", "score_end", "reasons")},
        "warmup_sessions": len(schedule["warmup"]), "scoring_sessions": len(schedule["development"]),
        "coverage": {sym: {key: value[key] for key in ("sessions", "complete_sessions", "missing_fields")}
                     for sym, value in schedule["coverage"].items()},
        **{key: schedule[key] for key in _OVERLAP},
    }


def _plan(roots, args):
    from prajna_core.data.etf_prepare import preview_etf_discovery

    if not re.fullmatch("[a-z][a-z0-9_]*", args.strategy):
        raise TrialError("Use a lower-case strategy ID")
    split = _split_options(args)
    if split and args.cycle is not None:
        raise TrialError("Split previews apply only to new ETF cycles. Omit split options to reuse the frozen cut.")
    schedule = preview_etf_discovery(roots, name=args.name, research_grant=args.research_grant,
                                     warmup=args.warmup, inherit_cycle=args.inherit_cycle,
                                     renew_from=getattr(args, "renew_from", None),
                                     **({"split": split} if split else {}),
                                     **({"symbols": args.selected_basket} if getattr(args, "selected_basket", None) else {}))
    renewal = getattr(args, "renew_from", None)
    pin = {"grant": args.research_grant, **({"renew_from": renewal} if renewal is not None else {})}
    return _plan_for_schedule(roots, args, schedule, split, pin)


def _plan_for_schedule(roots, args, schedule, split, pin):
    """Build the strategy plan from a trusted scope, not from a caller-supplied authority claim."""
    from prajna_core.data.etf_events import share_events
    from prajna_core.registry.packages import load_package, strategies_root
    from prajna_core.registry.portfolio import (
        portfolio_options,
        preview_portfolio_package,
        validate_allocation,
    )

    if schedule["status"] == "partial":
        return (_split_advisory(schedule) if split else schedule), None
    if schedule["status"] != "planned":
        raise TrialError("No authorized research plan")
    if getattr(args, "validation_evidence", False) and schedule["data_kind"] != "synthetic":
        raise TrialError("Real Validation execution proof is not enabled; preserve the original Discovery run")
    symbols = sorted(schedule["selection"]["symbols"])
    directory = strategies_root(roots.strategies) / args.strategy
    if directory.is_symlink():
        raise TrialError("Use a direct external Strategy Package")
    overrides = _parameters(args.parameters)
    if args.template:
        if directory.exists():
            raise TrialError("Package already exists. Omit --template and preview the existing Python.")
        with _allocation_errors(args.template):
            package = preview_portfolio_package(args.strategy, symbols, template=args.template, parameters=overrides)
    else:
        with _allocation_errors(None):
            package = load_package(directory)
    manifest = package.manifest
    if (manifest.strategy_id != args.strategy or len(manifest.data_requirements) != 1
            or sorted(manifest.data_requirements[0].universe) != symbols):
        raise TrialError("Strategy and granted ETF portfolio differ")
    with _allocation_errors(args.template or package.parameters.get("template")):
        parameters = package.normalized_parameters(overrides)
        validate_allocation(symbols, parameters)
    required = max(manifest.warmup_sessions, manifest.history_requirements.get("bars", 0))
    if parameters.get("template") in ("erc", "inverse_volatility"):
        required = parameters["window"]
    if required > len(schedule["warmup"]):
        raise TrialError("Insufficient fixed warmup. Use one shared compute-only prefix for every comparison.")
    if split:
        portfolio_options(roots.root, package)  # Keep package/options validation even without an execution preview.
        return _split_advisory(schedule), None
    plan = {
        "scope": "development", "status": "planned", "name": schedule["name"],
        **({"in_sample": True} if schedule.get("in_sample") else {}),
        "strategy_id": args.strategy, "label": args.label or args.strategy, "symbols": symbols,
        "package": package.identity(parameters).to_json(), "parameters": parameters,
        "coverage": schedule["coverage"],
        "share_events": share_events(symbols, schedule["warmup"] + schedule["development"],
                                     data_kind=schedule["data_kind"]),
        "valuation_policy": {
            "confirmed_halt": "reference_only_no_fill", "missing_open": "no_fill",
            "missing_quote": "no_mark", "missing_previous_close": "no_mark",
            "missing_event_evidence": "unresolved_conversion", "anomalous_price_jump": "checked_at_run",
        },
        "options": portfolio_options(roots.root, package),
        "benchmark_name": "monthly_equal_weight" if len(symbols) > 1 else "buy_and_hold",
        "benchmark_includes_cash": args.include_cash, "cash_interest": 0,
        "minimum_commission": 0, "stamp_duty": 0, "lot_size": 100,
        "decision": "Asia/Shanghai 15:31", "execution": "next_unadjusted_open_proxy",
        "limitations": ["price_return_only", "no_dividends", "not_confirmed_fills", "no_open_status_proof"],
        "formal_validation_eligible": False, "shadow_eligible": False,
        **{k: schedule[k] for k in ("data_kind", "version_id", "warmup", "development",
                                   "score_start", "reused_cycle", "boundary_source", "inherited_cycle_id", *_OVERLAP)},
    }
    if "scoring_window" in schedule:
        plan["scoring_window"] = schedule["scoring_window"]
    if "window" in schedule:
        plan["window"] = schedule["window"]
    if getattr(args, "dividends", None):
        from prajna_core.data.etf_income_intake import resolve_income

        plan["dividend_evidence"] = resolve_income(
            roots, args.dividends, getattr(args, "income_version", None), symbols,
            plan["warmup"] + plan["development"], plan["data_kind"],
        )
        complete = plan["dividend_evidence"]["complete"]
        plan["limitations"] = [s for s in plan["limitations"] if s not in ("no_dividends", "price_return_only")]
        if not complete:
            plan["limitations"].extend(["price_return_only", "dividend_coverage_incomplete"])
    if getattr(args, "validation_evidence", False):
        plan["requested_validation_evidence"] = True
        if "validation_original" in pin:
            plan["validation_original"] = pin["validation_original"]
    plan["preview_id"] = digest({"plan": plan, **pin, "template": args.template,
                                 "requested_warmup": args.warmup})
    return plan, package


def _attempt(roots, args, plan, package, projection, checkpoint, *, decision_scope=None):
    from prajna_core.data.etf_portfolio import run_portfolio
    from prajna_core.registry.compute import prepare_environment
    from prajna_core.registry.portfolio import create_portfolio_package
    from prajna_core.registry.runner import IsolationUnavailable

    if args.template:
        package = create_portfolio_package(roots.strategies, args.strategy, plan["symbols"],
                                           template=args.template, parameters=_parameters(args.parameters))
    if package.identity(plan["parameters"]).to_json() != plan["package"]:
        raise TrialError("Package differs from preview")
    try:
        if "requirements.txt" in package.sources:
            package, _ = prepare_environment(roots.root, package)
        proof = None
        if plan.get("requested_validation_evidence"):
            from prajna_core.workspace.installed_runtime import validation_runtime_pin

            package.verified_library()
            proof = {
                "schema": "named_etf_execution_proof_v1",
                "runtime": validation_runtime_pin(roots, projection["data_kind"]),
                "strategy_identity": package.identity(plan["parameters"]).to_json(),
                "environment_lock": package.environment.key if package.environment is not None else None,
            }
        result = run_portfolio(projection, package, plan["parameters"], options=plan["options"],
                             score_start=plan["score_start"], checkpoint=checkpoint,
                             **({"decision_scope": decision_scope} if decision_scope else {}),
                             include_cash=plan["benchmark_includes_cash"],
                             **({"research_income": projection["dividend_evidence"]}
                                if getattr(args, "dividends", None) == "research" else {}))
        if proof is not None:
            package.verified_library()
            if (result["status"] != "completed"
                    or validation_runtime_pin(roots, projection["data_kind"]) != proof["runtime"]):
                raise TrialError("The selected run did not complete with the same installed runtime")
            if "validation_original" in plan:
                expected = plan["validation_original"]["accounts"]
                if any(digest(result[key]) != expected[key] for key in ("candidate", "benchmark", "buy_hold")):
                    raise TrialError("New Discovery differs from the original three account ledgers")
                rules = plan["validation_original"]["rules"]
                if any(digest(result[key]) != expected_digest for key, expected_digest in rules.items()):
                    raise TrialError("New Discovery differs from the original execution and benchmark rules")
            result["validation_execution_proof"] = proof
        return result
    except (ValueError, ArithmeticError) as error:
        # Never persist worker output, arbitrary exception text or an expired grant.
        checkpoint()
        reason = "isolation_unavailable" if isinstance(error, IsolationUnavailable) else "decision_failed"
        return {"status": "failed", "reason": reason, "research_identity": digest({
            "preview": plan["preview_id"], "cycle": projection.get("cycle_id", projection.get("version_id")), "evidence": digest(projection),
            "package": package.identity(plan["parameters"]).to_json(),
        })}


def _run(roots, args, view, meta, selection, binding, plan, package):
    from prajna_core.data.etf_events import share_events
    from prajna_core.data.etf_threshold_reports import require_fresh

    if (plan["warmup"] + plan["development"] != list(meta["warmup"]) + list(meta["dev_calendar"])
            or plan["version_id"] != meta["version_id"] or plan["symbols"] != selection["symbols"]
            or plan["data_kind"] != meta["data_kind"]):
        raise TrialError("Frozen ETF inputs differ from the preview")
    events = share_events(selection["symbols"], meta["warmup"] + meta["dev_calendar"], data_kind=meta["data_kind"])
    if events != plan["share_events"]:
        raise TrialError("ETF share event evidence changed; preview again")
    path = _trial_path(roots, meta["cycle_id"], args.run, binding)
    require_fresh(path)
    if "dividend_evidence" in plan:
        from prajna_core.data.etf_income_intake import resolve_income

        evidence = resolve_income(
            roots, args.dividends, getattr(args, "income_version", None), selection["symbols"],
            meta["warmup"] + meta["dev_calendar"], meta["data_kind"],
        )
        if evidence != plan["dividend_evidence"]:
            raise TrialError("ETF dividend evidence changed; preview again")
    projection = (view.portfolio_projection(expected_layout=plan["data_layout"], **selection) if "dataset_id" in binding
                  else view.observations(**selection))
    if "scoring_window" in plan:
        if projection["warmup"] != plan["warmup"] or projection["dev_calendar"] != plan["development"]:
            raise TrialError("Projected ETF sessions differ from the confirmed scoring window")
        projection["scoring_window"] = plan["scoring_window"]
    projection["share_events"] = events
    if "dividend_evidence" in plan:
        projection["dividend_evidence"] = evidence
    view.checkpoint()
    scoped = ("dataset_id" in binding and plan.get("data_layout") in {
                  "frozen_columns", "member_file", "daily_partitions",
                  "member_file+frozen_columns", "daily_partitions+frozen_columns",
              }
              and "dividend_evidence" not in plan
              and not plan.get("requested_validation_evidence") and not args.template
              and "requirements.txt" not in package.sources and view.can_scope_decisions()
              and ("frozen_columns" not in plan["data_layout"] or bool(view.layout_proof())))
    if scoped:
        attempt = _attempt(roots, args, plan, package, projection, view.decision_checkpoint,
                           decision_scope=view.decision_scope)
    else:
        attempt = _attempt(roots, args, plan, package, projection, view.checkpoint)

    def publication_check():
        view.checkpoint()
        if scoped:
            from prajna_core.registry.packages import load_package, strategies_root
            from prajna_core.workspace.roots import read_workspace_state
            from prajna_core.workspace.setup import verified_discovery_entry

            verified_discovery_entry(roots, read_workspace_state(roots.root))
            current = load_package(strategies_root(roots.strategies) / args.strategy)
            if current.identity(plan["parameters"]).to_json() != plan["package"]:
                raise TrialError("Strategy changed during execution")
            view.checkpoint()
        if "dataset_id" in binding and named_price_request(args):
            view.check_admitted_inputs()

    report = {
        **plan, "run_name": args.run, "dev_calendar": plan["development"],
        "frozen_warmup": meta.get("parent_warmup", meta["warmup"]),
        "frozen_development": meta.get("parent_development", meta["dev_calendar"]),
        **{k: meta[k] for k in ("cycle_id", "dev_snapshot_id", "frozen_id", "build_id", "clock")},
        "gaps": projection["gaps"], "exploration_only": True, **attempt,
    }
    reports.save(path, report, binding, publication_check)
    return report


@contextmanager
def _portfolio_view(roots, name, cycle, key):
    from prajna_core.data.etf_research_cycles import native_etf_discovery
    from prajna_core.data.etf_research_grants import PORTFOLIO_DISCOVERY_FIELDS

    with native_etf_discovery(roots, name, cycle, key, allow_real_prices=True, portfolio=True) as view:
        meta = view.metadata
        days = meta["warmup"] + meta["dev_calendar"]
        selection = dict(symbols=sorted(meta["selection"]["symbols"]), fields=list(PORTFOLIO_DISCOVERY_FIELDS),
                         start=days[0], end=days[-1])
        evidence = view.evidence(**selection)
        binding = {"cycle_id": cycle, "grant_id": key, "evidence_id": evidence["evidence_id"],
                   "version_id": meta["version_id"], "snapshot": meta["dev_snapshot_id"]}
        yield view, meta, selection, binding


def _trial_path(roots, cycle, run, binding=None):
    if binding is not None and "dataset_id" in binding:
        return reports.personal_trial_path(roots, cycle, run, **{
            key: binding[key] for key in ("dataset_id", "frozen_id", "snapshot")
        })
    return reports.trial_path(roots, cycle, run)


def _trial_names(roots, cycle, binding=None):
    directory = _trial_path(roots, cycle, "index", binding).parent
    return sorted(p.name for p in directory.glob("*") if p.is_dir() and not p.name.startswith("."))


def _deliver(roots, args, name, cycle, plan=None, package=None):
    with _portfolio_view(roots, name, cycle, args.research_grant) as active:
        return _consume_discovery(roots, args, name, cycle, *active, plan=plan, package=package)


def _consume_discovery(roots, args, name, cycle, view, meta, selection, binding, *, plan=None, package=None):
    """Consume an entered, authenticated Development view; never construct authority here."""
    def restore(run):
        if "dataset_id" in binding:
            from prajna_core.data.etf_personal_comparison import restore_personal_trial

            return restore_personal_trial(roots, view, meta, selection, binding, run)
        return reports.restore(_trial_path(roots, cycle, run, binding), binding, view.checkpoint)

    html = getattr(args, "format", "json") == "html"
    display_views = []
    if html:
        from prajna_core.data.etf_report_dashboard import project

        permitted = set(meta["dev_calendar"])

        def project_html(receipt):
            if set(receipt["dev_calendar"]) - permitted or set(receipt["symbols"]) - set(selection["symbols"]):
                raise TrialError("ETF report cannot verify the current scoring scope")
            return project(receipt)
    if args.action == "run":
        report = _run(roots, args, view, meta, selection, binding, plan, package)
    elif args.action == "compare":
        if not 2 <= len(args.run) <= 20:
            raise TrialError("Name 2–20 trials to compare")
        rows = (restore(run) for run in args.run)
        frozen_scoring = {
            "calendar": meta["warmup"] + meta["dev_calendar"], "warmup_sessions": len(meta["warmup"]),
            **{key: meta[key] for key in ("version_id", "data_kind", "frozen_id")},
        } if args.robustness else None
        if args.robustness and "dataset_id" in binding:
            from itertools import chain

            # restore() verifies the receipt's actual calendar against its parent;
            # the other receipts must then meet the same independently verified scope.
            first = next(rows)
            frozen_scoring.update(calendar=first["warmup"] + first["development"], warmup_sessions=len(first["warmup"]))
            rows = chain((first,), rows)
        if html:
            def with_views(receipts):
                for receipt in receipts:
                    yield receipt
                    display_views.append(project_html(receipt))

            rows = with_views(rows)
        try:
            report = reports.compare_trials(rows, robustness=args.robustness, frozen_scoring=frozen_scoring)
        except reports.IncompatibleTrials as error:
            if args.robustness:
                raise TrialError(str(error)) from None
            raise
    elif args.run:
        report = restore(args.run)
        if html:
            display_views.append(project_html(report))
    else:
        names = _trial_names(roots, cycle, binding)
        from prajna_core.data.etf_trial_identity import recorded_identity

        try:
            trials = [recorded_identity(restore(run)) for run in names]
        except (ValueError, OSError, KeyError, TypeError) as error:
            raise TrialError("Original ETF receipt incomplete, unreadable, or no longer authorized; "
                             "restore its original registration and permission.") from error
        report = {"status": "completed", "scope": "development", "data_kind": meta["data_kind"],
                  "name": name, "cycle_id": cycle, "runs": names, "trials": trials,
                  "history_status": "verified_receipts" if trials else "no_recorded_trials"}
    if html:
        from prajna_core.data.etf_research_html import render

        raw = render(report, comparison=args.action == "compare", display_views=display_views)
    else:
        raw = canonical_json(report)
    view.checkpoint()
    if args.action == "resume" and getattr(view, "prior_owner", False):
        import sys

        print("The dataset was registered under an earlier workspace installation. "
              "Showing the saved version without rerunning it.", file=sys.stderr)
    print(raw)
    return 0 if report["status"] == "completed" else 3


def _study_choice(roots, row, record):
    from prajna_core.data.etf_trial_identity import recorded_identity

    key, name, cycle, _, _ = row
    strategies = set()
    # Strategy labels are read only from grant-bound original receipts,
    # not guessed from a folder name, newest result, or local Python.
    try:
        with _portfolio_view(roots, name, cycle, key) as (view, _meta, _selection, binding):
            for trial in _trial_names(roots, cycle):
                try:
                    identity = recorded_identity(
                        reports.restore(reports.trial_path(roots, cycle, trial), binding, view.checkpoint)
                    )
                    if not isinstance(identity["strategy_id"], str) or not isinstance(identity["label"], str):
                        continue
                    strategies.add((identity["strategy_id"], identity["label"], *identity["scored"]))
                except (ValueError, OSError, KeyError, TypeError):
                    continue
            view.checkpoint()
    except (ValueError, OSError, KeyError, TypeError):
        return None
    days = record["development"]
    return {
        "study": record["name"],
        "symbols": record["authorization"]["selection"]["symbols"],
        "development": [days[0], days[-1]],
        "strategies": [{"strategy": strategy, "label": label, "scored": [start, end]}
                       for strategy, label, start, end in sorted(strategies)],
        "selection_argv": ["--cycle", cycle],
    }


def _recover(roots, args):
    """Resolve an existing study, never infer authority or create a new split."""
    from prajna_core.adapters import legacy_v1
    from prajna_core.data.etf_basket_windows import parent_candidates
    from prajna_core.data.etf_evidence_refs import FieldEvidencePermissionError
    from prajna_core.data.etf_handoff import ETFHandoffError
    from prajna_core.data.etf_research_builds import authorize_research_access
    from prajna_core.data.etf_research_grants import (
        PORTFOLIO_DISCOVERY_FIELDS,
        ResearchBuildError,
        discovery_grants,
        research_grant_lock,
        verify_prior_grant,
    )
    from prajna_core.data.market_versions import market_lake
    from prajna_core.data.native_cycle_guard import native_daily_records
    from prajna_core.data.standard_selection import selected_etf_symbols
    from prajna_core.workspace.setup import (
        owner_workspace_reference,
        portfolio_boundary_owner_candidates,
        previous_portfolio_owners,
    )

    restoring = args.action in ("resume", "compare")
    selected_basket = selected_etf_symbols(args.symbols) if args.symbols else None
    from_study = getattr(args, "from_study", None)
    if from_study and (not selected_basket or args.inherit_cycle or args.research_grant):
        raise TrialError("--from-study requires a basket and a human study name, not internal IDs.")
    explicit = (restoring and args.cycle is not None) or (not restoring and args.cycle is None)
    if args.research_grant is not None and args.name is not None and explicit:
        if args.symbols is not None:
            raise TrialError("Use --symbols for automatic recovery, not with explicit study identifiers.")
        return False
    inherited = getattr(args, "inherit_cycle", None)
    proposals = []
    candidates = {}
    cycles = {}
    failed_source = False
    checked_grant = False
    with legacy_v1.writer_lock(market_lake(roots.data)), research_grant_lock(roots):
        current_owner = owner_workspace_reference(roots)
        previous = frozenset(previous_portfolio_owners(roots))
        boundary_owners = portfolio_boundary_owner_candidates(roots) | {current_owner}
        for key in discovery_grants(roots, list(PORTFOLIO_DISCOVERY_FIELDS), key=args.research_grant):
            try:
                access = authorize_research_access(roots, key, portfolio=True)
            except (ResearchBuildError, ETFHandoffError, FieldEvidencePermissionError):
                failed_source = True
                continue
            granted = access.grant["selection"]["symbols"]
            if selected_basket is not None and not set(selected_basket) <= set(granted):
                continue
            target = access.selection(access.grant["selection"], symbols=selected_basket)
            checked_grant = True
            owner = access.grant["workspace_ref"]
            history = native_daily_records(market_lake(roots.data), before_read=access.checkpoint)
            if not restoring and selected_basket and owner == current_owner and not args.cycle:
                relevant = [r for r in history if r["data_kind"] == access.grant["data_kind"]]
                parents = ([r for r in relevant if r["cycle_id"] == inherited] if inherited
                           else parent_candidates(relevant, boundary_owners, from_study))
                for parent in parents:
                    a = parent["authorization"]
                    if a["workspace_ref"] not in boundary_owners:
                        continue
                    if a["selection"] == target and a["version_id"] == access.grant["version_id"]:
                        continue
                    rank = (a["grant_id"] != key if from_study else False, len(granted) - len(selected_basket))
                    proposals.append((rank, key, parent["name"], parent["cycle_id"]))
            chosen_parents = {r["cycle_id"] for r in history if r["name"] == from_study}
            for record in history:
                prior = record["authorization"]
                if ((args.name is not None and args.name != record["name"])
                        or (args.cycle is not None and args.cycle != record["cycle_id"])
                        or (inherited is not None and inherited != prior.get("inherit_cycle"))
                        or (from_study and prior.get("inherit_cycle") not in chosen_parents)
                        or prior["workspace_ref"] not in previous | {owner}
                        or record["data_kind"] != access.grant["data_kind"]
                        or any(prior[k] != access.grant[k] for k in ("version_id", "purpose", "allow_l3"))
                        or not set(prior["selection"]["symbols"]) <= set(granted)
                        or prior["selection"] != (target if selected_basket is not None else
                            {**target, "symbols": prior["selection"]["symbols"]})):
                    continue
                # Prefer an existing binding only within the same immutable
                # version and cut. Never hide ambiguity across versions.
                cycle = record["cycle_id"]
                cycles[cycle] = record
                bound, renewals = candidates.setdefault(record["frozen_id"], (set(), {}))
                if prior["grant_id"] == key:
                    bound.add((key, record["name"], cycle, prior.get("inherit_cycle"), True))
                elif not restoring and args.cycle is None and owner == current_owner and "inherit_cycle" not in prior:
                    try:
                        verify_prior_grant(roots, prior["grant_id"], prior["workspace_ref"], access.grant)
                    except (ValueError, OSError, KeyError, TypeError):
                        # A revoked or damaged historical grant is not a
                        # renewal candidate and cannot displace a live binding.
                        continue
                    proposed = (key, "portfolio_" + digest(key)[:16], cycle, None, False)
                    # Several independently valid grants with the same exact
                    # scope and prior cut are not separate studies.
                    renewals[cycle] = min(proposed, renewals.get(cycle, proposed))
    # Never substitute a different grant for restoring a saved result.
    matches = [row for bound, renewals in candidates.values() for row in bound or renewals.values()]
    if len(matches) > 1:
        if any(not row[4] for row in matches):
            raise TrialError("Multiple historical ETF cuts could match the current scope but are not bound "
                             "to its grant. Narrow by study name or basket; no cut was selected.")
        verified = [(row, _study_choice(roots, row, cycles[row[2]])) for row in sorted(matches, key=lambda r: (r[1], r[2]))]
        choices = [choice for _, choice in verified if choice is not None]
        if len(choices) > 1:
            raise StudyChoice(choices)
        matches = [row for row, choice in verified if choice is not None]
    if not matches and proposals:
        proposals = [p for p in proposals if p[0] == min(v[0] for v in proposals)]
        if len(proposals) != 1:
            names = ", ".join(sorted({p[2] for p in proposals}))
            raise TrialError("Several ETF permissions or frozen cuts match. Narrow the authority or choose "
                             f"--from-study by name: {names}. No new split was created.")
        _, key, _, source = proposals[0]
        args.research_grant = key
        args.name = args.name or "basket_" + digest([key, selected_basket, source])[:16]
        args.selected_basket, args.inherit_cycle = selected_basket, source
        return True
    if not matches:
        if failed_source:
            raise TrialError("No matching ETF study with current, verifiable source evidence.")
        if checked_grant:
            raise TrialError("No matching frozen ETF study in the existing authorized basket and version. "
                             "The original cut must be verified; no new split was created.")
        raise TrialError("No current matching local ETF permission. Verify the original owner's grant, "
                         "its expiry and revocation status.")
    args.research_grant, args.name, args.cycle, original, bound = matches[0]
    if selected_basket or not restoring:
        args.selected_basket = cycles[args.cycle]["authorization"]["selection"]["symbols"]
    if not bound:
        args.renew_from = args.cycle
    if not restoring:
        # Pass only an existing binding's proof through the ordinary
        # inheritance checks. Automatic recovery never creates the binding.
        args.inherit_cycle = original
    return True


def _cross_basket(roots, args):
    """Restore each named report through its original grant and ancestry; open no market payloads."""
    from copy import copy

    from prajna_core.data.etf_cross_basket import compare_baskets, render_cross_baskets
    from prajna_core.data.etf_research_reports import IncompatibleTrials

    if (args.run or args.robustness or args.cycle or args.symbols or args.name or args.research_grant
            or not 2 <= len(args.study_run) <= 20 or len(set(args.study_run)) != len(args.study_run)):
        raise TrialError("Compare 2–20 distinct STUDY/RUN pairs without other study selectors.")
    inputs, checkpoints, origins = [], [], set()
    for value in args.study_run:
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}/[a-z][a-z0-9_-]{0,63}", value):
            raise TrialError("Use a human-readable study/run pair.")
        query = copy(args)
        query.name, run = value.split("/")
        _recover(roots, query)
        with _portfolio_view(roots, query.name, query.cycle, query.research_grant) as (view, meta, _, binding):
            origins.add(meta["origin_cycle"])
            inputs.append(reports.restore(reports.trial_path(roots, query.cycle, run), binding, view.checkpoint))
            checkpoints.append(view.checkpoint)
    if len(origins) != 1:
        raise TrialError("The studies do not have the same verified original frozen cut.")
    try:
        result = compare_baskets(inputs)
    except IncompatibleTrials as exc:
        raise TrialError(str(exc)) from None
    raw = render_cross_baskets(result) if args.format == "html" else canonical_json(result)
    for check in checkpoints:
        check()
    print(raw)
    return 0



def named_price_request(args):
    """Only ordinary price Discovery on an explicit frozen dataset supports direct execution."""
    return (args.action in ("preview", "run") and bool(args.dataset)
            and not getattr(args, "validation_evidence", False)
            and getattr(args, "validation_original_run", None) is None
            and getattr(args, "dividends", None) is None and getattr(args, "income_version", None) is None)


def _dataset_discovery(roots, args):
    """Run, reopen, or compare an explicitly selected first-party dataset."""
    if (args.name or args.cycle or args.symbols or getattr(args, "from_study", None)
            or getattr(args, "inherit_cycle", None) or getattr(args, "study_run", None)
            or getattr(args, "warmup", None) is not None or (args.action == "preview" and _split_options(args))):
        raise TrialError("A personal dataset already fixes its basket, warmup and dates. Use only --dataset.")

    from prajna_core.data.etf_personal_comparison import (
        personal_view_inputs,
        restore_personal_trial,
    )
    from prajna_core.data.etf_personal_dataset import (
        open_personal_discovery,
        open_personal_report,
        open_price_portfolio,
    )

    price_only = named_price_request(args)
    whole_price = price_only and getattr(args, "score_start", None) is None
    report_only = args.action == "resume" and not getattr(args, "verify_inputs", False)
    if report_only:
        scope = open_personal_report(roots, args.dataset, version_id=args.dataset_version)
    elif price_only:
        scope = open_price_portfolio(roots, args.dataset, version_id=args.dataset_version,
                                     preview=whole_price and args.action == "preview")
    else:
        scope = open_personal_discovery(roots, args.dataset, version_id=args.dataset_version)
    with scope as view:
        meta, selection, binding = personal_view_inputs(view)
        name, cycle = meta["name"], meta["cycle_id"]
        if meta.get("in_sample") and getattr(args, "validation_evidence", False):
            raise TrialError("Cannot request Validation evidence for in-sample exploration")
        original_run = getattr(args, "validation_original_run", None)
        original = restore_personal_trial(roots, view, meta, selection, binding, original_run) if original_run else None
        if original is not None and (original["status"] != "completed"
                                     or original["execution_policy"]["return_basis"] != "unadjusted_price_only"):
            raise TrialError("Select a completed original price-only Discovery run")
        if args.action in ("resume", "compare"):
            return _consume_discovery(roots, args, name, cycle, view, meta, selection, binding)
        if not re.fullmatch("[a-z][a-z0-9_]*", args.strategy):
            raise TrialError("Use a lower-case strategy ID")
        explicit = getattr(args, "score_start", None) is not None
        if explicit:
            view = view.for_scoring(args.score_start, args.score_end)
            parent = meta
            meta = dict(view.metadata, parent_warmup=parent["warmup"], parent_development=parent["dev_calendar"])
            selection = meta["selection"]
        schedule = {
            "status": "planned", "name": name, "selection": meta["selection"],
            "coverage": meta["coverage"], "data_kind": meta["data_kind"], "version_id": meta["version_id"],
            "warmup": list(meta["warmup"]), "development": list(meta["dev_calendar"]),
            "score_start": meta["dev_calendar"][0], "reused_cycle": True,
            "boundary_source": "personal_dataset", "inherited_cycle_id": None,
            **({"in_sample": True} if meta.get("in_sample") else {}),
            **{key: meta[key] for key in _OVERLAP},
        }
        if explicit:
            schedule["scoring_window"] = window_spec(args.score_start, args.score_end)
        layout = view.portfolio_layout()
        pin = {"personal_dataset": binding, "data_layout": layout}
        if price_only:
            pin.update(view.layout_proof())
        if original is not None:
            pin["validation_original"] = {
                "run": original_run, "receipt": digest(original),
                "accounts": {key: digest(original[key]) for key in ("candidate", "benchmark", "buy_hold")},
                "rules": {key: digest(original[key]) for key in ("execution_policy", "execution_basis",
                                                                 "benchmark_members", "opening_evidence", "limits")},
            }
        plan, package = _plan_for_schedule(roots, args, schedule, {}, pin)
        plan.update(data_layout=layout, dataset=meta["dataset_name"], dataset_id=meta["dataset_id"], cycle_id=cycle)
        if original is not None:
            fields = ("strategy_id", "package", "parameters", "symbols", "warmup", "development", "options",
                      "share_events", "valuation_policy", "benchmark_name", "benchmark_includes_cash",
                      "decision", "execution", "dataset_id", "cycle_id", "version_id")
            if any(original[key] != plan[key] for key in fields):
                raise TrialError("New Discovery does not use the original frozen strategy, rules and dates")
        if args.action == "preview":
            view.checkpoint()
            print(canonical_json(plan))
            return 0
        if (args.preview_id is not None or not price_only) and args.preview_id != plan["preview_id"]:
            raise TrialError("Plan, package or assumptions changed. Preview the current request again.")
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", args.run):
            raise TrialError("Use a distinct lower-case trial name")
        return _consume_discovery(roots, args, name, cycle, view, meta, selection, binding,
                                  plan=plan, package=package)


def dispatch(args):
    try:
        if getattr(args, "verify_inputs", False) and not args.dataset:
            raise TrialError("--verify-inputs requires a named --dataset")
        if args.action == "resume" and getattr(args, "format", None) == "html" and not args.run:
            raise TrialError("Name one saved run to generate an HTML report")
        if getattr(args, "validation_original_run", None) and not getattr(args, "validation_evidence", False):
            raise TrialError("--validation-original-run requires --validation-evidence")
        if getattr(args, "validation_evidence", False) and (not args.dataset or args.dividends is not None):
            raise TrialError("New Validation evidence requires an explicit named price-only Discovery")
        bounds = (getattr(args, "score_start", None), getattr(args, "score_end", None))
        if any(value is not None for value in bounds) and (not all(bounds) or not args.dataset):
            raise TrialError("Explicit scoring dates require --dataset and both --score-start and --score-end.")
        if getattr(args, "income_version", None) is not None and args.dividends != "research":
            raise TrialError("--income-version is only valid with --dividends research")
        roots = resolve_workspace(args.workspace)
        backend = os.environ.get("PRAJNA_DATA_BACKEND")
        if backend not in (None, "ducklake"):
            raise TrialError("Unknown data backend")
        if (backend == "ducklake"
                or any((roots.state_path.parent / key).exists() for key in ("price-windows","price-reports"))
                or (roots.data / "catalog.sqlite").exists()):
            from importlib.util import find_spec

            from prajna_core.data.local_evidence import daily_database_error
            from prajna_core.market.price_discovery import dispatch as prices

            # Preserve the daily installation requirement without initializing DuckDB for reports.
            report_only = args.action == "resume" and not args.verify_inputs
            DatabaseError = () if report_only and find_spec("duckdb") else daily_database_error(TrialError)
            try:
                return prices(roots, args, plan_for_schedule=_plan_for_schedule, attempt=_attempt,
                              split_options=_split_options, error=TrialError)
            except DatabaseError:
                raise TrialError("Check the private catalog, price files and offline database extensions.") from None
        from prajna_core.data.etf_prepare import prepare_etf_cut, prepare_etf_discovery

        if args.action == "freeze-cut":
            report = prepare_etf_cut(roots, name=args.name, research_grant=args.research_grant,
                                     warmup=120 if args.warmup is None else args.warmup, split=_split_options(args), preview_id=args.preview_id)
            print(canonical_json(report))
            return 3 if report["status"] == "partial" else 0
        if args.action == "compare" and getattr(args, "dataset_run", None):
            from prajna_core.data.etf_personal_comparison import print_personal_comparison

            try:
                return print_personal_comparison(roots, args)
            except reports.IncompatibleTrials as exc:
                raise TrialError(str(exc)) from None
        if getattr(args, "dataset", None) is not None:
            return _dataset_discovery(roots, args)
        if getattr(args, "dataset_version", None) is not None:
            raise TrialError("--dataset-version requires --dataset.")
        if args.action == "compare" and getattr(args, "study_run", None):
            return _cross_basket(roots, args)
        continuing = _recover(roots, args)
        if args.action in ("resume", "compare"):
            return _deliver(roots, args, args.name, args.cycle)
        if args.warmup is None:
            args.warmup = 120
        plan, package = _plan(roots, args)
        if continuing and plan.get("boundary_source") == "new":
            raise TrialError("Unable to verify the original ETF split. Restore the original study.")
        if plan["status"] == "partial" or args.action == "preview":
            print(canonical_json(plan))
            return 0 if plan["status"] == "planned" else 3
        if args.preview_id != plan["preview_id"]:
            raise TrialError("Plan, package or assumptions changed. Preview the current request again.")
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", args.run):
            raise TrialError("Use a distinct lower-case trial name")
        prepared = prepare_etf_discovery(roots, name=args.name, research_grant=args.research_grant,
                                         warmup=args.warmup, inherit_cycle=args.inherit_cycle,
                                         renew_from=getattr(args, "renew_from", None),
                                     **({"symbols": args.selected_basket} if getattr(args, "selected_basket", None) else {}))
        if prepared["status"] == "partial":
            print(canonical_json(prepared))
            return 3
        if prepared["status"] != "recorded" or any(
            prepared[k] != plan[k] for k in (
                "name", "version_id", "score_start", "development", "warmup",
                "boundary_source", "inherited_cycle_id", "coverage", "window", *_OVERLAP,
            )
        ):
            raise TrialError("The cycle changed during preparation; preview again")
        return _deliver(roots, args, prepared["name"], prepared["cycle_id"], plan, package)
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, ArithmeticError) as error:
        from prajna_core.data.daily_cycles import CycleProtectionError
        from prajna_core.data.etf_evidence_refs import FieldEvidencePermissionError
        from prajna_core.data.etf_income_intake import IncomeScopeError
        from prajna_core.data.etf_research_grants import IncompleteGrantRecord

        if isinstance(error, (TrialError, IncompleteGrantRecord, IncomeScopeError, ScoringWindowError)):
            message = str(error)
        elif isinstance(error, CycleProtectionError):
            message = "The original ETF split or protected boundary could not be verified. No new split was created."
        elif isinstance(error, FieldEvidencePermissionError):
            message = "The original ETF source permission expired or is no longer current."
        else:
            message = "Check the portfolio parameters, private workspace, frozen ETF permissions and integrity."
        response = {"status": "blocked", "stage": args.action, "error": message}
        if isinstance(error, StudyChoice):
            response["choices"] = error.choices
        print(canonical_json(response))
        return 2
