"use strict";
(()=>{
const $=s=>document.querySelector(s), all=s=>Array.from(document.querySelectorAll(s));
const app=JSON.parse($("#records").textContent), rows=[...app.rows,...(app.unavailable??[]).map(name=>({name,strategy:"",curve:[],unavailable:true}))];
if(app.unavailable?.length){
 $("#failures").hidden=false;
 $("#failures").textContent="暂不可用 · "+app.unavailable.join("、");
}
const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt=(v,n=2)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{minimumFractionDigits:n,maximumFractionDigits:n}):"—";
const signed=(v,n=2)=>Number.isFinite(v)?(v>0?"+":"")+fmt(v,n):"—";
const pct=v=>Number.isFinite(v)?signed(v)+"%":"—";
const hue=v=>v>0?"gain":v<0?"loss":"";

const short=day=>esc(day.slice(5));
const label=app.paired?"同期回测":"同期基准";
function draw(r){
 const container=$("#plot");if(!container)return;
 const points=r.series;
 if(!points.length){container.innerHTML='<div class="empty">暂无共同结算日，待对比</div>';return}
 const W=container.clientWidth,H=container.clientHeight,L=47,R=12,T=15,B=28;
 const values=points.flatMap(p=>[p.tracking,p.backtest]);
 const step=Math.max(.1,Math.ceil((Math.max(...values,0)-Math.min(...values,0))*2)/10);
 const lo=Math.floor(Math.min(...values,0)/step)*step, hi=Math.max(lo+step,Math.ceil(Math.max(...values,0)/step)*step);
 const x=i=>L+(W-L-R)*i/Math.max(points.length-1,1),y=v=>T+(hi-v)*(H-T-B)/(hi-lo);
 let svg='<svg role="img" aria-label="跟踪与对照累计收益率曲线" viewBox="0 0 '+W+' '+H+'"><defs><linearGradient id="area" x2="0" y2="1"><stop stop-color="#12a88d" stop-opacity=".16"/><stop offset="1" stop-color="#12a88d" stop-opacity=".01"/></linearGradient></defs>';
 const tickLabel=(x,y,text,anchor)=>'<text x="'+x+'" y="'+y+'" text-anchor="'+anchor+'" fill="#738599" font-size="11">'+text+'</text>';
 for(let n=lo;n<=hi+.00001;n+=step){
   svg+='<path d="M'+L+' '+y(n)+' H'+(W-R)+'" stroke="'+(Math.abs(n)<.0001?"#c5d2dc":"#e4ebf1")+'" stroke-dasharray="3 4"/>'+tickLabel(L-8,y(n)+4,(Math.abs(n)<.0001?0:n).toFixed(1)+"%","end");
 }
 const ticks=Math.min(points.length,W>490?7:4);
 for(let i=0;i<ticks;i++){let j=Math.round(i*(points.length-1)/Math.max(ticks-1,1));svg+=tickLabel(x(j),H-4,short(points[j].date),i===ticks-1?"end":i?"middle":"start")}
 const path=k=>points.map((p,i)=>(i?"L":"M")+x(i)+" "+y(p[k])).join("");
 svg+='<path d="'+path("tracking")+'V'+(H-B)+'H'+L+'Z" fill="url(#area)"/>';
 for(const [k,c] of [["tracking","#008c78"],["backtest","#5579dd"]]){
   svg+='<path d="'+path(k)+'" stroke="'+c+'" stroke-width="'+(k==="backtest"?'2.2" stroke-dasharray="5 3':'2.4')+'" stroke-linecap="round" stroke-linejoin="round" fill="none"/><circle cx="'+x(points.length-1)+'" cy="'+y(points.at(-1)[k])+'" r="4" fill="'+c+'" stroke="#fff" stroke-width="1.5"/>';
 }
 container.innerHTML=svg+'<path id="cursor" stroke="#90a3b4" stroke-dasharray="3 3"/></svg><div class="tip" hidden></div>';
 const tip=$(".tip");
 container.onpointermove=e=>{
   const index=Math.max(0,Math.min(points.length-1,Math.round((e.clientX-container.getBoundingClientRect().left-L)/(W-L-R)*(points.length-1))));
   const p=points[index];$("#cursor").setAttribute("d","M"+x(index)+" "+T+"V"+(H-B));
   tip.innerHTML=esc(p.date)+"<br>模拟跟踪　"+pct(p.tracking)+"<br>"+label+"　"+pct(p.backtest)+"<br>偏差　"+signed(p.gap,3)+" 个百分点";tip.hidden=false;
   tip.style.left=Math.min(Math.max(0,x(index)+(x(index)>W/2?-tip.offsetWidth-10:10)),W-tip.offsetWidth)+"px";
 };
 container.onpointerleave=()=>{tip.hidden=true;$("#cursor").removeAttribute("d")};
}
let selected;
for(const r of rows){
 r.series=compare(r.curve,r.initial);
 r.last=r.series.at(-1);
 r.point=r.curve.at(-1);
 r.gap=r.last?.gap;
 const prior=r.curve.at(-2)?.tracking??r.initial;
 r.today=r.point&&prior>0?100*(r.point.tracking/prior-1):null;
}
function detail(r){
 const target=$("#detail");
 if(!r||!r.point){target.textContent=r?.unavailable?"账户暂不可用":r?"暂无共同结算日，待对比":"";return}
 const p=r.point;
 const holdings=Object.entries(p.positions).map(([s,n])=>'<tr><td>'+esc(s)+'</td><td>'+esc(n)+'</td></tr>').join("");
 const trades=r.trades.slice().reverse().map(t=>'<tr>'+[t.date,t.symbol,t.quantity,t.price,t.fee].map(v=>'<td>'+esc(v)+'</td>').join("")+'</tr>').join("");
 target.innerHTML='<div class="grid"><article class="panel chart"><h2>'+esc(r.name)+' · 累计收益率</h2>'+
 '<div class="legend"><div><small><i class="line"></i>跟踪</small><b>'+pct(r.last.tracking)+'</b></div>'+
 '<div><small><i class="line alt"></i>'+label+' · '+esc(r.comparison??app.comparison)+'</small><b>'+pct(r.last.backtest)+'</b></div></div>'+
 '<div id="plot" class="plot"></div></article><article class="panel weights"><h2>收盘持仓</h2>'+
 '<div class="legend"><div><small>净值（元）</small><b>'+fmt(p.tracking)+'</b></div><div><small>现金（元）</small><b>'+fmt(Number(p.cash))+'</b></div></div>'+
 '<table><thead><tr><th>证券</th><th>份额</th></tr></thead><tbody>'+(holdings||'<tr><td colspan="2">空仓</td></tr>')+'</tbody></table>'+
 '<p class="footnote">待执行目标　'+esc(p.pending==null?"无":JSON.stringify(p.pending))+'</p></article></div>'+
 '<section class="panel records"><h2>成交明细</h2><div class="scroll"><table><thead><tr><th>日期</th><th>证券</th><th>买卖份额</th><th>价格</th><th>费用（元）</th></tr></thead><tbody>'+
 (trades||'<tr><td colspan="5">尚无成交</td></tr>')+'</tbody></table></div></section>';
 draw(r)
}
function refresh(){
 const key=$("#sort").value, search=$("#query").value.toLowerCase().trim();
 const status=$("#status").value;
 const list=rows.filter(r=>(r.name+" "+r.strategy).toLowerCase().includes(search) &&
   (status==="all" || (r.unavailable?"unavailable":r.waiting?"waiting":"settled")===status));
 const score=r=>Number.isFinite(r[key])?(key==="gap"?Math.abs(r[key]):r[key]):-Infinity;
 if(key!=="default")list.sort((a,b)=>score(b)-score(a));
 if(!list.includes(selected))selected=list[0];
 $("#rows").innerHTML=list.map((r,i)=>{
   const p=r.point;
   return '<tr data-id="'+i+'" class="'+(selected===r?'selected':'')+'"><td><button class="name">'+esc(r.name)+'</button><br><small>'+esc(r.strategy)+(r.estimate?' · 分钟估值 '+esc(r.estimate):'')+'</small></td>'+
     '<td><span class="badge '+(r.unavailable||r.waiting?'warn':'')+'">'+(r.unavailable?"暂不可用":!p?"待对比":r.waiting?"等待结算":"已结算")+'</span></td><td>'+fmt(p?.tracking/r.initial,4)+'</td>'+
     '<td class="'+hue(r.today)+'">'+pct(r.today)+'</td><td>'+pct(r.last?.tracking)+'</td><td>'+pct(r.last?.backtest)+'</td><td>'+signed(r.gap,3)+'</td>'+
     '<td>'+(!p?"—":p.missed?"未决策":"已完成")+'</td><td>'+esc(p?.date||"—")+'</td></tr>'
 }).join("")||'<tr><td colspan="9">没有匹配的账户</td></tr>';
 all("tr[data-id]").forEach(el=>el.onclick=()=>{selected=list[Number(el.dataset.id)];refresh()});
 detail(selected)
}
$("#compare").textContent=label;
$("#refresh").onclick=()=>location.reload();
$("#query").oninput=$("#sort").onchange=$("#status").onchange=refresh;
window.addEventListener("resize",()=>{if(selected?.point)draw(selected)});
refresh();
})();
