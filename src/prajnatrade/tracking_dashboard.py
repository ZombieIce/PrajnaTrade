"""Self-contained presentation of verified, committed operator projections."""

import html
import json
import re

STYLE = """
<style>
:root{color-scheme:light;--bg:#f7f6f2;--panel:#fffefa;--ink:#24313c;--muted:#60717d;
--line:#deded7;--accent:#287477;--alert:#874200;--warning:#fff0d6}
:root[data-theme=dark]{color-scheme:dark;--bg:#111820;--panel:#19232e;--ink:#e0e7ed;
--muted:#a3b2bf;--line:#344350;--accent:#79cbc6;--alert:#ffd491;--warning:#382b1c}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.6 system-ui,sans-serif}main{max-width:1440px;margin:auto;padding:28px}
h1{font-size:30px;letter-spacing:-.03em;margin:0}h2{font-size:19px}h3{font-size:16px}
header,.toolbar,.legend{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header{justify-content:space-between}p{color:var(--muted)}button,select{font:inherit;
background:var(--panel);color:var(--ink);border:1px solid var(--line);border-radius:8px;
padding:7px 12px;cursor:pointer}button[aria-pressed=true]{background:var(--accent);color:var(--bg)}
button:focus-visible,select:focus-visible,canvas:focus-visible{outline:3px solid var(--accent)}
.panel,.chart-card,details{background:var(--panel);border:1px solid var(--line);
border-radius:12px;padding:18px;margin:16px 0}.badge{display:inline-block;border:1px solid var(--line);
border-radius:20px;padding:2px 10px;font-size:12px;margin:3px}.banner{background:var(--warning);
color:var(--alert);padding:14px;border:1px solid var(--alert);border-radius:8px;margin:12px 0}
.chart-card h2{margin:0}.chart-card canvas{width:100%;height:230px;display:block;touch-action:none}
.live-strip{display:block;min-height:26px;font-variant-numeric:tabular-nums;color:var(--muted)}
#crosshair-tooltip{position:fixed;right:24px;bottom:18px;max-width:70vw;padding:10px 14px;
border:1px solid var(--accent);border-radius:8px;background:var(--panel);z-index:5;pointer-events:none}
.legend label{padding:5px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:8px;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
.scroll{overflow:auto}summary{cursor:pointer;font-weight:600}pre,code{overflow-wrap:anywhere;
white-space:pre-wrap}pre{max-height:420px;overflow:auto}.weights{display:flex;height:18px;
border-radius:5px;overflow:hidden;background:var(--line)}.weights span{display:block}
.stats{display:flex;gap:24px;flex-wrap:wrap}.stats strong{display:block;font-size:21px}
.audit-content svg{max-width:100%;height:auto}.audit-content{overflow:auto}
.audit-content .warning{background:var(--warning);color:var(--alert)}
.audit-content a{color:var(--accent)}.audit-content details{border-radius:6px}
@media(max-width:650px){main{padding:12px}.grid{display:block}.chart-card{padding:10px}}
</style>
"""

SCRIPT = r"""
(() => {
"use strict";
const data=JSON.parse(document.getElementById("tracking-data").textContent);
const $=id=>document.getElementById(id);
const colors=["#288b8d","#d17c38","#8670bb","#cf6078","#648b42","#4f83c2"];
let benchmark=data.benchmark_release_id, horizon="All", selected=-1, relative=false, mode="return";
const visible=new Set(data.releases.map(r=>r.id));
const dates=data.releases.find(r=>r.curve.length)?.curve.map(p=>p.date)||[];
const series=data.releases.filter(r=>r.curve.length===dates.length && dates.length);
const finite=x=>typeof x==="number"&&Number.isFinite(x);
const fmt=(x,unit)=>finite(x)?`${x.toLocaleString("en-US",{maximumFractionDigits:4})}${unit}`:"n/a";
function projection(){
 const base=series.find(r=>r.id===benchmark);
 return series.map(r=>{
  let peak=1,ratioPeak=1;
  return {...r,points:r.curve.map((p,i)=>{
   const wealth=p.wealth_index;
   peak=Math.max(peak,wealth);
   const reference=base?.curve[i]?.wealth_index;
   const ratio=reference>0?wealth/reference:null;
   if(ratio!==null)ratioPeak=Math.max(ratioPeak,ratio);
   return {date:p.date,nav:mode==="nav"?p.nav:(wealth-1)*100,
    excess:reference===undefined?null:(wealth-reference)*100,
    underwater:wealth>0?(wealth/peak-1)*100:null,
    relative:ratio===null||ratio<=0?null:(ratio/ratioPeak-1)*100};
  })};
 });
}
function indices(){
 if(horizon==="All"||!dates.length)return dates.map((_,i)=>i);
 const end=new Date(dates.at(-1)+"T00:00:00Z");
 const months={ "1M":1,"3M":3,"1Y":12 }[horizon];
 const day=end.getUTCDate();end.setUTCDate(1);end.setUTCMonth(end.getUTCMonth()-months);
 const last=new Date(Date.UTC(end.getUTCFullYear(),end.getUTCMonth()+1,0)).getUTCDate();
 end.setUTCDate(Math.min(day,last));
 const cutoff=end.toISOString().slice(0,10);
 return dates.map((_,i)=>i).filter(i=>dates[i]>=cutoff);
}
function draw(){
 const indicesShown=indices(), projected=projection();
 if(!indicesShown.includes(selected))selected=indicesShown.at(-1)??-1;
 $("visible-range").textContent=indicesShown.length
  ?`${dates[indicesShown[0]]} – ${dates[indicesShown.at(-1)]} · ${indicesShown.length} sessions`:"No common committed observations";
 for(const key of ["nav","excess","underwater"]){
  const canvas=$(key+"-chart"),ctx=canvas.getContext("2d"),box=canvas.getBoundingClientRect();
  const dpr=window.devicePixelRatio||1,w=box.width,h=box.height;
  canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);ctx.scale(dpr,dpr);
  const active=projected.filter(r=>visible.has(r.id));
  const values=active.flatMap(r=>indicesShown.flatMap(i=>[r.points[i][key],
   ...(key==="underwater"&&relative?[r.points[i].relative]:[])])).filter(finite);
  let lo=Math.min(0,...values),hi=Math.max(0,...values);if(lo===hi){lo-=1;hi+=1}
  const left=65,right=w-20,top=18,bottom=h-30;
  const x=i=>left+(indicesShown.indexOf(i)/Math.max(1,indicesShown.length-1))*(right-left);
  const y=v=>bottom-(v-lo)/(hi-lo)*(bottom-top);
  const css=getComputedStyle(document.documentElement);
  ctx.font="11px system-ui";ctx.fillStyle=css.getPropertyValue("--muted");
  ctx.strokeStyle=css.getPropertyValue("--line");ctx.lineWidth=1;
  for(let n=0;n<4;n++){const val=lo+(hi-lo)*n/3;
   ctx.beginPath();ctx.moveTo(left,y(val));ctx.lineTo(right,y(val));ctx.stroke();
   ctx.fillText(fmt(val,""),2,y(val)-3)}
  if(indicesShown.length){
   ctx.fillText(dates[indicesShown[0]],left,h-7);
   ctx.fillText(dates[indicesShown.at(-1)],Math.max(left,right-75),h-7);
  }
  for(const r of active){
   const color=colors[data.releases.findIndex(v=>v.id===r.id)%colors.length];
   for(const field of key==="underwater"&&relative?[key,"relative"]:[key]){
    ctx.strokeStyle=color;ctx.lineWidth=2;ctx.setLineDash(field==="relative"?[5,4]:[]);
    ctx.beginPath();let started=false;
    for(const i of indicesShown){const val=r.points[i][field];if(!finite(val)){started=false;continue}
     if(started)ctx.lineTo(x(i),y(val));else ctx.moveTo(x(i),y(val));started=true}
    ctx.stroke();ctx.setLineDash([]);
    if(indicesShown.length===1&&finite(r.points[indicesShown[0]][field])){
     ctx.fillStyle=color;ctx.beginPath();ctx.arc(x(indicesShown[0]),y(r.points[indicesShown[0]][field]),3,0,Math.PI*2);ctx.fill()}
   }
  }
  if(selected>=0){ctx.strokeStyle=css.getPropertyValue("--muted");ctx.setLineDash([3,3]);
   ctx.beginPath();ctx.moveTo(x(selected),top);ctx.lineTo(x(selected),bottom);ctx.stroke();ctx.setLineDash([])}
  canvas.dataset.crosshairDate=dates[selected]||"";
  canvas.dataset.sessions=String(indicesShown.length);
  const unit=key==="nav"&&mode==="nav"?" CNY":key==="excess"?" pp":"%";
  const live=active.map(r=>`${r.label}: ${fmt(r.points[selected]?.[key],unit)}`
    +(key==="underwater"&&relative?` · relative ${fmt(r.points[selected]?.relative,"%")}`:"")).join(" · ");
  $(key+"-live").textContent=selected<0?"No committed observations":`${dates[selected]} · ${live}`;
  canvas.setAttribute("aria-label",$(key+"-live").textContent);
 }
 $("crosshair-tooltip").textContent=selected<0?"No common committed observations":
  ["nav","excess","underwater"].map(key=>$(key+"-live").textContent).join(" | ");
 $("metric-body").replaceChildren();
 for(const r of projected){
  const tr=document.createElement("tr"),last=r.points.at(-1);
  const worst=Math.min(0,...r.points.map(p=>p.underwater).filter(finite));
  let longest=0,current=0;
  for(const p of r.points){current=p.underwater<0?current+1:0;longest=Math.max(longest,current)}
  const ratios=r.points.map(p=>p.relative).filter(finite);
  for(const value of [r.label,fmt((r.curve.at(-1).wealth_index-1)*100,"%"),
   fmt(last?.excess," pp"),fmt(worst,"%"),String(longest),
   relative&&ratios.length?fmt(Math.min(0,...ratios),"%"):"n/a"]){
   const td=document.createElement("td");td.textContent=value;tr.append(td)}
  $("metric-body").append(tr);
 }
}
for(const key of ["nav","excess","underwater"]){
 const canvas=$(key+"-chart");
 canvas.addEventListener("pointermove",e=>{
  const ids=indices(),box=canvas.getBoundingClientRect();
  const fraction=Math.max(0,Math.min(1,(e.clientX-box.left-65)/(box.width-85)));
  selected=ids[Math.round(fraction*Math.max(0,ids.length-1))]??-1;draw();
 });
 canvas.addEventListener("keydown",e=>{
  if(!["ArrowLeft","ArrowRight","Home","End"].includes(e.key))return;e.preventDefault();
  const ids=indices();let n=ids.indexOf(selected);
  n=e.key==="Home"?0:e.key==="End"?ids.length-1:n+(e.key==="ArrowLeft"?-1:1);
  selected=ids[Math.max(0,Math.min(ids.length-1,n))]??-1;draw();
 });
}
$("benchmark").addEventListener("change",e=>{benchmark=e.target.value;draw()});
$("curve-mode").addEventListener("change",e=>{mode=e.target.value;draw()});
$("relative").addEventListener("change",e=>{relative=e.target.checked;draw()});
document.querySelectorAll("[data-horizon]").forEach(b=>b.addEventListener("click",()=>{
 horizon=b.dataset.horizon;document.querySelectorAll("[data-horizon]").forEach(v=>v.setAttribute("aria-pressed",String(v===b)));draw();
}));
document.querySelectorAll("[data-series]").forEach(b=>b.addEventListener("change",()=>{
 if(b.checked)visible.add(b.dataset.series);else visible.delete(b.dataset.series);draw();
}));
$("theme").addEventListener("click",()=>{
 const dark=document.documentElement.dataset.theme!=="dark";
 document.documentElement.dataset.theme=dark?"dark":"light";
 $("theme").textContent=dark?"Slate Obsidian · dark":"Porcelain · light";draw();
});
new ResizeObserver(draw).observe($("nav-chart"));draw();
})();
"""


def _encoded(value: object) -> str:
    return (json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            .replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e"))


def _escape(value: object) -> str:
    return html.escape(str(value), quote=True)


def _table(headers: list[str], rows: list[list]) -> str:
    return (
        '<div class="scroll"><table><thead><tr>'
        + "".join(f"<th>{_escape(h)}</th>" for h in headers)
        + "</tr></thead><tbody>"
        + "".join("<tr>" + "".join(
            "<td>" + _escape("n/a" if v is None else v) + "</td>" for v in row
        ) + "</tr>" for row in rows) + "</tbody></table></div>"
    )


def _operations(report: dict, label: str) -> str:
    portfolio = report.get("latest_portfolio")
    pending = report.get("pending_orders") or {"status": "insufficient_evidence"}
    status = pending["status"]
    content = (
        '<article class="panel"><h2>' + _escape(label) + '</h2>'
        '<span class="badge">' + _escape(report.get("scope", "unknown").upper()) + '</span>'
        '<span class="badge">' + _escape(report.get("admission_workflow", "release")) + '</span>'
        '<h3>Frozen pool</h3><p>' + _escape(", ".join(report.get("symbols") or [])) + '</p>'
        '<h3>Single frozen execution cost</h3><p>'
        + _escape(json.dumps(report.get("cost_policy") or {}, sort_keys=True))
        + ' · bps. No counterfactual stress-cost curves.</p>'
        '<section data-pending-status="' + _escape(status) + '"><h3>Pending next-open orders · '
        + _escape(status) + '</h3><p>' + _escape(pending.get("reason", "EVIDENCE_UNAVAILABLE")) + '</p>'
    )
    if status == "scheduled":
        content += (
            '<p>Estimated target holdings · prior_close estimates, not executable prices or promised fills. '
            'These are target shares / whole lots, not incremental order quantities; cash constraints, '
            'costs and actual next-session open prices can change fills. Signal '
            + _escape(pending.get("signal_date")) + ' → execution '
            + _escape(pending.get("execution_date")) + '</p>'
            + _table(
                ["Symbol", "Target weight", "Estimated shares", "Estimated lots", "Estimate basis"],
                [[t.get(k) for k in (
                    "symbol", "target_weight", "estimated_shares", "estimated_lots", "estimate_basis",
                )] for t in pending.get("targets", [])],
            )
        )
    elif status == "none":
        content += '<p>Clean hold / no rebalance. A clean committed signal confirms no orders.</p>'
    else:
        content += '<p>Insufficient evidence: paused or missing signal; not a clean hold.</p>'
    content += '</section><h3>Current portfolio</h3>'
    if not portfolio:
        content += '<p>No committed portfolio. Balances and weights unavailable.</p>'
    else:
        content += _table(
            ["Date", "NAV", "Cash", "Cash weight", "Market value", "Dividend receivables"],
            [[portfolio.get(k) for k in (
                "date", "nav", "cash", "cash_weight", "market_value", "dividend_receivables",
            )]],
        )
        positions = portfolio.get("positions", [])
        content += _table(
            ["Symbol", "Shares", "Market value", "Weight"],
            [[p.get(k) for k in ("symbol", "shares", "market_value", "weight")] for p in positions],
        )
        weights = [("Cash", portfolio.get("cash_weight"))] + [
            (p["symbol"], p.get("weight")) for p in positions
        ]
        if portfolio.get("nav"):
            weights.append(("Dividend receivables", portfolio.get("dividend_receivables", 0) / portfolio["nav"]))
        content += '<div class="weights" role="img" aria-label="Portfolio weight breakdown">'
        palette = ["#7b8b98", "#288b8d", "#d17c38", "#8670bb", "#cf6078", "#648b42"]
        for i, (name, weight) in enumerate(weights):
            if isinstance(weight, (int, float)):
                content += (
                    '<span style="width:' + str(max(0, min(100, weight * 100)))
                    + '%;background:' + palette[i % len(palette)] + '" title="'
                    + _escape(f"{name}: {weight:.2%}") + '"></span>'
                )
        content += '</div><p>' + " · ".join(
            _escape(f"{name}: {weight:.2%}" if isinstance(weight, (int, float)) else f"{name}: n/a")
            for name, weight in weights
        ) + '</p>'
    content += '<h3>Chronological rebalance · Whole-lot fill ledger</h3>'
    history = report.get("rebalance_history") or []
    if not history:
        content += '<p>No committed rebalance executions.</p>'
    for batch in sorted(history, key=lambda b: b.get("execution_date") or ""):
        content += (
            '<h4>Signal ' + _escape(batch.get("signal_date")) + ' → execution '
            + _escape(batch.get("execution_date")) + '</h4><p>Actual fill date: '
            + _escape(batch.get("fill_date") or "No fill")
            + ' · Total fees: ' + _escape(batch.get("total_fees")) + '</p>'
            + _table(
                ["Symbol", "Side", "Whole-lot shares", "Fill price", "Fee", "Slippage"],
                [[f.get(k) for k in ("symbol", "side", "quantity", "price", "fee", "slippage")]
                 for f in batch.get("fills", [])],
            )
            + _table(
                ["Unfilled symbol", "Status", "Reason"],
                [[o.get(k) for k in ("symbol", "status", "reason")]
                 for o in batch.get("unfilled", [])],
            )
        )
    return content + '</article>'


def _alerts(reports: list[dict]) -> str:
    messages = []
    for i, report in enumerate(reports):
        for batch in report.get("rebalance_history") or []:
            if any(o.get("status") == "missed_deadline" for o in batch.get("unfilled", [])):
                messages.append(f"v{i + 1} · {batch['execution_date']}: missed_deadline — no retroactive fill")
        for date, annotation in (report.get("daily_annotations") or {}).items():
            if ("committed_with_anomalies" in annotation or "other recorded anomaly" in annotation
                    or any(code in annotation for code in (
                        "cash_deficit", "corporate_action_terms_unavailable",
                        "signal_window_incomplete", "SIGNAL_PAUSED_UNTRUSTED_OBSERVATION",
                    ))):
                messages.append(f"v{i + 1} · {date}: {annotation}")
        for notice in report.get("scheduler_alerts") or []:
            messages.append(
                f"v{i + 1} · {notice['date']}: {notice['code']} — "
                f"{notice.get('message', 'Recorded diagnostic available via shadow alerts')} · "
                f"{notice.get('next_action', 'Inspect shadow alerts')}"
            )
    return "".join('<div class="banner" role="alert">' + _escape(m) + '</div>' for m in messages)


def render_dashboard(
    reports: list[dict], audit_html: str, *, benchmark: str | None = None,
    interval: dict | None = None, summary: str = "",
) -> str:
    """Render a shared workspace without reading data or selecting comparison dates."""
    releases = []
    for report in reports:
        rid = report["release"]["release_id"]
        shadow = {**report["shadow"], **report.get("overview_shadow", {})}
        days = shadow.get("days", [])
        metrics = report.get("metrics") or {}
        wealth = metrics.get("wealth_curve", [])
        if interval is None:
            points = [{"date": d["date"], "nav": d["result"].get("nav")} for d in days]
            first = points[0]["nav"] if points else None
            wealth = [{"date": p["date"], "wealth_index": p["nav"] / first}
                      for p in points if first and p["nav"] is not None]
        navs = {d["date"]: d["result"].get("nav") for d in days}
        releases.append({
            "id": rid, "label": (report.get("discovery", {}).get("strategy") or {}).get(
                "family", report.get("display_label", rid)
            ) + f" · v{len(releases) + 1}",
            "curve": [{**p, "nav": navs.get(p["date"])} for p in wealth],
            **{key: report.get(key) for key in (
                "symbols", "cost_policy", "latest_portfolio", "pending_orders", "rebalance_history",
            )},
        })
    if interval is None:
        curve = releases[0]["curve"] if releases else []
        interval = {"start": curve[0]["date"] if curve else None,
                    "end": curve[-1]["date"] if curve else None, "sessions": len(curve)}
    benchmark = benchmark or (releases[0]["id"] if releases else None)
    payload = {"benchmark_release_id": benchmark, "common_interval": interval, "releases": releases}
    options = "".join(
        f'<option value="{_escape(r["id"])}"'
        f'{" selected" if r["id"] == benchmark else ""}>{_escape(r["label"])}</option>'
        for r in releases
    )
    legend = "".join(
        f'<label><input type="checkbox" checked data-series="{_escape(r["id"])}">'
        f'{_escape(r["label"])}</label>' for r in releases
    )
    badges = "".join(
        '<span class="badge">' + _escape(report.get("scope", "unknown").upper()) + '</span>'
        '<span class="badge">' + _escape(report.get("admission_workflow", "release")) + '</span>'
        for report in reports
    )
    charts = "".join(
        f'<section class="chart-card"><h2>{label}</h2>'
        f'<output class="live-strip" id="{key}-live" aria-live="polite"></output>'
        f'<canvas id="{key}-chart" tabindex="0" role="img"></canvas></section>'
        for key, label in (
            ("nav", "NAV / cumulative return"), ("excess", "Same-start cumulative excess · pp"),
            ("underwater", "Underwater · standalone drawdown"),
        )
    )
    audit = re.search(r"<body[^>]*>(.*)</body>", audit_html, re.S)[1]
    audit += "".join(
        '<h3>' + _escape(r["label"]) + ' · Dividend events (committed)</h3><pre>'
        + _escape(json.dumps(report.get("daily_dividends"), ensure_ascii=False, indent=2))
        + '</pre><h3>Scheduler alerts · persisted operator notifications, not account fills</h3><pre>'
        + _escape(json.dumps(report.get("scheduler_alerts"), ensure_ascii=False, indent=2))
        + '</pre>' for report, r in zip(reports, releases, strict=True)
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
        'connect-src \'none\'; base-uri \'none\'; form-action \'none\'">'
        '<title>PrajnaTrade · Shadow Live</title>' + STYLE + '</head><body><main>'
        '<header><div><h1>Shadow Live</h1><p>Committed-ledger tracking workspace · read only</p></div>'
        '<button id="theme" type="button">Porcelain · light</button></header>'
        '<p>REAL / SYNTHETIC badges describe recorded scope, not acquisition certification. '
        'Invented real-schema fixtures remain synthetic mechanism verification, never real forward '
        'acceptance. Production acquisition prerequisites remain fail-closed.</p>'
        + badges
        + _alerts(reports)
        + summary
        + '<section class="panel"><div class="toolbar">'
        '<label>Relative benchmark <select id="benchmark">' + options + '</select></label>'
        '<label>Curve <select id="curve-mode"><option value="return">Cumulative return %</option>'
        '<option value="nav">NAV · CNY</option></select></label>'
        + "".join(f'<button type="button" data-horizon="{h}" aria-pressed="'
                  f'{"true" if h == "All" else "false"}">{h}</button>'
                  for h in ("1M", "3M", "1Y", "All"))
        + '<label><input id="relative" type="checkbox">Wealth-ratio relative drawdown</label>'
        '</div><p id="locked-interval">Locked common committed interval: '
        + _escape(f'{interval["start"]} – {interval["end"]} · {interval["sessions"]} sessions')
        + '</p><output id="visible-range"></output><div class="legend">' + legend + '</div>'
        '<p>Arrow keys / Home / End navigate synchronized crosshairs. Horizon changes only the '
        'viewport; same-start returns and running peaks retain the locked interval. '
        'No missing session is interpolated.</p></section>'
        + charts
        + '<output id="crosshair-tooltip" role="status"></output>'
        + '<section class="panel scroll"><h2>Locked interval metrics</h2><table><thead><tr>'
        '<th>Version</th><th>Cumulative return</th><th>Excess</th><th>Max drawdown</th>'
        '<th>Max underwater sessions</th><th>Relative max drawdown (optional)</th>'
        '</tr></thead><tbody id="metric-body"></tbody></table></section>'
        '<section id="operations"><h2>Operational tracking · committed ledger only</h2>'
        + "".join(_operations(report, r["label"]) for report, r in zip(reports, releases, strict=True))
        + '</section>'
        + '<details><summary>Audit · release hashes, snapshot lineage, halts, dividends and scheduler alerts</summary>'
        '<div class="audit-content">' + audit + '</div></details>'
        '<noscript>Interactive charts require JavaScript. Committed accounts and evidence remain '
        'available in the audit drawer.</noscript>'
        '<script id="tracking-data" type="application/json">' + _encoded(payload)
        + '</script><script>' + SCRIPT + '</script></main></body></html>\n'
    )
