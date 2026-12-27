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
    record_workspace(tmp_path)
    dates = [date(2024, 4, 1) + timedelta(days=i) for i in range(65)]
    sessions = [d.isoformat() for d in dates if d.weekday() < 5]
    start, end = dates[0].isoformat(), dates[-1].isoformat()
    release, _ = synthetic_release(tmp_path, capsys, fields=("etf_close", "suspended"),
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
    days=cycle["development"]
    current=grant(days[0],days[-1])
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
                  "--grants",*(g["grant_id"] for g in grants))
    a,b=result["reports"]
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
        page = render_reports([a,b])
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
