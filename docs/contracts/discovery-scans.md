# Named Discovery comparisons

Use the external workspace. Select **one** verified Discovery projection with
`--cycle` or `--dev-snapshot`. For the synthetic three-ETF
[threshold example](../../examples/threshold/decision.py):

```bash
prajna-data discover --strategy etf_daily --run levels --cycle "$CYCLE" \
  --grid '{"threshold_pct":[5,10,15,20]}' \
  --names pct5_rebalance pct10_rebalance pct15_rebalance pct20_rebalance --preview
prajna-data discover --strategy etf_daily --run levels --cycle "$CYCLE" \
  --grid '{"threshold_pct":[5,10,15,20]}' \
  --names pct5_rebalance pct10_rebalance pct15_rebalance pct20_rebalance
prajna-data discover --strategy etf_daily --run sweep --cycle "$CYCLE" \
  --grid '{"threshold_pct":{"start":2,"stop":20,"step":2}}'
prajna-data runs --strategy etf_daily --variant pct15_rebalance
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
