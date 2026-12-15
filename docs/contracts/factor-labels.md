# Synthetic Discovery label scans (#258)

Run the installed `prajna-factor` on the [offline fixture](../../examples/factor-labels-synthetic.json).
No strategy or workspace is needed. This is a comparison of outcomes, not
a signal, order, account, train/test split or claim of market coverage.

```sh
scan() {
  request=$(python -c 'import json,sys
r=json.load(open("examples/factor-labels-synthetic.json"))
print(json.dumps({**r, **json.loads(sys.argv[1])}))' "$1")
  prajna-factor labels --request "$request"
}
scan '{}'
scan '{"horizons":"quick","metrics":["raw","log","net"],"transaction_cost_bps":100,"slippage_bps":0}'
scan '{"horizons":[2,"month","quarter","rebalance"],"rebalance_dates":["2026-04-01"],"paths":["next_open_open","next_open_close","close_close"]}'
scan '{"discovery_end":"2026-04-01"}'  # blocked: extra session, exit 2
scan '{"purpose":"decision"}'          # blocked: label only
```

## Timeline

The fixture has four **synthetic** sessions ending April 2. Decisions
are made after the close. At the March 30 decision, the one-session
paths differ:

| Path | Entry → exit | Raw ratio | Meaning |
| --- | --- | ---: | --- |
| next_open_open | March 31 open 10 → April 1 open 15 | +0.5 | default executable proxy |
| close_close | March 30 close 8 → March 31 close 12 | +0.5 | default statistical control |
| next_open_close | March 31 open 10 → March 31 close 12 | +0.2 | optional statistical control, not a same-day sale |

The next executable ratio is −0.2 (15 → 12), while the statistical
close-to-close ratio is zero (12 → 12). There are two one-session
executable labels, three one-session and one three-session close controls.
The April 1 decision still has a close control but lacks a second future
open. Count excluded origins per path and horizon in `clipped`. An
in-range endpoint without evidence instead keeps the row with a null
outcome and reason. Never extend a holding period to the next quote.

- `horizons`: `quick` = 1/5/20, `default` = 1/3/5/10/20/60, `long` =
  20/60/120/250 or a list of 1–64 distinct positive integers and/or
  `month`, `quarter`, `rebalance`. `paths` is a nonempty unique selection
  from the table above. The close boundary for N sessions is T+N.
  `next_open_open` enters at T+1 and exits at T+N+1. Statistical controls
  exit at the boundary close.
- A calendar horizon ends at the **next strictly later** confirmed
  last session of a natural month or quarter, or next listed rebalance
  decision close. An opening exit still requires the following session.
  March 31 qualifies for both periods; April 2 is not an assumed period
  end. `rebalance_dates` is required only with `rebalance`: increasing,
  unique ISO decision dates drawn from this Discovery calendar.

## Input and separation

For the original untimed comparison (`synthetic-label-v1`), use the fixture shape exactly. The caller supplies **only** a synthetic
Discovery calendar: 1–4096 increasing Shanghai weekday decisions at or
after 15:00, including all-market quote gaps. `discovery_end` is the
mandatory ISO date of its last decision. No wider calendar, out-of-range
quotes, paths to data, protected selectors or additional fields. Each
of 1–64 assets needs corresponding ordered `opens` and `closes`
[alignment series](factor-alignment.md), both stock or both ETF.
Economic ticks are exactly 09:30 and 15:00 Shanghai respectively.
Omit unavailable quotes, never supply a stale mark as a print. Raw
prices must be positive for use. In v1 each endpoint and adjustment must be
visible at its own session cutoff. No carry, forward fill or future
correction. The product of sessions, assets, horizons, paths and metrics
must not exceed 100,000.

`open_status` gives one synthetic opening eligibility per asset per day.
`tradable` permits either proxy side, `buy_blocked` or `sell_blocked` bars
that side and `unknown` or `suspended` bars both. These are opening-time
assumptions, not inferred from daily volume. They apply only to the
executable proxy; statistical controls require prints, not tradability.
No fill, lot sizing, capacity or retry simulation.

The standalone label command computes after observations, calls neither
the decision engine nor user code and never loads a Build. It cannot
authenticate the input source, calendar completeness or declared split.
Do not pass the output to alignment, a factor or a strategy. The report
has `purpose: label`, `decision_input: false`, and does not fit a decision
sample schema. `definition_id` identifies the resolved label rules, not
a data grant, cache identity or Validation receipt. Rows record the
decision, actual endpoint sessions, economic times and raw prices.
`mature_at` is the latest required visible clock in Shanghai time, null
when missing. In v1 the opening states have **no clock**; its price-only
times cannot establish executable label maturity for fitting.

## Timed synthetic comparison (#258 → #321)

To test a particular fit, supply `fit_at` and replace **every** status
with a timed observation. This selects `synthetic-label-timed-v2`.
For example, run these two scans against the same fixture:

```sh
for fit in 15:31:00 15:31:01; do
  request=$(python -c 'import json,sys
r=json.load(open("examples/factor-labels-synthetic.json"))
r.update(fit_at="2026-04-01T"+sys.argv[1]+"+08:00",horizons=[1,2])
states=r["open_status"]["E"]
for i,d in enumerate(r["decisions"]):
    t=d[:10]+"T09:30:00+08:00"
    states[i]=dict(value=states[i],economic_at=t,available_at=t)
states[2]["received_at"]="2026-04-01T15:31:01+08:00"
print(json.dumps(r))' "$fit")
  prajna-factor labels --request "$request"
done
```

The March 30 close is already observable. For the one-session proxy
(10 → 15), the April 1 exit status is not: first expect
`exit:status_not_visible`, null value and null maturity; then +0.5
maturing at 15:31:01 Shanghai. The close comparison stays +0.5.
The two-session proxy still needs the April 2 open. Remove April 2
from the entire fixture (including its last decision and quotes, and
move `discovery_end` back one day) and that proxy is clipped, not delayed.

- The status economic time must match that session's 09:30 open.
  Status, quote and total-return packets can also carry `received_at`;
  include it when receipt matters. It cannot precede publication.
  Use only exact endpoints visible by **both** the fit and the last
  Discovery decision, inclusive. A later fit can see delayed reports
  for the original tick, never a replacement tick or a report past
  the frozen cutoff. This does not revise any historical decision.
- Maturity is per metric. Include both applicable opening states,
  actual endpoint availability and receipts. Only excess needs the
  benchmark's matching endpoints and eligibility; only total return
  needs both timed wealth packets (events must already be effective
  at the matching tick); only risk adjustment needs historical closes
  through T. No missing evidence is replaced by a different basis.
- `bounded_labels` takes a separate frozen decision tuple and fit
  instant for pure computation; it rejects a differing session axis,
  even with a matching forged end, and any fit override in its packet.
  The CLI uses the same fixture for both sides. Its `timing.authority`
  is **synthetic_only**. No preview, input date or ID grants access.
  #321 must independently verify the projection, versions, session
  clock and usage rights before any read. This does not connect to
  that worker, train a model or expose a new decision input.

## Return metrics

`metrics` defaults to `["raw"]`. Select distinct entries; use options only
with their metric. Results are decimal ratios, not percentage points.
Let G = exit raw / entry raw.

- `raw`: G − 1. `log`: natural log of G. Neither includes dividends.
- `net`: G × (1 − fee)(1 − slip) / ((1 + fee)(1 + slip)) − 1.
  `transaction_cost_bps` and `slippage_bps` are one-way, each in
  [0, 10000), with platform defaults and explicit zero preserved.
  At 100 bp commission and zero slippage the first executable proxy is
  14.85 / 10.10 − 1 ≈ 0.470297. This nominal comparison is not account
  accounting with minimum commissions.
- `risk_adjusted`: (G − 1) / population standard deviation of the last
  `risk_days` daily raw close returns through T (2–252, default 20).
  No annualization. Warmup, missing history and zero risk give null.
- `excess`: subtract the matching raw return of `benchmark`, another
  asset in the sample, using the same path and eligibility. The benchmark
  row itself is a zero control if both endpoints are usable.
- `total_return`: explicitly declare `total_return_base`, a common ISO
  base date before the first session. Supply a timed `total_return`
  packet at each endpoint, with cumulative decimal return since that base.
  Example on the March 31 opening tick:
  `{"value":0.25,"effective_at":"2026-03-31T01:30:00Z","available_at":"2026-03-31T01:30:00Z"}`.
  A subsequent cumulative +1 yields 2 / 1.25 − 1 = 0.6. Require positive
  wealth and both packets; no raw substitution or second cash leg.

No new dependency. Use #252 typed cells, the universe period-edge check,
platform fee defaults, rolling population dispersion and the standard
library. A plain forward close shift cannot represent independent
opening eligibility, maturity and last-session clipping. Run
`pytest -q tests/test_v2_factor_labels.py tests/test_v2_factor_alignment.py`.
