"""Restore named ETF datasets' saved Development trials under their joint, current read scope."""

import re

from prajna_core.contracts.schema import canonical_json
from prajna_core.data import etf_research_reports as reports
from prajna_core.data.etf_cross_basket import compare_baskets, render_cross_baskets
from prajna_core.data.etf_research_grants import PORTFOLIO_DISCOVERY_FIELDS
from prajna_core.data.etf_scoring_window import receipt_sessions


def personal_view_inputs(view):
    """Use the same immutable evidence binding for executing, resuming and comparing a trial."""
    view.checkpoint()
    meta = dict(view.metadata)
    meta["warmup"], meta["dev_calendar"] = list(meta["warmup"]), list(meta["dev_calendar"])
    days = meta["warmup"] + meta["dev_calendar"]
    selection = dict(symbols=sorted(meta["selection"]["symbols"]), fields=list(PORTFOLIO_DISCOVERY_FIELDS),
                     start=days[0], end=days[-1])
    evidence = view.evidence(**selection)
    binding = {"dataset_id": meta["dataset_id"], "cycle_id": meta["cycle_id"], "frozen_id": meta["frozen_id"],
               "evidence_id": evidence["evidence_id"], "version_id": meta["version_id"],
               "snapshot": meta["dev_snapshot_id"]}
    return meta, selection, binding


def _dataset_pairs(args):
    from prajna_core.data.etf_personal_dataset import normalize_personal_dataset_name

    pairs = []
    if (not 2 <= len(args.dataset_run) <= 20 or args.robustness or args.name or args.cycle or args.symbols
            or args.research_grant or args.dataset or args.dataset_version):
        raise reports.IncompatibleTrials("Use 2–20 distinct DATASET/RUN pairs without other study or dataset selectors.")
    for value in args.dataset_run:
        name, _, run = value.partition("/")
        if not name or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", run):
            raise reports.IncompatibleTrials("Use a named DATASET/RUN pair for each saved trial.")
        pairs.append((normalize_personal_dataset_name(name), run))
    if len(set(pairs)) != len(pairs) or len({name for name, _ in pairs}) < 2:
        raise reports.IncompatibleTrials("Name distinct trials from at least two different frozen datasets.")
    return pairs


def restore_personal_trial(roots, view, meta, selection, binding, run):
    """Reopen a sealed run under its own live dataset and verify its actual scoring window."""
    path = reports.personal_trial_path(roots, meta["cycle_id"], run, **{
        key: binding[key] for key in ("dataset_id", "frozen_id", "snapshot")
    })
    row = reports.restore(path, binding, view.checkpoint)
    expected = {k: meta[k] for k in ("dataset_id", "cycle_id", "frozen_id", "build_id", "version_id",
                                       "dev_snapshot_id", "data_kind")}
    warm, dev = receipt_sessions(meta["warmup"], meta["dev_calendar"], row)
    expected.update(warmup=warm, dev_calendar=dev, dataset=meta["dataset_name"], symbols=selection["symbols"], run_name=run,
                    frozen_warmup=meta["warmup"], frozen_development=meta["dev_calendar"],
                    development=dev, score_start=dev[0])
    if (row.get("in_sample") is not meta.get("in_sample")
            or any(row.get(k) != v for k, v in expected.items())):
        raise reports.IncompatibleTrials("ETF trial no longer matches its verified named dataset or scoring dates.")
    return row


def _shared_frequency(rows):
    # The sealed plan records the normalized arguments passed to run_portfolio;
    # trial names, bar frequency and benchmark cadence do not establish this.
    frequencies = []
    for row in rows:
        parameters = row.get("parameters")
        frequency = parameters.get("frequency") if isinstance(parameters, dict) else None
        if not isinstance(frequency, str) or not frequency.strip():
            raise reports.IncompatibleTrials("Missing recorded candidate rebalance frequency.")
        frequencies.append(frequency)
    if len(set(frequencies)) != 1:
        raise reports.IncompatibleTrials("Different candidate rebalance frequencies; compare like schedules.")
    return frequencies[0]


def print_personal_comparison(roots, args):
    """Keep every permission alive until output, reading saved NAV, not running strategies."""
    from prajna_core.data.etf_personal_dataset import open_personal_discoveries

    pairs = _dataset_pairs(args)
    names = list(dict.fromkeys(name for name, _ in pairs))
    with open_personal_discoveries(roots, names) as views:
        inputs = {name: personal_view_inputs(views[name]) for name in names}
        origins = {meta["origin_cycle"] for meta, _, _ in inputs.values()}
        if len(origins) != 1 or not all(origins):
            raise reports.IncompatibleTrials("The named datasets do not share one verified frozen boundary.")
        rows = [restore_personal_trial(roots, views[name], *inputs[name], run) for name, run in pairs]
        frequency = _shared_frequency(rows)
        result = compare_baskets(rows)
        result.update(rebalance_frequency=frequency, window_accounting="carry_forward_saved_nav_no_reset")
        for trial, (name, _) in zip(result["trials"], pairs, strict=True):
            trial["dataset_name"] = name
        raw = render_cross_baskets(result) if args.format == "html" else canonical_json(result)
        for view in views.values():
            view.checkpoint()
        print(raw)
    return 0
