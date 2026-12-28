const {test}=require('node:test'), assert=require('node:assert/strict')
const {measure,compare,mark,order,manage}=require('../src/prajna_core/shadow/board/model.js')
const p={date:'2026-12-24',tracking:105,backtest:104,cash:5,positions:{A:2},closes:{A:50},costs:{A:45}}
const q={...p,date:'2026-12-25',tracking:109,backtest:110,closes:{A:52}}
const r={id:'s01',initial:100,curve:[p,q],weights:{A:1},pending:[],trades:[]}
test('difference on shared settled dates only, no zero without comparison',()=>{
 assert.equal(compare(r.curve,100).at(-1).gap.toFixed(2),'-1.00')
 assert.equal(compare([p,{...q,backtest:null}],100).at(-1).date,p.date)
 assert.deepEqual(compare([{...p,tracking:null}],100),[])
})
test('partial quotes never become zero, intraday never enters comparison',()=>{
 const raw=JSON.stringify(r)
 assert.equal(mark(p,{}).value,null)
 let m=measure(r,'intraday',{A:{price:51,at:'2026-12-25T14:30:00',status:'ok'}})
 assert.equal(m.value,107);assert.equal(m.profit,2);assert.equal(m.last.date,p.date)
 assert.equal(measure(r,'close',{}).value,109)
 assert.equal(measure(r,'close',{}).profit,4)
 assert.equal(JSON.stringify(r),raw)
})
test('pause and archive preserve historical state, no ledger mutation',()=>{
 const x={s01:'active',s02:'active'}
 const y=manage(x,'s01','pause');assert.equal(y.s02,'active');assert.equal(x.s01,'active')
 const z=manage(y,'s01','archive');assert.equal(z.s01,'archived')
 assert.equal(manage(z,'s01','resume').s01,'archived')
 assert.equal(manage(y,'s01','resume').s01,'active')
})
test('sort by magnitude, missing last',()=>{
 const rows=[{gap:null},{gap:0.3},{gap:-0.8}]
 assert.deepEqual(order(rows,'gap').map(r=>r.gap),[-0.8,0.3,null])
})
test('live marks use prior close, never mix archived effective date or simulated trades',()=>{
 const {observed}=require('../src/prajna_core/shadow/board/model.js')
 const snap={day:'2026-12-25',prior:'2026-12-24',baseline:{A:50},quotes:{A:{price:51,status:"ok",at:"2026-12-25T14:00:00"}}}
 const one={id:'s01',weights:{A:0.50},initial:100000}, two={id:'s02',weights:{A:0.75},initial:100000}
 const first=observed(one,snap),second=observed(two,snap)
 assert.equal(first.profit,1000); assert.equal(second.profit,1500)
 assert.equal(first.point.cash,50000); assert.equal(first.value,101000)
 snap.quotes.A.price=52;snap.quotes.A.status="stale"
 const changed=observed(one,snap)
 assert.equal(changed.profit,2000);assert.equal(changed.stale,true)
 assert.equal(changed.series.length,0);assert.equal(changed.trades.length,0)
 assert.equal(changed.point.positions.A,first.point.positions.A)
 snap.quotes.A.at="2026-12-24T14:00:00"
 assert.equal(observed(one,snap).profit,null)
})
test('only confirmed weekend marks receive a dated close label and outages stay stale',()=>{
 const {observed}=require('../src/prajna_core/shadow/board/model.js')
 const row={weights:{A:1},initial:10000}
 const snap={day:'2026-12-25',prior:'2026-12-24',baseline:{A:50},quotes:{A:{price:51,status:'stale',at:'2026-12-25T15:00:00'}},weekend_closes:['A']}
 const closed=observed(row,snap)
 assert.equal(closed.closed,true);assert.equal(closed.stale,false);assert.equal(closed.profit,200)
 assert.equal(observed(row,{...snap,weekend_closes:[]}).stale,true)
 assert.equal(observed(row,{...snap,prior:null}).profit,null)
})
test('registered morning fills value current holdings without moving the close comparison',()=>{
 const {sessionView}=require('../src/prajna_core/shadow/board/model.js')
 const prior={date:'2026-12-01',tracking:1000,backtest:999,cash:1000,positions:{A:0},costs:{A:0},closes:{A:5}}
 const row={initial:1000,curve:[prior],trades:[],signals:[],pending:[],opening:{date:'2026-12-02',cash:499,positions:{A:100},costs:{A:5.01},trades:[{fee:1}]}}
 const quote={A:{status:'ok',price:6,at:'2026-12-02T14:30:00'}}
 const view=sessionView(row,quote)
 assert.equal(view.value,1099);assert.equal(view.profit,99);assert.equal(view.trades.length,1)
 assert.equal(view.last.date,'2026-12-01');assert.equal(row.trades.length,0)
 assert.equal(sessionView(row,{}).profit,null)
 assert.equal(sessionView(row,{A:{...quote.A,at:'2026-12-01T14:30:00'}}).profit,null)
})
test('one account values the same lots, appends only sealed common closes and never mixes dates',()=>{
 const {pairedView}=require('../src/prajna_core/shadow/board/model.js')
 const prior={date:'2026-12-24',tracking:1000,backtest:1000}
 const pair={initial:1000,positions:{A:100},cash:500,costs:{A:5},closes:{A:5},curve:[prior],trades:[],signals:[],pending:[],waiting:true}
 const tick={price:5.2,at:'2026-12-25T14:30:00',status:'ok'}
 const snap={day:'2026-12-25',prior:'2026-12-24',pair,quotes:{A:tick}}
 const now=pairedView(snap)
 assert.equal(now.value,1020);assert.equal(now.profit,20);assert.equal(now.last.date,'2026-12-24')
 assert.equal(now.point.positions.A,100);assert.equal(now.point.cash,500)
 tick.price=5.3
 assert.equal(pairedView(snap).profit,30);assert.equal(pair.curve.length,1)
 assert.equal(pairedView({...snap,prior:null}).profit,null)
 pair.curve.push({date:'2026-12-25',tracking:1030,backtest:1030});pair.closes.A=5.3;pair.waiting=false
 const settled=pairedView(snap)
 assert.equal(settled.last.date,'2026-12-25');assert.equal(settled.gap,0);assert.equal(settled.profit,30)
 assert.equal(settled.trades.length,0)
})
test('a blocked close or a new month cannot revalue previously trusted holdings',()=>{
 const {pairedView}=require('../src/prajna_core/shadow/board/model.js')
 const pair={initial:1000,positions:{A:100},cash:500,costs:{A:5},closes:{A:5},curve:[{date:'2026-12-24',tracking:1000,backtest:1000}],trades:[],signals:[],pending:[],waiting:true}
 for(const day of ['2026-12-25','2027-01-04']){
   const quotes={A:{price:6,at:day+'T14:30:00',status:'ok'}}
   const view=pairedView({pair:{...pair,blocked:day==='2026-12-25'?'异常':null},quotes,day,prior:'2026-12-24'})
   assert.equal(view.value,1000);assert.equal(view.profit,null);assert.equal(view.day,'2026-12-24')
   assert.equal(view.prices.A,5);assert.ok(view.blocked)
 }
})

test('checked sample opening uses filled lots and previous common NAV across a month',()=>{
 const {pairedView}=require('../src/prajna_core/shadow/board/model.js')
 const opening={date:'2026-12-01',cash:349,positions:{A:130},costs:{A:5},trades:[{fee:1}]}
 const pair={data_kind:'synthetic',opening,initial:1000,positions:{A:100},cash:500,costs:{A:5},closes:{A:5},curve:[{date:'2026-11-30',tracking:1000,backtest:1000}],trades:[],signals:[],pending:[],waiting:true}
 const snap={pair,quotes:{A:{price:6,status:'ok',at:'2026-12-01T10:00'}},day:opening.date,prior:'2026-11-30'}
 const r=pairedView(snap)
 assert.equal(r.value,1129);assert.equal(r.profit,129);assert.equal(r.trades.length,1)
 assert.equal(r.last.date,'2026-11-30');assert.equal(r.gap,0)
 assert.equal(pairedView({...snap,pair:{...pair,data_kind:'real'}}).profit,null)
 assert.equal(pairedView({...snap,day:'2026-12-02'}).profit,null)
})
