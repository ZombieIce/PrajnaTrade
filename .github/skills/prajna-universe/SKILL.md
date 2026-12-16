---
name: prajna-universe
description: Create and reuse independent historical membership definitions and export only Discovery members, including explicit filters and set operations, without a strategy or orders.
---

Run from the trusted outer workspace. Use the [operator contract and offline
example](../../../docs/contracts/universe.md). No strategy or network needed.

1. Use `prajna-universe create --universe ID` with **one** of
   `--symbols 000066 513300`, `--market cn_main_board`, `--market cn_etf`,
   `--market cn_all`, `--market cn_main_board_filtered`, the contract's
   `--selection` JSON or `--history` import. Check private
   archival permission, data kind, source, collection time and SHA-256
   before importing CSV/Parquet. Don't infer a six-digit code from a number.
2. Verify `prajna-universe version --universe ID --version SHA`. Reuse
   exact definitions. Never substitute the newest file after a failed check.
3. With an authorized daily Build and cycle name, run
   `prajna-universe bind --universe ID --version SHA --build BUILD --name NAME`.
   This is a **new operator grant**, not a query or a Validation request.
   Report overlap privately; never change the clock or grant to recover missing data.
4. For a single membership query, use
   `prajna-universe export --name NAME --cycle CYCLE --date YYYY-MM-DD`.
   Send the checked output only, not the IDs, filesystem, definition,
   cycle receipts, full history or source. A blocked query stays blocked.
   No raw-data fallback, buy/sell inference or assumption of full-market coverage.

For [historical analysis](../../../docs/contracts/universe-analysis.md),
use `prajna-universe analyze --name NAME --cycle CYCLE --dates D1 D2 --symbol CODE`.
Only compare a separately authorized `--compare-name NAME --compare-cycle CYCLE`
with matching Build and clock. Bind the same exact definition under distinct
`--for-strategy ID` grants for reuse. Repeat the tag on reads and use
`--compare-strategy ID` for a tagged peer. Industry and cap distributions
require explicit `--industry-snapshot` and `--cap-bands` bind grants respectively.
Show missingness independently. No implicit benchmark, account turnover,
zero substitution or exit from unknown evidence. Stage only checked JSON.

For dated [selections](../../../docs/contracts/universe.md#dated-selection-241),
show the frozen rules and reference scope. The filtered template excludes
ST (including *ST), liquidation period, suspension and listings younger
than 60 venue sessions. To exclude **only** ST and suspension use
`--selection '{"market":"cn_main_board_filtered","exclude":["st","suspended"],"min_listing_days":0}'`.
Do not add price or liquidity rules. Check missing and overlapping reasons,
unknown candidates and index exclusions. Use only the pinned decision
snapshot, never a later classification, membership or execution result.

For [staged ranks](../../../docs/contracts/universe.md#staged-selection-242),
append `--pipeline '{"stages":[{"id":"small","from":"base","field":"total_market_cap","order":"asc","take":30}]}'`
to the explicit status-only selection above. Bind with a licensed
`--capital FILE --capital-sha256 SHA` and authorized raw close, ST and
suspension fields. Binding archives the evidence. Never use an operator
report as a signal. Check `days[0].selection.status`, missing policy,
unknowns, reference counts and `ranks`. A blocked selection is not an
empty target; available-only ranks are not whole-market ranks. Save
unresolved definitions with `"state":"draft"`; never bind a draft.

For a [scheduled target preview](../../../docs/contracts/universe-plan.md),
bind a **separate authorized** selection with
`--plan-policy '{"amount":10000,"rebalance":"month_first"}'`.
On the trusted host run `prajna-universe plan --name NAME --cycle CYCLE
--date YYYY-MM-DD --held 000004 600083` with the actual scenario's held
symbols (omit for empty). Show clock lineage, selection gaps, held
dispositions, unresolved delistings and sparse intents separately.
Never infer positions from yesterday's targets, convert a blocked rank
to liquidation or assume proceeds from a pending exit. Discovery only.

For [F9 evidence by use](../../../docs/contracts/use-evidence.md), run
`assess --name NAME --cycle ID --date DAY --coverage declared` with the exact
strategy tag if bound. Use `--coverage full_market` to diagnose a broader claim.
Report affected decisions and bounds; an L1 membership check is neither
whole-market verification nor a Validation or simulation grant.
