# Named Discovery comparisons

Use the external workspace. Select **one** verified Discovery projection with
`--cycle` or `--dev-snapshot`. For the synthetic three-ETF
[threshold example](../../examples/threshold/decision.py):

```bash
prajna-discovery run --strategy etf_daily --run levels --cycle "$CYCLE" \
  --grid '{"threshold_pct":[5,10,15,20]}' \
  --names pct5_rebalance pct10_rebalance pct15_rebalance pct20_rebalance --preview
prajna-discovery run --strategy etf_daily --run levels --cycle "$CYCLE" \
  --grid '{"threshold_pct":[5,10,15,20]}' \
  --names pct5_rebalance pct10_rebalance pct15_rebalance pct20_rebalance
prajna-discovery run --strategy etf_daily --run sweep --cycle "$CYCLE" \
  --grid '{"threshold_pct":{"start":2,"stop":20,"step":2}}'
prajna-discovery runs --strategy etf_daily --variant pct15_rebalance
```

Each axis is a list of distinct JSON values or an inclusive integer range
with positive step and reachable endpoint. The range above is ten percentage
point values. A strategy declaring three axes could use
`--grid '{"fast":[5,10,15],"slow":[30,60,90],"window":[2,4,6]}'` for 27 runs.
The rightmost axis advances fastest. The limit is 10,000 combinations.
All parameters (including unchanged defaults) must satisfy the strategy
schema. The automated nicknames can be replaced with one unique lowercase
name per combination. Neither the settings file nor the strategy is edited.

`--preview` performs no replay. Executing stores the full plan **before**
opening any strategy, then records each attempt and the final `scan.json`
under `PrajnaData/research_runs/<batch>/`. Follow each result's `ledger`
relative to `research_runs/` for daily holdings, cash, signals, trigger notes
when declared, open attempts and fills for both accounts. Every completed
combination has its own operator receipt and exact run name. Select that run,
not a batch or a nickname, for freezing. A grid is never a Validation input.
Do not copy private results, full cycle IDs or Validation details into the repo.

- `net_value`, `total_return` and `max_drawdown` use the scored curve,
  including the starting cash when measuring peak-to-trough decline (negative
  fraction). On observed data this is the retrospective adjusted ledger;
  `raw_nav` is the separate unadjusted endpoint. These are proxy fills, not
  proof of exchange eligibility or cash dividends.
- `turnover` is gross buy plus sell notional at raw opens, including initial
  construction, divided by starting cash. `trigger_count` counts distinct
  non-initial purpose/cycle pairs, falling back to the signal date without
  a cycle. Retries in the same cycle are not new triggers.
- Sensitivity groups each parameter value over the other axes, showing
  arithmetic means over **complete** variants and both attempted and usable
  counts. Incomplete valuation or a failed worker leaves the batch
  `partial` (exit 3); see `failures`. Do not infer a zero return from a gap.
- New batch names preserve previous results. Automatic reuse checks the
  original completed receipt, comparison digest and full interval against
  the sealed package, normalized parameters, authorized projection,
  environment lock, budget, runtime, execution, valuation, benchmark and
  effective cost rules. `reused_from` identifies the source run and digest;
  a nickname is never the cache key. A damaged source is ignored, not
  overwritten. Resource measurements remain in the operator receipt.

## Bounded scheduling, progress and recovery

A single operator scheduler runs per workspace. It admits at most the smaller
of the combination count, `--jobs` (default 2), host CPU count and the number
of per-worker memory budgets that fit in the Darwin free + inactive memory
estimate at launch. Missing estimates fall back to one worker; an estimate
below one budget blocks launch. Neither parallelism nor a worker budget
increases access to files, network or Validation. Each fresh replay gets a
new restricted process, the same Python random seed (0), and chronological
decision inputs. Strategies must still explicitly seed any library-specific
random generators. A failed sibling cannot cancel another replay. Report
order is grid order, not finish order.

For a synthetic 100-combination launch in the external workspace:

```bash
GRID='{"threshold_pct":{"start":1,"stop":100,"step":1}}'
prajna-discovery run --strategy etf_daily --run hundred --cycle "$CYCLE" \
  --grid "$GRID" --jobs 2 --max-variants 70
# From a separate session, locate the batch or inspect it in flight.
prajna-discovery progress --batches
prajna-discovery progress --batch hundred
# Optional while running only:
prajna-discovery cancel --batch hundred
# Restore the original strategy, locked environment, grid, names, cycle and policy.
prajna-discovery run --strategy etf_daily --run hundred --cycle "$CYCLE" \
  --grid "$GRID" --resume --jobs 2
```

- A launch limit pauses after that many **attempts**. After 70 successful
  commits in this example the next launch schedules only 30. Jobs and
  launch limit can change. The original plan, execution settings, worker
  budgets, package, projection, dependency lock and selected cycle cannot.
- Operator progress shows strategy, cycle, batch, completed count, current
  variant names, latest decision dates (null until a decision), elapsed
  dispatch seconds and attempt number. The estimated seconds **for this
  launch** appear only after two freshly completed replays. The estimate
  multiplies mean elapsed replay time by remaining waves at admitted
  concurrency; it is not a deadline. The full cycle ID stays outside the
  Development report. A lost launcher lease means interrupted, not success.
- Cancellation is cooperative: stop scheduling, stop active replays at a
  decision or before publication, preserve commits already in progress.
  A paused, cancelled or partial command exits 3. Only completed variants
  contribute to sensitivity means. Resume verifies operator receipts and
  comparison digests, including commits made just before interruption.
  Missing or damaged committed evidence is not silently overwritten. Incomplete
  replays restart from day one; a prior diagnostic or abandoned ledger results
  in a fresh retry name. Consult the resulting exact run name before freezing.
