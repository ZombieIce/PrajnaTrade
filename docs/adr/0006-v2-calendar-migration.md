# ADR 0006 — V2 daily market calendar and migration boundaries

**Decision for [#218](https://github.com/ZombieIce/PrajnaTrade/issues/218),
based on #217 (`4d9a6f3`).** This is the target contract, not a claim of
delivery. In P0 [#219](https://github.com/ZombieIce/PrajnaTrade/issues/219)
adds only the offline calendar preview below. Resolve conflicts using the
[index](README.md), not the most recent date on a document.

## Why change the calendar?

The union of quotes misses a trading session when every security lacks a
report. Its intersection loses more dates. Neither a last quote nor a
calendar-day cutoff tells us which session settled. We need independent
exchange calendars, security lifetimes and daily evidence. A closed market,
an unlisted security, a whole-day halt, zero volume and a missing report
have different consequences. Missing evidence is not evidence of a halt,
a price, a zero return or a possible fill.

## Scope relative to earlier decisions

[ADR 0004](0004-v2-architecture-and-boundaries.md) remains the architectural
baseline. Keep V1 frozen, the one-way adapter wall, external private assets,
process isolation, fail-closed execution, source provenance, explicit
authorization and operator-only details. Preserve recorded 0002/0003
policies where selected. For **new #218 consumers**, amend
[ADR 0005](0005-v2-observed-daily.md) as follows:

1. **Source and defaults.** Replace both selectable date axes with the
   market calendar, not a third mode. Keep open sessions even with no quotes.
   Separate the query end, latest settled session, actual data readiness,
   signal cutoff and execution time. Keep free sources; do not require a
   live exchange disclosure API. Preserve explicit request > strategy >
   workspace > platform, including zero, and single-asset hold or monthly
   equal-weight basket benchmarks.
2. **Cycle and access.** Replace observed common coverage and the timely-row
   filter. Fixed baskets start from required inputs and warmup; dynamic pools
   use then-effective members, never future listing coverage. An immutable
   Build pins versioned references and digests, not a whole copy per strategy.
   Missing or altered inputs fail, never fall back to latest. Pin the Build,
   research calendar, authorization and one 70/30 time cut per cycle. Updates
   never move the cut; disclose overlap on new cycles. Reuse projections only
   with matching content and access. Physical materialization per strategy
   is not required; Discovery-only process isolation still is. No raw paths,
   arbitrary query bypass or Validation details.
3. **Accounting.** Replace dedicated axis-specific execution, next-observation
   expiry and implicit five-observation stale marks with one frozen daily
   model shared by strategies and benchmarks across stages. Decide after
   close, attempt at the next session open, reconcile at day end. Preserve
   whole lots, costs, slippage, partial fills, retry feedback, and threshold
   anchor reset only on completion. Distinguish proxy from verified execution.
   Keep separate accounts, authorized warmup, no future inputs, retrospective
   adjustments separate, and no complete returns without reliable valuation.
   Reuse PrajnaTrade accounting and ML4T analysis, not a second order engine.
4. **Validation.** Freeze only the selected version with dependencies, rules
   and calendar. Retain authorization before reads, usage and overlap records,
   idempotent recovery, complete explainable account results with a receipt,
   and no performance gate. Apply #218 F9 by actual use: verified, bounded
   reconstruction, exploration only, or invalid. Known leakage is never a
   permissible approximation. A factor test cannot validate an account.
5. **Simulation.** F9 replaces the blanket prior-Validation rule. Strict and
   approximate simulation require matching validation and explicit approval
   (informed for approximation). Experimental forward simulation requires
   separate human admission, reliable current decisions and complete separate
   books. Never upgrade it into historical evidence. Preserve version-bound
   approval, independent ledgers, deduplication, pending state, separation
   of historical replay from forward evidence, and no real orders.

## Migration order

Expand alongside existing callers, migrate all consumers and their tests,
then remove old execution selectors and branches. Until migrated, existing
`authority` and `observed_union` callers retain their original policies.
This intermediate state is not the release contract. The final V2 route
offers neither legacy mode nor execution compatibility. Never delete,
reinterpret or silently migrate old evidence, locks, hashes, cuts, receipts
or ledgers. In an old archive an omitted axis still means `authority`.

## Offline preview (P0)

From the checkout with the package installed, run:

```bash
prajna-data calendar --sample examples/calendar-synthetic.json --as-of 2026-11-29T18:00:00+08:00
```

The [synthetic example](../../examples/calendar-synthetic.json) is not
market evidence. No workspace or strategy is needed. The command reads
only the supplied sample as data; no provider, writes, Build, Validation
or trading. Input uses contiguous ISO dates with a list of open exchanges
(`[]` means closed), plus each symbol's exchange, type, listing, explicit
whole-session halts and sparse nonnegative integer daily volume. A positive
volume means a report exists, not that an order can fill. Omit a volume
key for no report. Removing a calendar date instead is an error.

The shared Shanghai 15:31 daily cutoff is a **sample settlement convention**,
not a guarantee of supplier readiness or a signal clock. Supply a timezone.
Within the sample, report the latest settled open date per exchange and
overall (either market), or null if none. On Nov 25 the Shenzhen stock is
not listed; on Nov 26 the ETF is suspended and the stock has zero volume;
on Nov 27 both reports are missing but the session still settled. The
weekend is closed. Nov 30 remains unsettled until 07:31 UTC that day.

No new dependency. Reuse the existing security-code and cutoff checks via
the legacy adapter and V2 date contracts. The small calendar join is new
because the legacy cutoff only returns a civil date and the old observed
union cannot represent a whole-pool gap. Reproduce the positive and negative
cases with `scripts/test.sh tests/test_v2_calendar_cli.py -q`.
