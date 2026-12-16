# Three-ETF threshold example

Public example code, not a private Strategy Package, recommendation or real
performance result. The tests use **synthetic** bars for 511260, 513300 and
518880. The strategy uses the three symbols in the account, not a hard-coded
list. Select one path; never copy native prices into the legacy path.

## Frozen native three-ETF Discovery (#392)

Use the matching checkout's example and installed environment on a Mac
with working isolation. Start from **one** [native #227 cycle](../../docs/contracts/daily-cycle.md#native-synthetic-fixed-etf-cycle-227)
in the recorded external workspace. It needs a current owner-local
`historical_discovery` grant covering `etf_open etf_close suspended` for
511260, 513300 and 518880. Use the original cycle name, ID and grant ID.
A Build, Review, snapshot or imported file is not a substitute. If the
fields aren't covered, stop; don't widen the grant or change the split.
A declared history range must cover every frozen Development session.
The command refuses narrower declarations before loading market rows.

```bash
# Use the workspace Python. Preview first; add --confirm only after checking.
prajna-define --workspace "$ws" --strategy-id etf_step \
  --pool 511260 513300 518880 --threshold-example "$checkout/examples/threshold"
# After confirmation, run on the same authorized Development sessions:
prajna-discovery etf-thresholds --workspace "$ws" --strategy etf_step \
  --name "$name" --cycle "$cycle" --research-grant "$grant"
```

- For a real licensed #391 native ETF cycle only, request
  `--l3-price-replay` explicitly, including when reopening a trial.
  This mode uses only the same authorized Discovery version. Verified
  source provenance does not establish the historical first publication
  or a 09:30 tradability record. The 15:31 close input is a disclosed L3
  daily-price assumption; the following session's admitted raw reported
  open is only a paper-accounting price. At the open the trading status is
  unknown. A later active status does not backfill it; absent or invalid
  opens, no-trade/placeholder rows and contradictions produce no fill.
  `proxy_fills` counts these assumptions separately from
  any claim of actual fills. Separate actual receipt and queryability
  timestamps are retained; they are not backdated. Neither strict
  historical outcomes, eligibility for validation, mature training labels,
  nor Shadow Live are implied.
- This is the price-only part of #392. No acquisition, second import,
  split, scan archive, factor computation, Validation or Shadow. JSON goes
  to the operator's stdout by default; do not publish private reports. An offline
  exercise is not real-data evidence, a #247/#297 verdict, or a release.
  Rehearse with `pytest -q tests/test_v2_native_threshold.py` in the
  installed test environment, not a user data directory.
- Add `--run first_comparison` to save one immutable private trial in the
  operator's workspace metadata, separate from generic Discovery runs. The
  strategy ID is its main name; the small names are `threshold_05`,
  `threshold_10`, `threshold_15`, `threshold_20` and
  `monthly_equal_weight`. Nothing is selected or promoted. After changing
  session, repeat the same command with `--resume` for a verified complete
  or partial report. This rechecks the original owner, grant, source evidence,
  strategy parameters, content pin and frozen identity without reading market partitions;
  it never restarts execution or opens protected data. If an interruption
  prevented publication, run the original command again with the same name
  and inputs. Change the name for a different trial. Add `--export` instead of
  `--resume` for aggregate JSON on stdout only. It includes the known
  provider identifier, strategy label and comparable fee/slippage rates.
  It omits session dates, prices, orders, receipts and private paths. Compare each version using its own
  current grant and names; never use an expired or revoked grant to show an
  earlier report.
- Define pins the reviewed decision and manifest fields in an external
  package. The restricted runner executes that same example separately
  for 5/10/15/20 percent. The monthly benchmark and all four candidates
  start at the first Development close, without warmup positions. They
  use the same 100-unit lots, next-open matcher, raw prices, cash, fees
  and slippage. For an explicit cost model supply `--initial-cash`,
  `--transaction-cost-bps` and `--slippage-bps` to both Define calls.
  Keep the defaults fixed for replay. `research_identity` binds the
  snapshot, sealed strategies, parameters and options.
- The adapter supplies the example's current-close input from the frozen
  calendar, **not** a union of available bars. The 15:31 Shanghai decision
  uses only eligible closes with known active status. L3 remains exploration
  only. System receipt and readback clocks are retained separately, not
  backdated. In the synthetic rehearsal at 09:30 both the open and an active status need independent
  L1/L2 proof released by then. The open quote must be effective at that
  opening instant, whereas the status may be effective earlier that session.
  Neither later status nor a
  missing quote authorizes a fill. This is a **proxy**: no assertion of
  price-band eligibility, queue priority, actual fill or strict outcome.
- In `candidates`, inspect `signals` (purpose, cycle, trigger),
  `order_attempts` (fills and expired legs), `strategy_state` and
  `equity_curve`. Absolute moves must **exceed** the threshold. A partial
  attempt retains the earlier anchors; even after reversal, resubmit
  weights from the current account. Only complete baskets reset all anchors
  to that opening, including already-satisfied legs. One attempt plus three
  retries can end paused without forced liquidation. The monthly account
  has the same cap and pause rule, but signals on each month's first frozen
  session except the construction month. Only completion of the initial
  basket sets that month. Crossing a month boundary during construction
  cannot reset its retry budget. After construction, a new monthly signal
  supersedes unresolved weights if their budget has not already been exhausted.
  The legacy observed-union command keeps its existing behavior.
- Check `opening_evidence` and `gaps`. Prior close may size another leg
  at the next opening, never stand in for a missing held close at NAV.
  Reported raw price return excludes dividends and adjustments. Drawdown is
  the worst NAV/peak minus one, starting at initial cash. Turnover sums
  absolute opening notional over initial cash, including construction.
  Incomplete valuation or no fills suppress return and drawdown. Exit 3
  (`partial`) also covers unsettled accounts; exit 2 (`blocked`) discloses
  no comparison. Restore authority or isolation rather than falling back.

## Legacy observed-union exercise in a fresh external workspace

1. Preview `python -m prajna_core.registry.define --strategy-id etf_daily --pool 511260 513300 518880 --frequency 1d`.
   Check the pool, observed axis, and monthly equal-weight benchmark, then
   repeat with `--confirm` to create a **new** package. Never overwrite a
   private strategy or modify an archived package.
2. In that new external package only, replace the cash starter
   `strategy/decision.py` with [decision.py](decision.py). Replace the
   `parameter_schema` and `schedule_policy` fields of `manifest.yaml` with
   the corresponding objects in [manifest-fields.json](manifest-fields.json).
   Keep the pool and benchmark from Define. No extra dependency is needed.
3. Use one authorized observed research cycle from data sync. In the
   package's `config/parameters.json` set, for example,
   `{"threshold_pct": 5, "max_retries": 3}`. Percentages are **percentage
   points**, not fractions. From the external workspace run:

   ```sh
   prajna-discovery run --strategy etf_daily --cycle <cycle_id> \
     --variant pct5_rebalance --run trial_05
   ```

   Repeat with 10, 15 and 20 in the parameters file and distinct names
   (`pct10_rebalance`, `pct15_rebalance`, `pct20_rebalance`) and run IDs.
   Keep the cycle, capital, fees and slippage fixed. Preserve each exact
   package/config for replay. Nicknames alone do not change parameters.
   For the fully offline synthetic exercise run
   `scripts/test.sh tests/test_v2_threshold.py -q` on an isolation-capable Mac.

## Read the result

Read `PrajnaData/research_runs/<run>/comparison.json`. The first eligible
close targets one third per asset. Each subsequent timely raw close is
compared to its own last successful raw opening. An absolute change **strictly
greater** than the threshold triggers the full basket. If several assets
cross together, the note names the first in symbol order.

- In `candidate.signals`, group by `cycle` (the initial or triggering close
  date). The first signal starts a cycle. Later signals in that cycle are
  retries, not new triggers. `strategy_note` records the triggering asset,
  original close and reference. Verify execution in `order_attempts` and
  `fills`, not from the note. Compare each account's `equity_curve` and
  `metrics` separately. Observed opens are proxies, not verified eligibility.
- `candidate_state` retains no reference until initial completion. A later
  partial keeps the entire prior reference set and actual fills. Even if
  the move reverses, resubmit weights against current cash and holdings.
  Only a completed basket with three known same-day opens resets all three
  anchors, including already-satisfied legs. Whole-lot cash residue is normal.
- `attempts` counts distinct unsuccessful openings in the current cycle;
  `retry_count` excludes its first opening. Defaults permit 1 + 3 attempts;
  zero retries permits just one. A final failure sets `phase: paused` and
  `warning.code: retry_limit_exhausted`. Surface the warning, its date and
  the matching lot/expiry reasons. Positions continue to be valued; there
  is no automatic liquidation, restart or change to the benchmark.
