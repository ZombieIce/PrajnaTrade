"use strict";
// Only aligned, settled series enter the return chart. These isolated accounts
// have no external transfers. A missing value never denotes a zero return.
function compare(curve, initial) {
  return curve.filter(p => Number.isFinite(p.tracking) && Number.isFinite(p.backtest))
    .map(p => ({date:p.date, tracking:100*(p.tracking/initial-1),
      backtest:100*(p.backtest/initial-1), gap:100*(p.tracking-p.backtest)/initial}));
}
