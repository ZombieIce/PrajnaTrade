"use strict";
(()=>{
const frozenRows={};
const $=s=>document.querySelector(s), all=s=>Array.from(document.querySelectorAll(s));
const app=JSON.parse($("#records").textContent), rows=app.rows;
const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt=(v,n=2)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{minimumFractionDigits:n,maximumFractionDigits:n}):"—";
const signed=(v,n=2)=>Number.isFinite(v)?(v>0?"+":"")+fmt(v,n):"—";
const pct=v=>Number.isFinite(v)?signed(v)+"%":"—";
const hue=v=>v>0?"gain":v<0?"loss":"";
const names={"510880":"红利 ETF","513500":"标普 500 ETF","511010":"国债 ETF","518880":"黄金 ETF","159985":"豆粕 ETF","512100":"中证 1000 ETF"};
const paths={
 play:'<circle cx="12" cy="12" r="9"/><path d="m10 8 6 4-6 4Z"/>',
 signal:'<path d="M3 7h17l-4-4M21 17H4l4 4"/>',
 delay:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
 pause:'<circle cx="12" cy="12" r="9"/><path d="M10 9v6m4-6v6"/>',
 plus:'<path d="M5 12h14M12 5v14"/>',
 refresh:'<path d="M21 4v6h-6M3 20v-6h6M4.8 8A8 8 0 0 1 19 7l2 3M3 14l2 3a8 8 0 0 0 14.2-1"/>',
 search:'<circle cx="10" cy="10" r="6.8"/><path d="m15 15 6 6"/>',
 database:'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14a8 3 0 0 0 16 0V5M4 12a8 3 0 0 0 16 0"/>',
 archive:'<path d="M3 4h18v5H3zm2 5v11h14V9M10 13h4"/>',
 arrow:'<path d="m9 6 6 6-6 6"/>', down:'<path d="m6 9 6 6 6-6"/>',
 cross:'<path d="M6 6l12 12M6 18 18 6"/>',
 chart:'<path d="M3 19h18M5 15l5-5 4 3 6-8"/>'
};
const icon=(key,n=16)=>'<svg width="'+n+'" height="'+n+'" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+paths[key]+'</svg>';
all("[data-icon]").forEach(el=>el.insertAdjacentHTML("afterbegin",icon(el.dataset.icon)));
$("#find").insertAdjacentHTML("afterbegin",icon("search"));
$("#close").innerHTML=icon("cross",20);$("#close").onclick=()=>$("#popup").close();
let timer;
function notify(msg){clearTimeout(timer);$("#toast").textContent=msg;$("#toast").className="show";timer=setTimeout(()=>$("#toast").className="",3200)}
function modal(title,html){$("#modal-title").textContent=title;$("#modal-body").innerHTML=html;$("#popup").showModal()}
const exercise=app.exercise;
const paired=!!rows[0]?.paired;
const dated=paired&&rows[0].data_kind==="synthetic";
if(paired){
 $("#add").hidden=true;
 $("#archived").hidden=true;
 $("#info").textContent="普通研究 · 模拟持仓";
}
if(app.switch){
 const link=$("#switch-view");
 link.hidden=false;
 link.href=app.switch;
 link.textContent=exercise?"真实报价估值 ↗":"← 连续模拟";
}
const scope=(exercise?"example-session-v1-":app.token?"observation-v1-":"prajna-board-demo-v1-")+(location.hash==="#ten"?"ten":"single");
let state=Object.fromEntries(rows.slice(0,location.hash==="#ten"?10:1).map(r=>[r.id,"active"]));
let frozen={},selected=rows[0]?.id,filter="all",tab="hold",period=0,isArchive=false,live=app.recorded||{},busy=false;
if(app.recorded)$("#refresh").hidden=true;
if(exercise)state={...exercise.selection};
else if(paired)state={s01:"active"};
else try{
 const prev=JSON.parse(localStorage.getItem(scope));
 if(prev?.state&&Object.keys(prev.state).every(k=>rows.some(r=>r.id===k)&&["active","paused","archived"].includes(prev.state[k]))){
   state=prev.state; frozen=prev.frozen||{};
 }
}catch{}
async function persistExercise(next){
 if(busy)return false;
 busy=true;
 try{
   const response=await fetch("/manage-example",{method:"POST",
     headers:{"Content-Type":"application/json","X-Board":exercise.token},
     body:JSON.stringify({head:exercise.head,selection:next})});
   if(!response.ok)throw Error("stale");
   exercise.head=(await response.json()).head;
   state=next;
   exercise.selection=next;
   return true;
 }catch{notify("名单未确认，请重新打开看板核对");return false}
 finally{busy=false}
}
function save(){
 if(exercise)return;
 try{localStorage.setItem(scope,JSON.stringify({state,frozen}))}
 catch{$("#persist").textContent=" · 浏览器禁止存储，本次管理仅在当前页面有效"}
}
const phase=()=>$("#phase").value;
const short=d=>d?.slice(5).replace("-","/")||"—";
function project(r){
 if(exercise){
   try{return sessionView(r,r.marks||exercise.quotes)}
   catch{return {...r,error:"未完成当日核对",stale:true}}
 }
 if(app.token||app.recorded){
   if(live.retry)return {...r,error:"日线正在更新，稍后自动复核",stale:true};
   if(live.invalid)return {...r,error:"归档来源失效，请核对版本后重开",stale:true};
   if(state[r.id]!=="active")return frozenRows[r.id]||{...r,error:"估值已暂停"};
   if(!live.quotes)return {...r,error:busy?"正在获取行情":"等待报价",stale:true};
   try{return paired?{...r,...pairedView(live)}:observed(r,live)}catch{return {...r,error:"无法估值",stale:true}}
 }
 const stage=state[r.id]==="active"?phase():frozen[r.id]||"close";
 const quotes={...app.snapshots};
 if(stage==="partial" && quotes["512100"])quotes["512100"]={...quotes["512100"],status:"stale",at:"2026-12-25T13:46:00+08:00"};
 const intra=stage==="intraday"||stage==="partial";
 const view=stage==="prior"?{...r,curve:r.curve?.slice(0,-1),pending:[]}:r;
 try{return {...measure(view,intra?"intraday":"close",quotes),stage,intra}}
 catch{return {id:r.id,name:r.name,error:"该行数据不完整",stale:true}}
}
const isRun=r=>state[r.id]==="active"&&!r.error;
const waiting=r=>isRun(r)&&!r.interrupted&&r.pending?.length;
const lag=r=>state[r.id]==="active"&&r.stale;
const filters={all:["全部",()=>true],attention:["待处理",r=>waiting(r)||lag(r)],active:["运行中",isRun],pending:["待调仓",waiting],late:["数据滞后",lag],paused:["已暂停",r=>state[r.id]==="paused"]};
function status(r){
 if(state[r.id]==="archived")return '<span class="badge dim">已归档</span>';
 if(state[r.id]==="paused")return '<span class="badge dim">已暂停</span>';
 if(r.blocked)return '<span class="badge warn">待核对</span>';
 if(r.paired&&r.waiting&&!r.stale)return '<span class="badge warn">日线待更新</span>';
 if(r.interrupted)return '<span class="badge dim">等待接续</span>';
 if(r.error||r.stale)return '<span class="badge warn">'+(r.error?"异常":r.missing?.length?"缺价":r.offline?"断线 · 旧价":r.mismatch?"收盘待核":r.observed&&r.profit==null?"昨收待核":"数据滞后")+'</span>';
 if(r.closed)return '<span class="badge">休市 · 已核</span>';
 return '<span class="badge">运行中</span>';
}
function setFilter(f){isArchive=false;filter=f;$("#query").value="";render()}
function metrics(list){
 const cards=[["active","play","#038c79","#e4f6f1"],["pending","signal","#4f71da","#ebf0ff"],["late","delay","#c68014","#fff3da"],["paused","pause","#70819a","#eef2f7"]];
 $("#metrics").innerHTML=cards.map(([key,path,c,bg])=>'<button class="metric" data-filter="'+key+'"><span class="ico" style="color:'+c+';background:'+bg+'">'+icon(path,24)+'</span><span><span class="muted">'+filters[key][0]+'</span><span class="num">'+list.filter(filters[key][1]).length+'</span></span><span class="tail">'+icon("arrow")+'</span></button>').join("");
}
function rowHTML(r){
 const selectedRow=selected===r.id;
 const label=r.error?'<td colspan="8" class="amber">'+esc(r.error)+'</td>':
 '<td data-label="单位净值">'+fmt(r.value==null?null:r.value/r.initial,4)+'</td><td data-label="'+(r.paired||r.observed||exercise?short(r.day)+" 盈亏":"今日盈亏")+'" class="'+hue(r.profit)+'"><div class="today">'+signed(r.profit)+' <small>'+pct(r.today)+'</small></div></td>'+
 '<td data-label="跟踪收益" class="'+hue(r.last?.tracking)+'">'+pct(r.last?.tracking)+'</td><td data-label="同期回测" class="'+hue(r.last?.backtest)+'">'+pct(r.last?.backtest)+'</td>'+
 '<td data-label="偏差 (百分点)" class="'+hue(r.gap)+'">'+(r.last?signed(r.gap,3):"待对比")+'</td>'+
 '<td data-label="调仓提示" class="'+(waiting(r)?"amber":"")+'">'+(state[r.id]!=="active"?"已冻结":r.blocked?"持仓待核":waiting(r)?r.pending.length+" 项待调仓":r.observed?"仅估值":r.intra?"等待收盘":"无需调仓")+'</td>'+
 '<td data-label="行情时间">'+(r.at?esc(r.at.slice(5,16).replace("T"," ").replace("-","/")):"—")+'</td><td class="accent">'+icon(selectedRow?"down":"arrow")+'</td>';
 return '<tr data-id="'+r.id+'" class="'+(selectedRow?"selected":"")+'"><td><button class="name" aria-expanded="'+selectedRow+'">'+esc(r.name)+'</button></td><td>'+status(r)+'</td>'+label+'</tr>';
}
function render(){
 const allRows=rows.filter(r=>state[r.id]).map(project);
 const active=allRows.filter(r=>state[r.id]!=="archived"), archived=allRows.filter(r=>state[r.id]==="archived");
 $("#arc-count").textContent=archived.length||"";
 $("#active").classList.toggle("on",!isArchive);$("#archived").classList.toggle("on",isArchive);
 $("#heading").textContent=isArchive?"已归档策略":"策略总览";
 const latest=rows.find(r=>r.curve)?.curve;
 const date=latest?.at(phase()==="prior"?-2:-1)?.date;
 const observation=phase()==="intraday"||phase()==="partial";
 $("#clock").innerHTML=icon("delay")+'<span>合成回放 · '+esc(date)+(observation?' 14:30 估值':' 15:00 收盘')+'</span>';
 if(exercise){
   $("#phase").hidden=true;
   $("#info").textContent="合成连续模拟";
   $("#notice").textContent="合成演练 · 两账独立保存 · 发布模拟行情才会推进 · 刷新不交易";
   $("#clock").innerHTML=icon("delay")+"合成 · "+esc(exercise.day)+(exercise.intraday?" 14:30 估值":" 15:00 已结算");
   const button=$("#publish");
   button.hidden=false;
   button.disabled=!exercise.next||busy;
   button.textContent=exercise.next?"模拟发布 "+short(exercise.next.slice(0,10))+(exercise.intraday?" 收盘":" 盘中"):"本轮已结束";
 }
 if(app.token){
   const day=short(live.day);
   const label=live.weekend_closes?.length?"休市 · "+day+" 收盘":"腾讯报价 · "+(live.day||"等待更新");
   $("#clock").innerHTML=icon("delay")+esc(label)+" · 模拟持仓";

   $("#info").textContent="估值样例";
   $("#phase").hidden=true;
   $("#notice").textContent="仅供估值 · 示例份额不代表成交 · 页面可见时每 30 秒刷新";
 }
 if(paired){
   $("#info").textContent="模拟持仓 · 价格口径";
   $("#notice").textContent="普通研究回放 · 腾讯报价只估值 · BaoStock 日线核对后自动续账 · 非正式前向账户";
   if(dated){
     $("#phase").hidden=true;
     $("#info").textContent="合成回放 · 月度调仓";
     $("#notice").textContent="合成行情与持仓 · 每月首个交易日收盘决策 · 下一交易日开盘模拟成交 · 无真实下单";
     $("#clock").textContent=live.day?live.day+(live.pair?.opening?" 14:30 盘中估值":" 已结算"):"读取样例";
     $("#data").textContent="样例来源";
   }
   if(live.pair?.blocked)$("#clock").textContent="估值暂停 · 最近结算 "+live.pair.curve.at(-1).date;
   if(live.pair&&!live.pair.waiting&&!live.weekend_closes.length)
     $("#clock").textContent="已结算 · "+live.day+" 收盘 · 模拟持仓";
 }
 if(exercise||app.token||app.recorded){
   const visible=isArchive?archived:active;
   const dates=new Set(visible.map(r=>r.day).filter(Boolean));
   const title=dates.size===1?short([...dates][0]):"估值日";
   $('[data-sort="today"]').textContent=title+" 盈亏 / 涨跌幅 ↕";
   $('#sort option[value="today"]').textContent=title+" 收益从高到低";
 }
 metrics(active);
 $("#filters").innerHTML=isArchive?"历史记录 · 保留归档时的回放进度":Object.entries(filters).map(([k,[label,test]])=>'<button data-filter="'+k+'" class="'+(k===filter?"chosen":"")+'">'+label+(k==="all"?" "+active.length:"")+'</button>').join("");
 const search=$("#query").value.toLowerCase().trim();
 const list=order((isArchive?archived:active).filter(r=>(isArchive||filters[filter][1](r))&&r.name.toLowerCase().includes(search)),$("#sort").value);
 if(!list.some(r=>r.id===selected))selected=list[0]?.id;
 $("#rows").innerHTML=list.map(rowHTML).join("")||'<tr><td colspan="10"><div class="empty">'+(isArchive?"暂无符合条件的归档记录":"没有符合条件的策略")+'</div></td></tr>';
 all("[data-filter]").forEach(el=>el.onclick=()=>setFilter(el.dataset.filter));
 all("#rows [data-id]").forEach(el=>el.onclick=()=>{
   selected=el.dataset.id;period=0;tab="hold";render();
   if(list.length>3||innerWidth<700)$("#detail").scrollIntoView({behavior:"smooth",block:"start"});
 });
 detail(list.find(r=>r.id===selected));
}
function observationCard(r){
 const q=r.quotes||live.quotes||{};
 const rows=holdings(r).map(({s,n})=>{
   const tick=q[s], today=tick?.at?.slice(0,10)===r.day && tick.price>0 && tick.status!=="missing";
   const previous=r.point.closes[s];
   const change=today&&previous>0?n*(tick.price-previous):null;
   return '<tr><td>'+esc(names[s]||s)+'</td><td>'+fmt(previous,3)+'</td><td>'+fmt(tick?.price,3)+'</td><td class="'+hue(change)+'">'+signed(change)+'</td><td>'+esc(tick?.at?.slice(5,16).replace("T"," ")||"缺价")+'</td></tr>';
 }).join("");
 return '<div class="between"><h2>持仓估值</h2><small>腾讯快照 · 仅估值</small></div>'+
 '<div class="legend"><div><small>'+short(r.day)+' 盈亏 (元)</small><b class="'+hue(r.profit)+'">'+signed(r.profit)+'</b></div><div><small>当日涨跌幅</small><b class="'+hue(r.today)+'">'+pct(r.today)+'</b></div><div><small>同期回测</small><b>待对比</b></div></div>'+
 '<div class="scroll"><table><thead><tr><th>样例持仓</th><th>昨收</th><th>最新价</th><th>当日盈亏</th><th>报价时间</th></tr></thead><tbody>'+rows+'</tbody></table></div>'+
 '<div class="footnote">前收日 '+esc(r.prior||"待核")+' · '+(r.prior?"按同一份额与现金核算":"缺少相邻交易日，暂停计算当日收益")+'。无共同结算日，不生成模拟成交或回测曲线。</div>';
}
function draw(r){
 const container=$("#plot");if(!container)return;
 const points=period?r.series.slice(-period):r.series;
 if(!points.length){container.innerHTML='<div class="empty">暂无共同结算日，待对比</div>';return}
 const W=container.clientWidth,H=container.clientHeight,L=47,R=12,T=15,B=28;
 const values=points.flatMap(p=>[p.tracking,p.backtest]);
 const step=Math.max(.1,Math.ceil((Math.max(...values,0)-Math.min(...values,0))*2)/10);
 const lo=Math.floor(Math.min(...values,0)/step)*step, hi=Math.max(lo+step,Math.ceil(Math.max(...values,0)/step)*step);
 const x=i=>L+(W-L-R)*i/Math.max(points.length-1,1),y=v=>T+(hi-v)*(H-T-B)/(hi-lo);
 let svg='<svg role="img" aria-label="模拟跟踪与同策略同期回测累计收益率曲线" viewBox="0 0 '+W+' '+H+'"><defs><linearGradient id="area" x2="0" y2="1"><stop stop-color="#12a88d" stop-opacity=".16"/><stop offset="1" stop-color="#12a88d" stop-opacity=".01"/></linearGradient></defs>';
 const label=(x,y,text,anchor)=>'<text x="'+x+'" y="'+y+'" text-anchor="'+anchor+'" fill="#738599" font-size="11">'+text+'</text>';
 for(let n=lo;n<=hi+.00001;n+=step){
   svg+='<path d="M'+L+' '+y(n)+' H'+(W-R)+'" stroke="'+(Math.abs(n)<.0001?"#c5d2dc":"#e4ebf1")+'" stroke-dasharray="3 4"/>'+label(L-8,y(n)+4,(Math.abs(n)<.0001?0:n).toFixed(1)+"%","end");
 }
 const ticks=Math.min(points.length,W>490?7:4);
 for(let i=0;i<ticks;i++){let j=Math.round(i*(points.length-1)/Math.max(ticks-1,1));svg+=label(x(j),H-4,short(points[j].date),i===ticks-1?"end":i?"middle":"start")}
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
   tip.innerHTML=esc(p.date)+"<br>模拟跟踪　"+pct(p.tracking)+"<br>同期回测　"+pct(p.backtest)+"<br>偏差　"+signed(p.gap,3)+" 个百分点";tip.hidden=false;
   tip.style.left=Math.min(Math.max(0,x(index)+(x(index)>W/2?-tip.offsetWidth-10:10)),W-tip.offsetWidth)+"px";
 };
 container.onpointerleave=()=>{tip.hidden=true;$("#cursor").removeAttribute("d")};
}
function holdings(r){
 const p=r.point;
 return Object.keys(r.weights).filter(s=>s!=="CASH"&&(p.positions[s]||r.weights[s])).map(s=>{
   const n=p.positions[s]||0, price=r.prices[s],cost=p.costs[s], value=price==null?null:price*n;
   return {s,n,price,cost,value,profit:value==null?null:value-cost*n,actual:r.value&&value!=null?100*value/r.value:null,target:100*r.weights[s]};
 }).sort((a,b)=>b.target-a.target);
}
function records(r){
 const views=[["hold","持仓明细"],["signal","调仓信号"],["pending","待执行 "+r.pending.length],["trade","成交与费用"],["gap","偏差分析"]];
 const paid=r.trades.reduce((a,t)=>a+t.fee,0);
 const table=(titles,lines,empty)=>'<div class="scroll"><table><thead><tr>'+titles.map(t=>'<th>'+t+'</th>').join("")+'</tr></thead><tbody>'+lines.map(line=>'<tr>'+line.map(t=>'<td>'+t+'</td>').join("")+'</tr>').join("")+'</tbody></table>'+(lines.length?"":'<div class="empty">'+empty+'</div>')+'</div>';
 let html="";
 const code=s=>esc(names[s]||"ETF")+" · "+esc(s);
 if(tab==="hold")html=table(["持仓标的","持有份额","成本价","估值价","市值 (元)","持仓盈亏 (元)","实际权重","目标权重"],
   holdings(r).map(h=>[code(h.s),fmt(h.n,0),fmt(h.cost,4),fmt(h.price,3),fmt(h.value),'<span class="'+hue(h.profit)+'">'+signed(h.profit)+'</span>',h.actual==null?"—":fmt(h.actual)+"%",fmt(h.target)+"%"]),"暂无持仓");
 if(tab==="signal")html=table(["信号日期","策略规则","调仓原因"],r.signals.slice().reverse().map(t=>[esc(t.date),r.frequency==="monthly"?"月度":"偏离带宽",esc(t.text)]),"暂无信号");
 if(tab==="pending")html=table(["标的","方向","预估份额","执行状态"],r.pending.map(t=>[code(t.symbol),esc(t.side),fmt(t.quantity,0),"等待下一次开盘撮合"]),"暂无待执行订单");
 if(tab==="trade")html=table(["成交日期","标的","方向","成交份额","成交价","成交金额 (元)","佣金 (元)"],r.trades.slice().reverse().map(t=>[esc(t.date),code(t.symbol),esc(t.side),fmt(t.quantity,0),fmt(t.price,5),fmt(t.quantity*t.price),fmt(t.fee)]),"尚无成交");
 if(tab==="gap"){
   const cmp=r.backtest_trades.filter(t=>t.date<=r.last?.date);
   const legs=new Map();
   for(const [side,items] of [["a",r.trades.filter(t=>t.date<=r.last?.date)],["b",cmp]])for(const trade of items){
     const key=[trade.date,trade.symbol,trade.side].join("|");
     if(!legs.has(key))legs.set(key,{});legs.get(key)[side]=trade;
   }
   html='<p class="footnote">'+esc(r.reason)+' 当日比较只取两账均已结算的数据，偏差为跟踪减同期回测。</p>'+table(["日期","标的","方向","跟踪份额 / 价格","回测份额 / 价格","佣金差额 (元)"],[...legs.values()].filter(({a,b})=>a?.price!==b?.price||a?.quantity!==b?.quantity||a?.fee!==b?.fee).map(({a,b})=>[esc((a||b).date),code((a||b).symbol),esc((a||b).side),a?fmt(a.quantity,0)+" / "+fmt(a.price,5):"未成交",b?fmt(b.quantity,0)+" / "+fmt(b.price,5):"未成交",signed((a?.fee||0)-(b?.fee||0))]),"共同区间内暂无成交差异");
 }
 $("#records-view").innerHTML='<div class="between"><div class="tabs">'+views.map(([key,name])=>'<button data-tab="'+key+'" class="'+(key===tab?"on":"")+'">'+name+'</button>').join("")+'</div><span class="muted">'+(r.observed?'仅估值 · 未产生费用':'跟踪累计佣金 ¥'+fmt(paid))+'</span></div>'+html;
 all("[data-tab]").forEach(el=>el.onclick=()=>{tab=el.dataset.tab;records(r)});
}
let current;
function priceStatus(r){
 if(dated)return r.intra?"按已记录的开盘份额及现金估值。双曲线保留上一共同结算日。":
   waiting(r)?"已发出月调信号，等待下一交易日开盘。":"按共同结算日计算，点击成交与费用可查模拟成交。";
 if(r.blocked)return esc(r.blocked)+"。两账保留最近共同结算日。";
 if(r.mismatch)return "腾讯与已入库收盘有差异，按日线结算。请查看数据来源。";
 if(r.intra)return (r.profit==null?"前收或报价待核。":"按最近结算份额和现金估值。")+"BaoStock 日线待更新，双曲线不变。";
 return short(r.curve[0].date)+" 起始样例份额 · 日线已核对 · 月内无新增交易。";
}
function detail(r){
 current=r;
 const el=$("#detail");if(!r){el.innerHTML="";return}
 const h='<div class="between focus-title"><div class="row"><h2>'+esc(r.name)+'</h2>'+status(r)+'<small>'+(r.frequency==="band"?"带宽再平衡":"月度调仓")+' · 模拟跟踪</small></div><div class="row">'+(dated?'<small>合成模拟成交 · 无真实交易</small>':paired?'<small>已持有样例 · 无实际交易</small>':isArchive?'<small>仅查看历史</small>':'<button class="btn" id="pause">'+(state[r.id]==="active"?icon("pause")+"暂停":icon("play")+"恢复")+'</button><button id="archive" class="plain">'+icon("archive")+'归档</button>')+'</div></div>';
 if(r.error)el.innerHTML=h+'<div class="empty panel">'+esc(r.error)+'，其他策略仍可用。</div>';
 else {
 const weights=holdings(r);
 const mode=r.observed?"样例估值":r.intra?"盘中估值":"已结算";
 el.innerHTML=h+'<div class="grid"><section class="panel chart"><div class="between"><h2>累计收益对比</h2><div class="switch"><button data-period="5">近 5 日</button><button data-period="20">近 20 日</button><button data-period="0">全部</button></div></div>'+
 '<div class="legend"><div><small><i class="line"></i>模拟跟踪</small><b>'+pct(r.last?.tracking)+'</b></div><div><small><i class="line alt"></i>同期回测</small><b>'+pct(r.last?.backtest)+'</b></div><div><small>跟踪偏差</small><b class="'+hue(r.gap)+'">'+(r.last?signed(r.gap,3)+' <span>个百分点</span>':"待对比")+'</b></div></div>'+
 '<div id="plot" class="plot"></div><div class="between footnote"><span>共同结算至 '+esc(r.last?.date||"待确认")+(r.paired&&r.series.every(p=>Math.abs(p.gap)<1e-9)?' · 两条曲线重合':' · 相同起点与成本')+'</span><button class="accent" id="why">查看偏差 '+icon("arrow",13)+'</button></div></section>'+
 '<section class="panel weights"><div class="between"><h2>持仓与目标</h2><div class="hint"><span class="dot accent"></span>实际　<i class="needle"></i>目标</div></div>'+
 '<div class="items">'+weights.map(w=>'<div class="weight"><div><strong>'+esc(names[w.s]||"ETF")+'</strong><small>'+esc(w.s)+'</small></div><div class="track"><span style="width:'+Math.min(100,(w.actual||0)*2) +'%"></span><i style="left:'+Math.min(100,w.target*2)+'%"></i></div><div class="pair">'+(w.actual==null?"—":fmt(w.actual,1)+"%")+' <span>/ '+fmt(w.target,1)+'%</span></div></div>').join("")+'</div>'+
 '<div class="between total"><div><small>'+mode+'总资产 (元)</small><br><b>'+fmt(r.value)+'</b></div><div style="text-align:right"><small>可用现金 (元)</small><br><b>'+fmt(r.point.cash)+'</b></div></div>'+
 '<div class="footnote">'+(r.missing.length?"缺少 "+esc(r.missing.join("、"))+" 报价，无法估值":r.paired?priceStatus(r):r.observed?(r.stale?"估值使用旧价或缺少昨收，请核对报价时间与前收日。":r.closed?"休市 · 已与 "+short(r.day)+" 归档收盘核对。":"30 秒更新，仅用于估值。"):r.stale?"512100 报价滞后，估值沿用 "+esc(r.at?.slice(11,16))+" 的价格":r.interrupted?"中间有未跟踪时段。下次发布将接续，暂停期间不补订单。":exercise&&r.intra?"按已记录的开盘持仓估值。回测停在上一共同结算日。":r.intra?"回放报价只用于估值，不影响调仓和已结算收益。":waiting(r)?"已产生调仓信号，次日开盘前不计成交。":"按月度规则检查，当前无待执行订单。")+'</div></section></div>'+
 '<section class="panel records" id="records-view"></section>';
 all("[data-period]").forEach(b=>{b.classList.toggle("chosen",Number(b.dataset.period)===period);b.onclick=()=>{period=Number(b.dataset.period);detail(r)}});
 $("#why").onclick=()=>{tab="gap";records(r);$("#records-view").scrollIntoView({behavior:"smooth"})};
 if(r.observed)$(".chart").innerHTML=observationCard(r);
 draw(r);records(r);
 }
 if(!isArchive&&!paired){
   $("#pause").onclick=async()=>{
     const pausing=state[r.id]==="active";
     const next=manage(state,r.id,pausing?"pause":"resume");
     if(exercise&&!await persistExercise(next))return;
     if(pausing){frozen[r.id]=phase();frozenRows[r.id]={...r,quotes:live.quotes}}else{delete frozen[r.id];delete frozenRows[r.id]}
     state=next;filter="all";save();render();
     if(!pausing&&app.token)update();
     notify(pausing?"已冻结该行估值，其他策略继续更新":"已恢复跟踪，未补做暂停期间交易");
   };
   $("#archive").onclick=()=>{
     modal("归档策略",'<p>归档后「'+esc(r.name)+'」停止刷新，'+(app.token?"本次页面保留估值，重开后仅保留归档状态。":"可在已归档中查看原记录。")+'其他策略不受影响。</p><button class="btn primary" id="confirm">确认归档</button>');
     $("#confirm").onclick=async()=>{
       if(exercise&&!await persistExercise(manage(state,r.id,"archive")))return;
       frozen[r.id]??=phase();frozenRows[r.id]??={...project(r),quotes:live.quotes};state=manage(state,r.id,"archive");save();$("#popup").close();render();notify("已归档，停止刷新")};
   };
 }
}
window.addEventListener("resize",()=>{if(current&&!current.error)draw(current)});
$("#add").onclick=()=>{
 const available=rows.filter(r=>!state[r.id]);
 if(!available.length){modal("添加策略","<p>样例目录已全部加入或归档。</p>");return}
 modal("添加策略",'<p>选择独立样例策略。加入不会产生新交易。</p><label class="pick"><input type="checkbox" id="all">全选剩余 '+available.length+' 项</label>'+available.map(r=>'<label class="pick"><input type="checkbox" value="'+r.id+'" class="option">'+esc(r.name)+'<small>'+(r.frequency==="band"?"带宽":"月度")+' · 独立资金</small></label>').join("")+'<button class="btn primary" id="confirm">加入跟踪</button>');
 $("#all").onchange=e=>all(".option").forEach(x=>x.checked=e.target.checked);
 $("#confirm").onclick=async()=>{
   const picks=all(".option:checked");if(!picks.length){$("#confirm").textContent="请先选择策略";return}
   const next={...state};
   picks.forEach(x=>next[x.value]="active");
   if(exercise&&!await persistExercise(next))return;
   state=next;save();$("#popup").close();isArchive=false;setFilter("all");if(app.token)update();notify("已添加 "+picks.length+" 个样例策略");
 };
};
$("#query").oninput=render;$("#sort").onchange=render;
all("[data-sort]").forEach(b=>b.onclick=()=>{$("#sort").value=b.dataset.sort;render()});
$("#active").onclick=()=>setFilter("all");$("#archived").onclick=()=>{isArchive=true;$("#query").value="";render()};
$("#phase").onchange=()=>{tab="hold";render()};
function info(){
 const a=app.archive;
 const quoteRows=Object.entries(live.quotes||{}).map(([s,q])=>'<tr><td>'+esc(s)+'</td><td>'+fmt(q.price,3)+'</td><td>'+esc(q.at?.slice(0,19).replace("T"," ")||"—")+'</td><td>'+(live.weekend_closes?.includes(s)?"已核收盘":live.cached?.includes(s)?"断线 · 旧价":({ok:"正常",missing:"缺价",stale:"滞后"}[q.status]||"待核"))+'</td></tr>').join("");
 if(live.invalid){
   modal("来源失效","<p>本次归档或连接未通过核验。已清空估值，需核对原版本并重新打开看板。</p>");
   return;
 }
 if(app.token||app.recorded){
   if(dated){
     modal("合成跨月样例","<p>两账均以 100 万元现金起步。11 月 23 日收盘生成建仓信号，11 月 24 日开盘模拟建仓。沿用基本盘固定配置，佣金 1 bp，滑点 2 bp。11 月 30 日只结算。月调信号只在新月首个交易日收盘生成。</p><p>开盘阶段只读取前收、当日开盘和停牌状态。盘中估值不追加回测，收盘核对后才比较。数据来自内置带日期样例，无实际行情或交易。</p>");
     return;
   }
   const purpose=paired?"两账采用相同的固定月调规则、起点和费用。已有份额按普通研究日线回放，盘中只更新这份持仓的估值。起始日 ":"腾讯行情用于独立估值。每个策略按 ";
   modal("数据来源与范围",'<p>'+purpose+esc(live.anchor||"已核日期")+' 的未复权收盘和 100 万元初始金额预设整手份额与剩余现金。持仓成本为样例起点计价，未模拟实际成交与费用。</p><p>当日盈亏使用相邻交易日真实收盘，不用供应商除息参考价。缺价不填零，断线保留原报价时间。日线和实时价不会改写策略或交易。</p><p class="state">'+(live.differences?.length?"腾讯与日线收盘价不一致 · "+live.differences.join("、"):Object.keys(live.settled||{}).length?"已取得该交易日日线，未核开盘与份额事件。":"当日完整日线待发布")+'</p>'+(quoteRows?'<div class="scroll"><table><thead><tr><th>标的</th><th>价格</th><th>报价时间</th><th>状态</th></tr></thead><tbody>'+quoteRows+'</tbody></table></div>':''));
   return;
 }
 if(exercise){
   modal("合成连续模拟","<p>模拟行情和两套账独立于真实版本。按月度或带宽规则，以相同的 100 万元、100 份一手、佣金 1 bp、滑点 2 bp 运行。11 月 3 日模拟成交延迟用于核对偏差。</p><p>模拟发布用于演练 Data 的新时点。盘中读取开盘成交和估值，收盘后两条曲线延至同一日。重复刷新仅读取已记账结果。暂停期间不补订单，恢复后持仓按原份额重新估值。</p>");
   return;
 }
 modal("数据来源与范围",'<p>本页是带日期的合成回放。主策略按基本盘的原 12 只标的和 5 个非零目标权重演练，每个账户从 100 万元现金起步。其他行用于验证多策略管理。</p><p>模拟跟踪与同期回测分别执行同一策略，佣金 1 bp，滑点 2 bp。仅比较共同结算日的累计收益，不使用验证留出或基准替代。回放无外部资金流。</p>'+
 '<p class="state">'+(app.token?"腾讯快照独立观察。页面可见时每 30 秒更新，不与合成持仓计价混用。":"离线回放只重新估值。切换上方场景可比较前日、盘中、收盘及单标的延迟。不会联网或下单。")+'</p>'+
 (a?'<p>独立真实日线核对 · '+esc(a.range)+'，'+esc(a.rows)+' 条日线和 '+esc(a.rows)+' 条状态。普通研究范围，仅核覆盖，不计入样例交易。</p>':'')+
 (quoteRows?'<div class="scroll"><table><thead><tr><th>腾讯报价</th><th>最新价</th><th>行情时间</th><th>状态</th></tr></thead><tbody>'+quoteRows+'</tbody></table></div>':''));
}
$("#data").onclick=info;$("#info").onclick=info;
async function update(manual=false){
 if(live.invalid){if(manual)notify("归档来源失效，需核对后重新打开");return}
 if(busy||(!manual&&document.hidden))return;
 const ids=rows.filter(r=>state[r.id]==="active"&&!r.error).map(r=>r.id);
 if(!ids.length){if(manual)notify("没有运行中的策略");return}
 busy=true;$("#refresh").disabled=true;
 try{
   if(app.token){
     const res=await fetch("/quotes",{method:"POST",headers:{"Content-Type":"application/json","X-Board":app.token},body:JSON.stringify(ids)});
     if(res.status===409 || res.status===403 || res.status===503){
       const retry=res.status===503;
       live=retry?{retry:true}:{invalid:true};
       for(const id of Object.keys(frozenRows))delete frozenRows[id];
       $("#popup").close();
       $("#modal-body").replaceChildren();
       $("#data").textContent=retry?"日线更新中":"来源失效";
       render();
       notify(retry?"日线已变更，下次刷新自动复核":"来源核验失败，已清除全部估值");
       return;
     }
     if(!res.ok)throw Error("quotes");
     live=await res.json();
     if(paired&&!live.pair)throw Error("missing paired ledger");
     const ticks=Object.entries(live.quotes);
     $("#data").textContent=ticks.some(([,q])=>q.status==="missing")?"腾讯报价有缺口":
       live.cached?.length?"报价断线":live.differences?.length?"收盘待核":
       ticks.some(([s,q])=>q.status==="stale"&&!live.weekend_closes?.includes(s))?"腾讯报价滞后":
       live.weekend_closes?.length?"已核收盘":"腾讯报价";
   }
   if(manual||!document.hidden)render();
   if(manual)notify(paired?(live.pair.waiting?"保留上次结算，等待日线核对":"已读取两账，未重复交易"):app.token?"已按腾讯报价重新估值，未触发交易":"已按回放时点重新估值，未触发交易");
 }catch{
   live.weekend_closes=[];
   live.cached=Object.keys(live.quotes||{});
   Object.values(live.quotes||{}).forEach(q=>{if(q.price!=null)q.status="stale"});
   $("#data").textContent="报价断线";render();if(manual)notify("报价未更新，保留原时间");
 }finally{busy=false;$("#refresh").disabled=false}
}
$("#refresh").onclick=()=>update(true);
if(exercise)$("#publish").onclick=async()=>{
 if(busy||!exercise.next)return;
 const active=rows.filter(r=>state[r.id]==="active").map(r=>r.id);
 if(!active.length){notify("没有运行中的策略");return}
 busy=true;
 const controls=all("#publish,#pause,#archive,#add,#refresh");
 controls.forEach(b=>b.disabled=true);
 try{
   const response=await fetch("/publish-example",{method:"POST",
     headers:{"Content-Type":"application/json","X-Board":exercise.token},
     body:JSON.stringify({stage:exercise.stage,active})});
   if(!response.ok)throw Error("publication");
   const {rows:updated,...next}=await response.json();
   rows.splice(0,rows.length,...updated);
   Object.assign(exercise,next);
   state={...next.selection};
   const failed=updated.filter(r=>active.includes(r.id)&&r.error).length;
   notify(failed?failed+" 个策略未完成核对，请查看异常行":exercise.intraday?"已记录模拟开盘，曲线保留上次结算":"模拟日线已发布，已核对两账");
 }catch{notify("模拟发布未确认，可重新打开核对原账")}
 finally{busy=false;controls.forEach(b=>b.disabled=false);render()}
};
if(app.token){
 document.addEventListener("visibilitychange",()=>{if(!document.hidden)update()});
 setInterval(update,30000);update();
}
render();
})();
