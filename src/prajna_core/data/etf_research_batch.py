"""Synthetic serial pilot: exact native ETF plans and original operator receipts."""

import json
import re
from contextlib import ExitStack
from importlib.metadata import distributions
from pathlib import Path
from sysconfig import get_path

from prajna_core.contracts.schema import canonical_json, digest, number
from prajna_core.data import etf_research_reports as reports
from prajna_core.data.etf_events import share_events
from prajna_core.data.etf_income import PRICE_RETURN_BASIS, income_return_basis, reviewed_income
from prajna_core.data.etf_portfolio import portfolio_batch
from prajna_core.data.etf_research_cycles import native_etf_discovery
from prajna_core.data.etf_research_grants import PORTFOLIO_DISCOVERY_FIELDS
from prajna_core.data.etf_threshold_reports import require_fresh
from prajna_core.registry.compute import (
    _contents,
    _runtime,
    _workspace_stack,
    prepare_environment,
)
from prajna_core.registry.packages import load_package, strategies_root
from prajna_core.registry.portfolio import portfolio_options, validate_allocation
from prajna_core.registry.runner import IsolationUnavailable

_CONTRACT = "native_etf_batch_synthetic_v2"
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,46}")
_STRATEGY = re.compile(r"[a-z][a-z0-9_]{0,46}")
_RETRY = re.compile(r"-retry-\d+$")
_MAX_NEW = 100
_ATTEMPTS = 4


class BatchError(ValueError):
    """Sanitized guidance for an invalid or unresumable batch."""


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise BatchError("Supply each ETF batch field only once.")
    return fields


def _matrix(args):
    if not _NAME.fullmatch(args.batch) or len(args.matrix) > 128 * 1024:
        raise BatchError("Use a short batch name and a bounded ETF matrix.")
    if (args.resume and args.preview_id is None
            or args.max_new is not None and (args.preview_id is None or not 1 <= args.max_new <= _MAX_NEW)):
        raise BatchError("Use --preview-id before --resume or --max-new (1–100).")
    rows = json.loads(args.matrix, object_pairs_hook=_unique)
    if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_NEW:
        raise BatchError("Supply 1–100 ETF batch variants.")
    used = set()
    for row in rows:
        if (not isinstance(row, dict) or row.keys() - {"run", "strategy", "parameters", "environment_lock"}
                or not {"run", "strategy", "parameters"} <= row.keys()
                or not isinstance(row["run"], str) or not _NAME.fullmatch(row["run"])
                or _RETRY.search(row["run"]) or row["run"] in used
                or not isinstance(row["strategy"], str) or not _STRATEGY.fullmatch(row["strategy"])
                or not isinstance(row["parameters"], dict)):
            raise BatchError("Each ETF variant needs a unique run, existing strategy and parameter object.")
        used.add(row["run"])
    return rows


def _runtime_pin():
    # Hash recorded installed files, not the working tree or a possibly stale wheel-name.
    root = {str(Path(get_path(key)).resolve()) for key in ("platlib", "purelib")}
    candidates = [d for d in distributions(path=sorted(root)) if d.name == "prajnatrade"]
    if len(candidates) != 1:
        raise BatchError("Use the noneditable installed PrajnaTrade runtime.")
    stack = {**_workspace_stack(), "prajnatrade": candidates[0]}
    files = {}
    for name, installed in stack.items():
        if not installed.files or not installed.read_text("RECORD"):
            raise BatchError("Use the noneditable installed PrajnaTrade runtime.")
        for file in installed.files:
            if (file.is_absolute() or ".." in file.parts or "__pycache__" in file.parts
                    or file.suffix in (".pyc", ".pth")
                    or file.name in {"RECORD", "INSTALLER", "REQUESTED", "direct_url.json", "uv_cache.json"}):
                continue
            path = Path(installed.locate_file(file))
            if path.resolve() != path or not path.is_file():
                raise BatchError("The installed ETF runtime could not be verified.")
            files[f"{name}/{file.as_posix()}"] = path
    if (files.get("prajnatrade/prajna_core/data/etf_research_batch.py") != Path(__file__).resolve()
            or "prajnatrade/prajna_core/data/etf_portfolio.py" not in files):
        raise BatchError("Use the noneditable installed PrajnaTrade runtime.")
    return digest({"interpreter": _runtime(), "engine": _contents(files),
                   "versions": {name: item.version for name, item in stack.items()}})


def _variants(roots, rows, symbols, warmup):
    base = strategies_root(roots.strategies)
    packages, verified_locks, requests = {}, {}, []
    for row in rows:
        strategy = row["strategy"]
        if strategy not in packages:
            directory = base / strategy
            if directory.is_symlink():
                raise BatchError("Use a direct external Strategy Package.")
            package = load_package(directory)
            manifest = package.manifest
            if (manifest.strategy_id != strategy or len(manifest.data_requirements) != 1
                    or sorted(manifest.data_requirements[0].universe) != symbols):
                raise BatchError("Every ETF batch strategy must match the frozen basket.")
            packages[strategy] = package, portfolio_options(roots.root, package)
        package, options = packages[strategy]
        lock = row.get("environment_lock")
        if ("requirements.txt" in package.sources) != (lock is not None):
            raise BatchError("Bind an existing compute lock for each dependency-based strategy only.")
        if lock is not None:
            if not isinstance(lock, str) or not re.fullmatch("[a-f0-9]{64}", lock):
                raise BatchError("Use a valid original strategy compute lock.")
            if (strategy, lock) not in verified_locks:
                verified_locks[strategy, lock], _ = prepare_environment(roots.root, package, environment_lock=lock)
            package = verified_locks[strategy, lock]
        parameters = package.normalized_parameters(row["parameters"])
        validate_allocation(symbols, parameters)
        need = (parameters["window"] if parameters.get("template") in ("erc", "inverse_volatility")
                else max(package.manifest.warmup_sessions, package.manifest.history_requirements.get("bars", 0)))
        if need > len(warmup):
            raise BatchError("A strategy exceeds the already frozen warmup. The cut was not changed.")
        if number(options["initial_cash"], "initial_cash") <= 0 or any(
            not 0 <= number(options[k], k) < 10_000 for k in ("transaction_cost_bps", "slippage_bps")
        ):
            raise BatchError("Invalid ETF batch account options.")
        if requests and options != requests[0][0]["options"]:
            raise BatchError("Use matching initial cash, fees and slippage across a batch.")
        item = {"run": row["run"], "strategy_id": strategy, "package": package.identity(parameters).to_json(),
                "environment_lock": lock, "options": options, "parameters": parameters}
        requests.append((item, package))
    return requests


def _verified_return_basis(report, wanted):
    if report["status"] == "failed":
        return
    policy = report["execution_policy"]
    evidence = wanted.get("dividend_evidence")
    evidence_id = evidence["evidence_id"] if evidence is not None else None
    if (policy.get("return_basis") != wanted["return_basis"]
            or policy.get("dividend_evidence_id") != evidence_id
            or (evidence_id is None and "dividend_evidence_id" in policy)):
        raise BatchError("ETF receipt does not prove the exact planned return basis.")


def _prior(roots, binding, common, item, batch_id, checkpoint):
    original = reports.trial_path(roots, binding["cycle_id"], item["run"])
    wanted = {**common, **{k: v for k, v in item.items() if k != "run"}, "label": item["strategy_id"],
              "batch_id": batch_id, "batch_item_id": digest(item)}
    names = [original, *(original.with_name(f"{original.name}-retry-{i}") for i in range(1, _ATTEMPTS))]
    missing = complete = last = None
    for path in names:
        if not path.exists() and not path.is_symlink():
            missing = missing or path
            continue
        if missing is not None or complete is not None:
            raise BatchError("ETF batch receipt history is not a single intact sequence.")
        saved = reports.restore(path, binding, checkpoint)
        if any(saved.get(k) != v for k, v in wanted.items()):
            raise BatchError("Existing trial differs from this exact ETF batch preview.")
        _verified_return_basis(saved, wanted)
        last = _outcome(item, path.name, saved, "prior_failure")
        if saved["status"] == "completed":
            complete = {**last, "state": "reused"}
    return wanted, missing, last, complete


def _outcome(item, run, report, state):
    return {"run": item["run"], "trial": run, "state": state,
            "status": report["status"], "research_identity": report["research_identity"],
            **({"reason": report["reason"]} if report["status"] == "failed" else {})}


def _execute(roots, args, view, selection, binding, common, requests, batch_id):
    states = []
    for item, _ in requests:
        states.append(_prior(roots, binding, common, item, batch_id, view.checkpoint))
    if not args.resume and any(last is not None for _, _, last, _ in states):
        raise BatchError("Batch already has evidence; use --resume with the same exact preview.")
    results, run, launches = [], None, 0
    with ExitStack() as stack:
        for (item, package), (wanted, path, last, completed) in zip(requests, states, strict=True):
            view.checkpoint()
            if completed is not None:
                results.append(completed)
                continue
            if path is None:
                results.append({**last, "state": "retry_exhausted"})
                continue
            if args.max_new is not None and launches >= args.max_new:
                results.append({"run": item["run"], "state": "queued", "status": "queued"})
                continue
            require_fresh(path)
            if run is None:
                evidence = common.get("dividend_evidence")
                if evidence is not None and evidence != reviewed_income(common["symbols"], common["warmup"] + common["development"]):
                    raise BatchError("ETF dividend evidence changed. Preview again; no trials were written.")
                projection = view.observations(**selection)
                projection["share_events"] = common["share_events"]
                if evidence is not None:
                    projection["dividend_evidence"] = evidence
                run = stack.enter_context(portfolio_batch(projection, checkpoint=view.checkpoint))
            launches += 1
            try:
                report = run(package, item["parameters"], options=item["options"], score_start=common["score_start"],
                             include_cash=common["benchmark_includes_cash"])
            except (ValueError, ArithmeticError) as error:
                # A genuine source/authority denial must still abort the batch.
                view.checkpoint()
                reason = "isolation_unavailable" if isinstance(error, IsolationUnavailable) else "decision_failed"
                report = {"status": "failed", "reason": reason,
                          "research_identity": digest({"batch": batch_id, "item": item})}
            if any(report[k] != wanted[k] for k in report.keys() & wanted):
                raise BatchError("ETF execution differed from the confirmed batch plan.")
            report = {**wanted, **report, "run_name": path.name, "gaps": projection["gaps"]}
            _verified_return_basis(report, wanted)
            reports.save(path, report, binding, view.checkpoint)
            results.append(_outcome(item, path.name, report, "new"))
    return results


def dispatch(roots, args):
    rows = _matrix(args)
    with native_etf_discovery(roots, args.name, args.cycle, args.research_grant, portfolio=True) as view:
        meta = view.metadata
        days = meta["warmup"] + meta["dev_calendar"]
        symbols = sorted(meta["selection"]["symbols"])
        selection = {"symbols": symbols, "fields": list(PORTFOLIO_DISCOVERY_FIELDS), "start": days[0], "end": days[-1]}
        evidence = reviewed_income(symbols, days) if args.dividends == "reviewed" else None
        return_basis = income_return_basis(evidence)
        limitations = ["not_confirmed_fills", "no_open_status_proof"]
        if return_basis == PRICE_RETURN_BASIS:
            limitations = ["price_return_only", "no_dividends" if evidence is None else "dividend_coverage_incomplete", *limitations]
        binding = {"cycle_id": meta["cycle_id"], "grant_id": args.research_grant,
                   "evidence_id": view.evidence(**selection)["evidence_id"],
                   "version_id": meta["version_id"], "snapshot": meta["dev_snapshot_id"]}
        common = {
            "scope": "development", "name": args.name, "symbols": symbols,
            **{k: meta[k] for k in ("cycle_id", "frozen_id", "build_id", "dev_snapshot_id", "version_id",
                                    "data_kind", "clock", "warmup", "dev_calendar")},
            "score_start": meta["dev_calendar"][0], "development": meta["dev_calendar"],
            "share_events": share_events(symbols, days, data_kind=meta["data_kind"]),
            "decision": "Asia/Shanghai 15:31", "execution": "next_unadjusted_open_proxy",
            "benchmark_name": "monthly_equal_weight" if len(symbols) > 1 else "buy_and_hold",
            "benchmark_includes_cash": args.include_cash, "cash_interest": 0,
            "minimum_commission": 0, "stamp_duty": 0, "lot_size": 100,
            "valuation_policy": {
                "confirmed_halt": "reference_only_no_fill", "missing_open": "no_fill",
                "missing_quote": "no_mark", "missing_previous_close": "no_mark",
                "missing_event_evidence": "unresolved_conversion", "anomalous_price_jump": "checked_at_run",
            },
            "limitations": limitations, "return_basis": return_basis,
            **({"dividend_evidence": evidence} if evidence is not None else {}),
            "formal_validation_eligible": False, "shadow_eligible": False, "exploration_only": True,
        }
        requests = _variants(roots, rows, symbols, meta["warmup"])
        summary = {"scope": "development", "data_kind": "synthetic", "batch": args.batch, "contract": _CONTRACT,
                   "variants": [item for item, _ in requests], "symbols": symbols, "score_start": common["score_start"]}
        summary["return_basis"] = return_basis
        if evidence is not None:
            summary["dividend_evidence_id"] = evidence["evidence_id"]
        batch_id = digest({"request": summary, "basis": common, "authority": binding, "runtime": _runtime_pin()})
        summary["batch_id"] = batch_id
        if args.preview_id is None:
            summary["status"] = "planned"
        else:
            if args.preview_id != batch_id:
                raise BatchError("ETF batch inputs or authority changed. Preview again; no trials were written.")
            summary["results"] = _execute(roots, args, view, selection, binding, common, requests, batch_id)
            summary["status"] = ("completed" if all(r["status"] == "completed" for r in summary["results"])
                                 else "partial")
        payload = canonical_json(summary)
        view.checkpoint()
        print(payload)
        return 3 if summary["status"] == "partial" else 0
