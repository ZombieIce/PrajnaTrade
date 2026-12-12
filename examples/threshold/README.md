# Three-ETF threshold example

Public example code, not a private Strategy Package, recommendation or real
performance result. The tests use **synthetic** bars for 511260, 513300 and
518880. The strategy uses the three symbols in the account, not a hard-coded
list. It needs the daily `observed_union` inputs, not an authority replay.

## Try it in a fresh external workspace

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
   prajna-data discover --strategy etf_daily --cycle <cycle_id> \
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
