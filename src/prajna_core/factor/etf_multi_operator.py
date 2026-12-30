"""Researcher-facing selection over existing current frozen Development grants."""

import json
from argparse import Namespace

from prajna_core.data.etf_development import open_etf_development
from prajna_core.factor import etf_multi_study, fixed
from prajna_core.factor.registry import resolve_factor, resolve_upstream, start_study


def operate(roots, args):
    parameters = json.loads(args.parameters_list) if args.parameters_list else [{}]
    if (
        not isinstance(parameters, list)
        or not 1 <= len(parameters) <= 16
        or any(not isinstance(x, dict) for x in parameters)
    ):
        raise ValueError("Expected one to sixteen parameter objects")
    if args.compare and len(parameters) < 2:
        raise ValueError("Explicit comparison requires two or more parameter configurations")
    plans = []
    for params in parameters:
        resolution = resolve_factor(
            roots, args.factor, namespace=args.scope, version=args.version, parameters=params
        )
        if resolution["definition"]["kind"] != "expression":
            raise ValueError("This research entry accepts causal expressions only")
        upstream = resolve_upstream(roots, resolution)
        study = (
            {"resolution": resolution, "upstream": upstream}
            if upstream
            else {"resolution": resolution}
        )
        inputs, history, execution = fixed.calculation_plan(roots, study, None)
        _, rule, evaluation = etf_multi_study.evaluation_policy(study, inputs, args)
        plans.append((resolution, inputs, history, execution, rule, evaluation))
    if len({p[3] for p in plans}) != len(plans):
        raise ValueError("Choose distinct parameter calculations")
    if any(set(p[1]) != set(plans[0][1]) for p in plans):
        raise ValueError("Parameter configurations require different data fields")
    fields = set(plans[0][1]) | {"etf_close", "suspended"}
    if not fields <= {"etf_close", "etf_volume", "suspended"}:
        raise ValueError("Unsupported ETF expression fields in current narrow research")
    with open_etf_development(
        roots,
        name=args.dataset,
        symbols=args.symbols,
        start=args.score_start,
        end=args.score_end,
        fields=fields,
        data_kind="real" if args.personal_research else "synthetic",
    ) as (name, research, view):
        meta = view.metadata
        requests, previews = [], []
        for resolution, _inputs, history, execution, rule, evaluation in plans:
            if not args.execute:
                selection, window = etf_multi_study.study_selection(meta, args, history, fields)
                previews.append(
                    {
                        "factor": resolution["factor"],
                        "namespace": resolution["namespace"],
                        "version": resolution["version"],
                        "parameters": resolution["parameters"],
                        "history": history,
                        "selection": selection,
                        "score_window": window,
                        "execution_id": execution,
                        **rule,
                        **evaluation,
                        **view.evidence(**selection),
                    }
                )
                continue
            pin = start_study(
                roots,
                resolution["factor"],
                namespace=resolution["namespace"],
                version=resolution["version"],
                parameters=resolution["parameters"],
            )
            requests.append(
                Namespace(
                    name=name,
                    cycle=meta["cycle_id"],
                    study=pin["study_id"],
                    execution_id=execution,
                    symbols=args.symbols,
                    score_start=args.score_start,
                    score_end=args.score_end,
                    split_threshold=args.split_threshold,
                    event_spacing=args.event_spacing,
                )
            )
        if not args.execute:
            view.checkpoint()
            return {
                "status": "preview",
                **({"in_sample": True} if meta.get("in_sample") else {}),
                "frozen_id": meta["frozen_id"],
                "data_kind": meta["data_kind"],
                "plans": previews,
                "market_body_read": False,
                "new_download": False,
            }
        return etf_multi_study.compute_expressions(
            roots, view, requests, research, personal=args.personal_research, compare=args.compare
        )
