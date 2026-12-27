"""Researcher-facing selection over existing current frozen Development grants."""

import json
from argparse import Namespace
from datetime import UTC, datetime, timedelta

from prajna_core.adapters import legacy_v1
from prajna_core.data.etf_research_cycles import NATIVE_CYCLE
from prajna_core.data.etf_research_grants import discovery_grants, grant_expiry, permitted
from prajna_core.data.market_versions import market_lake
from prajna_core.data.native_cycle_guard import shared_native_cycle_records
from prajna_core.factor import etf_multi_study, fixed
from prajna_core.factor.registry import resolve_factor, resolve_upstream, start_study


def choose_existing_scope(roots, args, needs_volume):
    """Discover only live owner scopes, then the existing narrow reader rechecks them."""
    candidates = []
    for key in discovery_grants(roots, ["etf_close", "suspended"]):
        try:
            grant = permitted(roots, key)
        except (OSError, ValueError):
            continue
        if grant["data_kind"] != ("real" if args.personal_research else "synthetic"):
            continue
        if args.symbols is not None and not set(args.symbols) <= set(grant["selection"]["symbols"]):
            continue
        candidates.append((key, grant))
    if not candidates:
        raise ValueError("No live authorized ETF Development price scope for the requested members")
    lake = market_lake(roots.data)
    with legacy_v1.writer_lock(lake):
        cycles = shared_native_cycle_records(lake)
    matches = []
    for key, grant in candidates:
        sel = grant["selection"]
        for cycle in reversed(cycles):
            if cycle.get("scope") != NATIVE_CYCLE:
                continue
            auth = cycle["authorization"]
            days = cycle["warmup"] + cycle["development"]
            if (not days or auth["workspace_ref"] != grant["workspace_ref"] or auth["grant_id"] == key
                    or auth["version_id"] != grant["version_id"] or "inherit_cycle" in auth
                    or grant["data_kind"] != cycle["data_kind"]
                    or sel != {**auth["selection"], "start": days[0], "end": days[-1], "fields": ["etf_close", "suspended"]}):
                continue
            if any(day is not None and day not in cycle["development"] for day in (args.score_start,args.score_end)):
                continue
            matches.append((key, grant, cycle))
    if not matches:
        raise ValueError("No existing narrow scope matches the requested frozen Development score interval")
    kinds = {(g["version_id"], c["frozen_id"], c["authorization"]["build_id"],
              c["dev_snapshot_id"], tuple(g["selection"]["symbols"])) for _,g,c in matches}
    if len(kinds)!=1:
        raise ValueError("Multiple authorized frozen datasets fit; choose a unique existing basket or interval")
    # Same frozen identity and scope only. A fresh equivalent current owner grant is permitted;
    # the narrow reader independently verifies its historical provenance.
    key, price, cycle = max(matches, key=lambda item: (item[1]["issued_at"], cycles.index(item[2])))
    volume_key = None
    expiries = [grant_expiry(price)]
    if needs_volume:
        volume = []
        for vkey in discovery_grants(roots, ["etf_close", "etf_volume", "suspended"]):
            try:
                v=permitted(roots,vkey)
            except (OSError, ValueError):
                continue
            if (v["selection"] == {**price["selection"], "fields":["etf_close","etf_volume","suspended"]}
                and all(v[k]==price[k] for k in ("version_id","workspace_ref","data_kind","archive_reference","allow_l3"))):
                volume.append((vkey,v))
        if not volume:
            raise ValueError("Independent current stored-volume scope is unavailable")
        volume_key, vg = max(volume,key=lambda item:item[1]["issued_at"])
        expiries.append(grant_expiry(vg))
    deadline=min([datetime.now(UTC)+timedelta(hours=1),*(v for v in expiries if v is not None)])
    return key, volume_key, cycle, deadline.isoformat()


def operate(roots,args):
    parameters=json.loads(args.parameters_list) if args.parameters_list else [{}]
    if not isinstance(parameters,list) or not 1<=len(parameters)<=16 or any(not isinstance(x,dict) for x in parameters):
        raise ValueError("Expected one to sixteen parameter objects")
    if args.compare and len(parameters)<2:
        raise ValueError("Explicit comparison requires two or more parameter configurations")
    plans=[]
    for params in parameters:
        resolution=resolve_factor(roots,args.factor,namespace=args.scope,version=args.version,parameters=params)
        if resolution["definition"]["kind"]!="expression":
            raise ValueError("This research entry accepts causal expressions only")
        upstream=resolve_upstream(roots,resolution)
        study={"resolution":resolution,"upstream":upstream} if upstream else {"resolution":resolution}
        inputs,history,execution=fixed.calculation_plan(roots,study,None)
        _,rule,evaluation=etf_multi_study.evaluation_policy(study,inputs,args)
        plans.append((resolution,inputs,history,execution,rule,evaluation))
    if len({p[3] for p in plans}) != len(plans):
        raise ValueError("Choose distinct parameter calculations")
    if any(set(p[1])!=set(plans[0][1]) for p in plans):
        raise ValueError("Parameter configurations require different data fields")
    fields=set(plans[0][1])|{"etf_close","suspended"}
    if not fields<={"etf_close","etf_volume","suspended"}:
        raise ValueError("Unsupported ETF expression fields in current narrow research")
    price,volume,cycle,expiry=choose_existing_scope(roots,args,"etf_volume" in fields)
    scope=Namespace(name=cycle["name"],cycle=cycle["cycle_id"],symbols=args.symbols,
                    score_start=args.score_start,score_end=args.score_end)
    # Read-only preview is from an actual current authenticated narrow view, including evidence.
    with etf_multi_study.study_access(roots,scope,price,expiry,args.personal_research,volume) as view:
        previews=[]
        for resolution,_inputs,history,execution,rule,evaluation in plans:
            selection,window=etf_multi_study.study_selection(view.metadata,scope,history,fields)
            previews.append({"factor":resolution["factor"],"namespace":resolution["namespace"],"version":resolution["version"],
                             "parameters":resolution["parameters"],"history":history,"selection":selection,"score_window":window,
                             "execution_id":execution,**rule,**evaluation,**view.evidence(**selection)})
        if not args.execute:
            return {"status":"preview","frozen_id":view.metadata["frozen_id"],"data_kind":view.metadata["data_kind"],
                    "plans":previews,"market_body_read":False,"new_download":False}
    grants=[]
    for resolution,*_ in plans:
        pin=start_study(roots,resolution["factor"],namespace=resolution["namespace"],
                        version=resolution["version"],parameters=resolution["parameters"])
        request=Namespace(**vars(scope),study=pin["study_id"],research_grant=price,volume_grant=volume,
                          expires_at=expiry,personal_research=args.personal_research,split_threshold=args.split_threshold,
                          event_spacing=args.event_spacing)
        grants.append(etf_multi_study.authorize(roots,request)["grant_id"])
    return etf_multi_study.evaluate_batch(roots,Namespace(**vars(scope),grants=grants,compare=args.compare))
