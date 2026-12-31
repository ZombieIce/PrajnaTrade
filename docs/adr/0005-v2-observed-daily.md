# ADR 0005 — V2 observed daily research and simulated tracking

**Status:** Decision for [#196](https://github.com/ZombieIce/PrajnaTrade/issues/196)
in this revision. It does not describe the installed capabilities of an older
workspace. Check the active pin with `prajna-setup verify`; use the explicit
[upgrade procedure](https://github.com/ZombieIce/PrajnaTrade/blob/86de436d340a5fa01d1a86ab5e7bce239a87b88c/docs/workspace-setup.md) to change it.

**Amends:** [ADR 0004](0004-v2-architecture-and-boundaries.md) §§2–4, 6 for
the daily `observed_union` workflow only. See the [conflict index](README.md).
The V1 freeze and dependency wall, three-directory separation, restricted
execution, evidence provenance and operator-only details remain mandatory.

**Partially superseded:** [ADR 0006](0006-v2-calendar-migration.md) for
new #218 consumers only. Existing callers and archives retain this policy.

## Context

At #195, observed history supported exploration but not Validation. Requiring
exchange disclosure coverage or a legacy Shadow feed on that route would
either stop the workflow or misrepresent observations as verified trades.
The data policy is therefore an explicit part of the research identity.

## Decision

1. **Source and defaults (§4).** New daily definitions save the effective
   date axis; a new request without a selection defaults to `observed_union`.
   Explicit request > strategy > workspace > platform, including zero costs.
   A single asset defaults to buy-and-hold, multiple assets to a full-pool
   monthly equal-weight benchmark, independent of 策略代码 (strategy code).
   Use the immutable observed Build from archived raw quotes and separate
   factors, not the authority export. Restrict the date union to common
   coverage. Report query bounds, per-symbol spans, common interval and
   first valuation separately. All-symbol omissions and opening eligibility
   cannot be verified this way.
2. **One cut per cycle (§2).** Start when the entire pool can be valued
   with timely signal inputs; retain eligible observation days only. Pin the
   Build, calendar and one 70/30 split. Discovery 数据 is the materialized
   research projection; Validation 数据 stays protected. Updating the shared
   archive never rolls that cut. Only an explicit new cycle can replace the
   active selection. Preserve old cycles and disclose overlap.
3. **Accounting (§3).** Use the same PrajnaTrade observed daily engine for
   candidate and benchmark in Discovery, Validation and Shadow. Start each
   stage with separate cash and no inherited holdings. Allow only authorized
   warmup; no future signal inputs. ML4T is for exploration, not the final
   ledger. Apply the frozen signal clock, costs, slippage and whole lots.
   An unavailable next observed opening expires the unfilled intent. Carry
   a known close for valuation only, at most five observations. Report
   retrospective adjustment separately, never as signal data or inferred
   cash dividends. Incomplete valuation precludes full returns and ranking.
4. **Use and admission (§2).** Freeze one selected run with its actual axis,
   projection, cut, 策略代码, parameters, dependency lock and execution rules.
   Record authorization before reading Validation 数据. Warn on overlap
   and require acknowledgment to proceed, not an authority quota slot.
   Restore the same interrupted use without counting it twice. Full reports
   are operator-only. Both accounts require explainable full-period results
   and a bound receipt; ordinary expiries can qualify, execution faults
   cannot. Underperformance is not a veto. Human admission applies only to
   that exact validated version. Changes require fresh evidence and approval.
5. **Simulated accounts (§6).** The V2 Shadow operator runs one update per
   invocation, optionally on an external schedule. Its ledger is keyed by
   strategy, release and mode; a committed observation is not charged twice.
   Recover pending intentions and strategy state without rewriting prior
   days. Historical `replay` is separate from `forward` even with real
   historical prices. Synthetic results and replay are **not forward
   performance**. No broker orders, standing service or Global Shadow UI
   are implied. See the [account contract](https://github.com/ZombieIce/PrajnaTrade/blob/86de436d340a5fa01d1a86ab5e7bce239a87b88c/docs/contracts/observed-shadow.md).

## Compatibility and consequences

An omitted date axis in archived evidence still means `authority`. Keep the
original policy, serialized fields, hashes, locks, receipts and computations.
Explicit migration of an unfrozen strategy is different from a one-off
override. Neither converts old evidence. ADRs 0002/0003 apply when selected;
authority still enforces its own evidence checks and overlapping-use quota.
Repeated observations are not independent validation. The
[synthetic evidence map](https://github.com/ZombieIce/PrajnaTrade/blob/86de436d340a5fa01d1a86ab5e7bce239a87b88c/docs/acceptance/issue-196-synthetic.md) tests the
mechanism, not exchange completeness or investment performance.
