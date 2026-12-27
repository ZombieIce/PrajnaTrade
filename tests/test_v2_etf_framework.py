"""Generic workspace definitions; genuine synthetic product entry, no real data."""

import json
from datetime import date, timedelta

import pytest

from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_v2_etf_field_evidence import FUNDS
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import synthetic_release
from test_v2_native_etf_cycles import cycle_args

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_sixth_definition_two_parameters_no_default_timing(tmp_path, capsys, monkeypatch, factor):
    from test_v2_native_etf_factor import strategy
    strategy(tmp_path)
    dates = [date(2024, 4, 1) + timedelta(days=i) for i in range(65)]
    sessions = [d.isoformat() for d in dates if d.weekday() < 5]
    start, end = dates[0].isoformat(), dates[-1].isoformat()
    closes={(symbol, day): f"{base + step*(i % 17):.2f}"
            for symbol, base, step in (("513300",8.5,.05),("518880",9.1,.04))
            for i,day in enumerate(sessions)}
    release, _ = synthetic_release(tmp_path, capsys, fields=("etf_close", "suspended"), closes=closes,
                                    dates=dates, evidence_sessions=len(sessions), anchor_delay=0)
    def data(*cmd):
        return data_report(tmp_path, capsys, *cmd)
    def selection(first, last):
        return ("--symbols", *FUNDS, "--fields", "etf_close", "suspended", "--start", first,
                "--end", last, "--as-of", end+"T15:31:00+08:00")
    def grant(first,last):
        return data("authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
                    "--research-purpose", "historical_discovery", "--allow-l3",
                    *selection(first,last), "--expires-at", "2099-12-31T00:00:00+08:00")["grant_id"]
    prior=grant(start,end)
    build=data("build-daily","--research-grant",prior,"--cycle-reference",*selection(start,end))
    cycle=data(*cycle_args(build["build_id"],prior,warmup=0))
    dev_days=cycle["development"]
    current=grant(dev_days[0],dev_days[-1])
    original=factor("resolve","--scope","builtin","--factor","etf_momentum")["definition"]
    spec={**original,"formula":"rolling_mean(etf_close, 5) / rolling_mean(etf_close, days) - 1",
          "display_name":"Two means"}
    registered=factor("register","--factor","etf_two_means","--definition",json.dumps(spec))
    grants=[]
    with no_payload(monkeypatch):
        for days in (10,20):
            study=factor("start","--scope","workspace","--factor","etf_two_means","--parameters",json.dumps({"days":days}))
            grants.append(factor("authorize-etf-multi-fit","--study",study["study_id"], "--name",cycle["name"],
                       "--cycle",cycle["cycle_id"],"--research-grant",current,
                       "--expires-at","2099-12-31T00:00:00+08:00"))
    result=factor("study-etf-multi-batch","--name",cycle["name"],"--cycle",cycle["cycle_id"],
                  "--grants",*(g["grant_id"] for g in grants),"--compare")
    a,b=result["reports"]
    comparison=result["comparison"]
    left,right=(comparison["results"][r["receipt_id"]] for r in (a,b))
    assert [h["matched"] for h in left]==[h["matched"] for h in right]==[h["matched"] for h in b["horizons"]]
    assert [h["cohort_id"] for h in left]==[h["cohort_id"] for h in right]
    assert left[0]["assets"]["511260"]["hold_mean"]==right[0]["assets"]["511260"]["hold_mean"]
    assert a["receipt_id"]!=b["receipt_id"] and a["factor_version"]==b["factor_version"]
    assert [a["parameters"]["days"],b["parameters"]["days"]]==[10,20]
    assert [a["history"],b["history"]]==[10,20]
    assert a["evaluation_mode"]==b["evaluation_mode"]=="association"
    assert a["horizons"][0]["assets"]["511260"]["timing_mean"] is None
    assert b["horizons"][0]["assets"]["511260"]["timing_mean"] is None
    assert a["horizons"][0]["matched"]>b["horizons"][0]["matched"]>0
    # Flat close fixture yields exactly zero once ready; source's intentional gap is preserved.
    assert a["horizons"][0]["assets"]["511260"]["diagnostics"]["full"]["pearson"]["reason"]=="constant_signal"
    with no_payload(monkeypatch):
        for report in (a,b):
            factor("etf-multi-collection","--collection-action","save","--receipt",report["receipt_id"],"--horizon","5")
            assert factor("read-etf-multi","--receipt",report["receipt_id"])==report
        entries=factor("etf-multi-collection","--collection-action","list")["entries"]
        assert {e["receipt"]["receipt_id"] for e in entries}=={a["receipt_id"],b["receipt_id"]}
        from prajna_core.factor.etf_multi_board import render_reports
        page = render_reports([a,b],[comparison])
        assert a["receipt_id"] in page and b["receipt_id"] in page and "switchReport" in page
        # Only an explicit local engineering evidence folder receives synthetic artifacts.
        import os
        from pathlib import Path
        if target := os.environ.get("PRAJNA_FRAMEWORK_EVIDENCE"):
            out=Path(target)
            out.mkdir(parents=True, exist_ok=True)
            (out/"F4F3-双参数.html").write_text(page)
            (out/"F4F3-样例.json").write_text(json.dumps({"workspace":str(tmp_path),"reports":[a,b]},sort_keys=True))
            for report in (a,b):
                factor("etf-multi-collection","--collection-action","remove","--receipt",report["receipt_id"])


    # F1/F2: choose an exact smaller member set and score interval, then compare
    # with a separately computed slice of the full synthetic Development axis.
    from prajna_core.data import etf_research_builds as db
    from prajna_core.data.etf_research_cycles import narrow_native_etf_discovery
    from prajna_core.data.daily_package import package_instant
    from prajna_core.factor.etf_study import _series
    from prajna_core.factor.etf_multi_study import common_windows
    from prajna_core.factor.registry import resume_study
    from prajna_core.workspace.roots import resolve_workspace

    def scoped_grant(symbols, first, last, **options):
        return factor("authorize-etf-multi-fit", "--study", a["study_id"], "--name",cycle["name"],
                      "--cycle",cycle["cycle_id"], "--research-grant",current,
                      "--expires-at","2099-12-31T00:00:00+08:00","--symbols",*symbols,
                      "--score-start",first,"--score-end",last,**options)
    first,last=dev_days[20],dev_days[26]
    with no_payload(monkeypatch):
        sub=scoped_grant(("511260","518880"),first,last)
        swapped=scoped_grant(("513300","518880"),first,last)
        factor("authorize-etf-multi-fit", "--study",a["study_id"], "--name",cycle["name"],
               "--cycle",cycle["cycle_id"], "--research-grant",current,
               "--expires-at","2099-12-31T00:00:00+08:00","--symbols","999999",code=2)
        factor("authorize-etf-multi-fit", "--study",a["study_id"], "--name",cycle["name"],
               "--cycle",cycle["cycle_id"], "--research-grant",current,
               "--expires-at","2099-12-31T00:00:00+08:00","--score-end",cycle["validation_boundary"]["start"],code=2)
    assert sub["selection"]["start"]==dev_days[11] and sub["selection"]["end"]==last
    assert sub["score_window"]=={"start":first,"end":last}
    old_read=db.read_native_etf_partition
    seen=[]
    def audited(root,version,day,table,symbols,columns,*args,**kwargs):
        seen.append((version,day,table,tuple(symbols),tuple(columns)))
        return old_read(root,version,day,table,symbols,columns,*args,**kwargs)
    monkeypatch.setattr(db,"read_native_etf_partition",audited)
    def run(bound):
        seen.clear()
        report=factor("study-etf-multi","--study",bound["study_id"],"--name",cycle["name"],
                      "--cycle",cycle["cycle_id"],"--grant",bound["grant_id"])
        assert seen and len(seen)==len(set((v,d,t) for v,d,t,_,_ in seen))
        assert {s for _,_,_,members,_ in seen for s in members}==set(bound["selection"]["symbols"])
        assert all(dev_days[11]<=d<=last for _,d,_,_,_ in seen)
        return report,len(seen)
    report,read_count=run(sub)
    changed,changed_count=run(swapped)
    assert set(report["coverage"])=={"511260","518880"}
    assert set(changed["coverage"])=={"513300","518880"}
    assert all(w["development_sessions"]==7 for w in report["coverage"].values())
    assert report["horizons"][2]["matched"]==0 and report["horizons"][2]["assets"]["511260"]["hold_mean"] is None
    roots=resolve_workspace(tmp_path)
    study=resume_study(roots,a["study_id"])
    monkeypatch.setattr(db,"read_native_etf_partition",old_read)
    with narrow_native_etf_discovery(roots,cycle["name"],cycle["cycle_id"],current) as reader:
        full=reader.observations(symbols=swapped["selection"]["symbols"])
    reference={}
    for symbol in swapped["selection"]["symbols"]:
        local={**full,"observations":[r for r in full["observations"] if r["symbol"]==symbol]}
        decisions,cells,status,_=_series(local,study["resolution"],inputs=swapped["factor_inputs"])
        reference[symbol]=(decisions[20:27],cells[20:27],status[20:27])
    expected=common_windows(reference,fit_at=package_instant(changed["fit_at"],"fit_at"),lookback=9,
                            diagnostics=changed["diagnostics_policy"],association_only=True)
    assert expected==changed["horizons"]
    # User-facing selection resolves the unique current scope without grant/cycle/receipt IDs.
    simple=("--factor","etf_two_means","--scope","workspace","--parameters-list",'[{"days":10},{"days":20}]',
            "--symbols","513300","518880","--score-start",first,"--score-end",last,"--compare")
    with no_payload(monkeypatch):
        preview=factor("research-etf-multi",*simple,"--preview")
        assert preview["status"]=="preview" and preview["market_body_read"] is False
        assert [p["history"] for p in preview["plans"]]==[10,20]
    seen.clear()
    monkeypatch.setattr(db,"read_native_etf_partition",audited)
    joined=factor("research-etf-multi",*simple,"--execute")
    assert len(seen)==len(set((v,d,t) for v,d,t,_,_ in seen))
    assert joined["reports"][0]["horizons"]==changed["horizons"]
    assert [r["parameters"]["days"] for r in joined["reports"]]==[10,20]
    assert "comparison" in joined
    operator_read_count=len(seen)
    monkeypatch.setattr(db,"read_native_etf_partition",old_read)
    # F5: select the actual saved result, pin the exact definition in the
    # existing strategy registry, then authorize the independent native decision.
    with no_payload(monkeypatch):
        factor("etf-multi-collection","--collection-action","save","--receipt",a["receipt_id"],"--horizon","5")
        chosen=factor("reuse-etf-multi","--receipt",a["receipt_id"],"--for-strategy","demo_template")
        assert chosen["version"]==a["factor_version"] and chosen["parameters"]=={"days":10}
        assert not chosen["decision_authorized"] and "research_grant" not in chosen and "horizons" not in chosen
        decision=factor("authorize-fixed","--for-strategy","demo_template","--study",chosen["study_id"],
                  "--name",cycle["name"],"--cycle",cycle["cycle_id"],"--research-grant",prior,
                  "--symbol","513300","--session",last,"--expires-at","2099-12-31T00:00:00+08:00")
        assert decision["history"]==10 and len(decision["sessions"])==10
    seen.clear()
    monkeypatch.setattr(db,"read_native_etf_partition",audited)
    result=factor("evaluate-fixed","--for-strategy","demo_template","--study",chosen["study_id"],
                  "--name",cycle["name"],"--cycle",cycle["cycle_id"],"--grant",decision["grant_id"])
    assert result["status"]=="computed"
    assert result["value"]==pytest.approx(reference["513300"][0][-1]["value"])
    assert seen and {d for _,d,_,_,_ in seen}==set(decision["sessions"])
    assert {s for _,_,_,members,_ in seen for s in members}=={"513300"}
    assert not result["decision_ready"] and not result["formal_validation_eligible"]
    # A composite study carries a pinned transitive dependency, not today's alias.
    child={**original,"formula":"etf_two_means * 2","inputs":{},"parameters":{},
           "dependencies":{"compute":{"expression":"1"},"upstream":{"etf_two_means":a["factor_version"]}}}
    factor("register","--factor","etf_framework_child","--definition",json.dumps(child))
    child_pin=factor("start","--scope","workspace","--factor","etf_framework_child")
    child_fit=factor("authorize-etf-multi-fit","--study",child_pin["study_id"],"--name",cycle["name"],
                     "--cycle",cycle["cycle_id"],"--research-grant",current,
                     "--expires-at","2099-12-31T00:00:00+08:00","--symbols","513300",
                     "--score-start",last,"--score-end",last)
    child_report=factor("study-etf-multi","--study",child_pin["study_id"],"--name",cycle["name"],
                        "--cycle",cycle["cycle_id"],"--grant",child_fit["grant_id"])
    assert child_report["upstream_pins"][0]["version"]==a["factor_version"]
    child_choice=factor("reuse-etf-multi","--receipt",child_report["receipt_id"],"--for-strategy","demo_template")
    assert child_choice["upstream"][0]["version"]==a["factor_version"]
    # A newer definition must not replace the chosen old version.
    factor("upgrade","--factor","etf_two_means","--previous",a["factor_version"],"--definition",
           json.dumps({**spec,"formula":"rolling_mean(etf_close, 4) / rolling_mean(etf_close, days) - 1"}))
    assert factor("reuse-etf-multi","--receipt",a["receipt_id"],"--for-strategy","demo_template")==chosen
    factor("deprecate","--factor","etf_two_means","--version",a["factor_version"])
    factor("archive","--factor","etf_two_means","--version",a["factor_version"])
    with no_payload(monkeypatch):
        factor("reuse-etf-multi","--receipt",a["receipt_id"],"--for-strategy","demo_template",code=2)
        factor("reuse-etf-multi","--receipt",child_report["receipt_id"],"--for-strategy","demo_template",code=2)
        factor("etf-multi-collection","--collection-action","remove","--receipt",a["receipt_id"])
        assert factor("read-etf-multi","--receipt",a["receipt_id"])==a
    monkeypatch.setattr(db,"read_native_etf_partition",old_read)
    if target:=os.environ.get("PRAJNA_FRAMEWORK_EVIDENCE"):
        (Path(target)/"F1F2-证据.json").write_text(json.dumps({"reports":[report,changed],
          "physical_reads":[read_count,changed_count],"reference_exact":True,
           "operator_preview":preview,"operator_reports":joined,"operator_shared_read_count":operator_read_count},sort_keys=True))
        (Path(target)/"F5-证据.json").write_text(json.dumps({"chosen":chosen,"decision":result,
             "child_choice":child_choice,"exact_signal":True,"archived_root_refused":True,
             "archived_dependency_refused":True},sort_keys=True))


def test_pinned_projection_evaluates_upstream_union_and_causal_prefix(tmp_path, factor):
    from prajna_core.factor.expression import evaluate_projected_asset
    from prajna_core.factor.registry import resume_study
    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    original=factor("resolve","--scope","builtin","--factor","etf_momentum")["definition"]
    parent=factor("register","--factor","etf_base", "--definition",
                  json.dumps({**original,"parameters":{"days":{"type":"integer","minimum":1,"default":1}}}))
    pin=factor("resolve","--factor","etf_base","--scope","workspace")["version"]
    child={**original,"formula":"etf_base * 2","inputs":{},"parameters":{},
           "dependencies":{"compute":{"expression":"1"},"upstream":{"etf_base":pin}}}
    factor("register","--factor","etf_upstream_child","--definition",json.dumps(child))
    started=factor("start","--scope","workspace","--factor","etf_upstream_child")
    study=resume_study(resolve_workspace(tmp_path),started["study_id"])
    days=["2024-01-01","2024-01-02","2024-01-03","2024-01-04"]
    def compute(values):
        return evaluate_projected_asset(study["resolution"],days,{"etf_close":values},
               ["observed" if v is not None else "missing" for v in values],upstream=study["upstream"])
    rows=compute([2.,4.,None,8.])
    assert rows[0]["reason"]=="warmup" and rows[1]["value"]==2
    assert rows[2]["reason"] and rows[3]["reason"]
    assert compute([2.,4.,None,80.])[:3]==rows[:3]
    with pytest.raises(ValueError):
        evaluate_projected_asset(study["resolution"],days,{"etf_close":[2,4,5,8]},["observed"]*4)
