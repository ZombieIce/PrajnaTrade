"use strict";
// Only aligned, settled series enter the return chart. These isolated accounts
// have no external transfers. A missing value never denotes a zero return.
function compare(curve, initial) {
  return curve.filter(p => Number.isFinite(p.tracking) && Number.isFinite(p.backtest))
    .map(p => ({date:p.date, tracking:100*(p.tracking/initial-1),
      backtest:100*(p.backtest/initial-1), gap:100*(p.tracking-p.backtest)/initial}));
}
function mark(point, quotes) {
  let value=point.cash, stale=false, missing=[], at=null;
  const prices={};
  for (const [code,n] of Object.entries(point.positions)) {
    if (!n) continue;
    const q=quotes[code];
    if (!q || !(q.price>0) || !q.at || q.status==="missing") {missing.push(code); continue;}
    if (q.status!=="ok") stale=true;
    if (!at || q.at<at) at=q.at;
    prices[code]=q.price;
    value+=q.price*n;
  }
  return {value:missing.length?null:value, prices, stale:stale||!!missing.length, missing, at};
}
function measure(row, phase, quotes) {
  if (row.error) return {...row,stale:true};
  const intra=phase==="intraday";
  const curve=intra?row.curve.slice(0,-1):row.curve;
  const point=curve.at(-1);
  if (!point) return {...row,error:"尚无已结算记录",stale:true};
  const day=phase==="intraday"?row.curve.at(-1).date:point.date;
  const before=intra?point.tracking:(curve.at(-2)?.tracking??row.initial);
  const base=intra?mark(point,quotes):{value:point.tracking,prices:point.closes,stale:false,missing:[],at:day+"T15:00:00"};
  const series=compare(curve,row.initial), last=series.at(-1);
  const profit=base.value==null?null:base.value-before;
  return {...row,...base,point,series,last,day,gap:last?.gap,profit,
    today:profit!=null&&before>0?100*profit/before:null,
    pending:intra?[]:(row.pending||[]),trades:row.trades.filter(t=>t.date<=point.date),
    signals:(row.signals||[]).filter(s=>s.date<=point.date)};
}
function order(rows, key) {
  if (key==="default") return rows.slice();
  const score=r=>Number.isFinite(r[key])?(key==="gap"?Math.abs(r[key]):r[key]):-Infinity;
  return rows.slice().sort((a,b)=>score(b)-score(a));
}
function manage(state,id,action) {
  const transitions={pause:{active:'paused'},resume:{paused:'active'},archive:{active:'archived',paused:'archived'}};
  const target=transitions[action]?.[state[id]];
  return target?{...state,[id]:target}:state;
}
// Valuation exercise only. Fixed example lots are defined once by an
// immutable anchor close. No fills, fees or history are inferred from ticks.
function observed(row, snapshot) {
  const {day,prior,baseline,quotes,initial_prices:anchor=baseline}=snapshot;
  const positions={},costs={},values={};
  let cash=row.initial,previous=0,basis=!!prior;
  for(const [s,w] of Object.entries(row.weights)){
    if(s==="CASH"||!w)continue;
    if(!(anchor[s]>0))return {...row,error:"缺少样例起点收盘 · "+s,stale:true};
    positions[s]=Math.floor(row.initial*w/(100*anchor[s]))*100;
    costs[s]=anchor[s];
    cash-=positions[s]*anchor[s];
    if(!(baseline[s]>0))basis=false;
    else previous+=positions[s]*baseline[s];
    if(quotes[s]?.at?.slice(0,10)===day)values[s]=quotes[s];
  }
  previous+=cash;
  const point={cash,positions,costs,closes:baseline,date:prior};
  const m=mark(point,values);
  const held=Object.keys(positions).filter(k=>positions[k]>0);
  const closed=held.length>0&&held.every(k=>snapshot.weekend_closes?.includes(k));
  const offline=held.some(k=>snapshot.cached?.includes(k));
  const mismatch=held.some(k=>snapshot.differences?.includes(k));
  const profit=basis&&m.value!=null?m.value-previous:null;
  return {...row,...m,point,day,observed:true,intra:true,prior,anchor:snapshot.anchor,
    closed,offline,mismatch,stale:(m.stale&&!closed)||!basis||mismatch||offline,profit,today:profit==null?null:100*profit/previous,
    series:[],trades:[],backtest_trades:[],signals:[],pending:[],reason:"独立估值样例没有正式成交和同策略共同结算日。"};
}
// Value the recorded opening. The morning never supplies a close or a decision.
function sessionView(row,quotes){
  const settled=measure(row,"close",{});
  if(row.error||!row.opening)return {...settled,intra:false};
  const point=row.opening;
  const sameDay=Object.fromEntries(Object.entries(quotes).filter(([,q])=>q.at?.slice(0,10)===point.date));
  const value=mark(point,sameDay);
  const previous=settled.point.tracking;
  const profit=value.value==null?null:value.value-previous;
  return {...settled,...value,point,day:point.date,intra:true,profit,
    today:profit!=null&&previous>0?100*profit/previous:null,
    pending:[],trades:[...settled.trades,...point.trades]};
}
// The intraday mark and settled comparison must reference the same starting lots.
function pairedView(snapshot){
  const {day,prior,pair,quotes}=snapshot;
  const last=pair.curve.at(-1);
  const series=compare(pair.curve,pair.initial),comparison=series.at(-1);
  const opening=pair.data_kind==="synthetic" && pair.opening?.date===day && prior===last.date && day>last.date ? pair.opening : null;
  if(opening&&!pair.blocked){
    const aligned=Object.fromEntries(Object.entries(quotes).filter(([,q])=>q.at?.slice(0,10)===day));
    const marked=mark(opening,aligned);
    const profit=marked.value==null?null:marked.value-last.tracking;
    return {...pair,...marked,paired:true,intra:true,day,point:opening,series,last:comparison,gap:comparison?.gap,
      trades:[...pair.trades,...opening.trades],pending:[],profit,today:profit==null?null:100*profit/last.tracking};
  }
  const blocked=pair.blocked||(day.slice(0,7)!==last.date.slice(0,7)?"进入调仓月，持仓待核":null);
  const intra=!blocked&&day>last.date;
  const point={...last,cash:pair.cash,positions:pair.positions,costs:pair.costs,closes:pair.closes};
  const held=Object.keys(pair.positions).filter(s=>pair.positions[s]>0);
  const aligned=Object.fromEntries(Object.entries(quotes).filter(([,q])=>q.at?.slice(0,10)===day));
  const observation=mark(point,aligned);
  const offline=held.some(s=>snapshot.cached?.includes(s));
  const mismatch=held.some(s=>snapshot.differences?.includes(s));
  const closed=!intra && held.every(s=>snapshot.weekend_closes?.includes(s));
  const value=intra?observation.value:last.tracking;
  const before=intra?(prior===last.date?last.tracking:null):pair.curve.at(-2)?.tracking;
  const profit=!blocked&&before!=null&&value!=null?value-before:null;
  return {...pair,paired:true,point,day:blocked?last.date:day,blocked,series,last:comparison,gap:comparison?.gap,intra,
    prices:intra?observation.prices:pair.closes,value,profit,today:profit==null?null:100*profit/before,
    at:intra?observation.at:last.date+"T15:00:00",closed,offline,mismatch,
    missing:intra?observation.missing:[],stale:!!blocked||offline||mismatch||(intra&&(observation.stale||profit==null))};
}
if (typeof module!=="undefined") module.exports={pairedView,sessionView,measure,compare,mark,manage,order,observed};
