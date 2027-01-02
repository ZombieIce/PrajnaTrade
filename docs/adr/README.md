# ADR conflict index / 冲突索引

[ADR 0007](0007-v3-unified-strategy.md) defines the accepted v3 strategy
contract for Step 1 synthetic testing. It supersedes the asset split in
0004 for v3 only. The installed workflows and release gates stay in force.

See [scope and transition](../architecture/v2-overview.md#scope-and-transition)
for the current package. The table below covers earlier releases. A fixed 70/30 cut
applies to the cycles that require it. Personal ETF research can select its
boundary. Earlier decisions retain their original scope.

Resolve by **version and selected policy**, not by replacing every older
decision. [ADR 0004](0004-v2-architecture-and-boundaries.md) remains the V2
baseline. [ADR 0005](0005-v2-observed-daily.md) changes only the #196 daily
observed path. See also the [glossary](../../GLOSSARY.md).

| Earlier decision | Applicable boundary | #196 observed daily path |
| --- | --- | --- |
| [0001](0001-synthetic-only-protected-research.md) | Frozen V1 Campaign and existing evidence only | No V1 Holdout or Campaign migration into V2 |
| [0002](0002-actual-daily-open-execution.md), [0003](0003-suspended-holding-carry-forward-valuation.md) | Recorded actual-open and confirmed-halt valuation policies when selected | Proxy observed opens and bounded stale marks do not prove trades or halts |
| 0004 §2 | Authority Validation quota and redaction | Same isolation; recorded use, overlap warning, acknowledgment and exact human admission without a performance gate |
| 0004 §3 | Legacy A-share engine and Phase 0 comparison | Shared V2 observed ledger for all three stages; ML4T exploration only |
| 0004 §4 | Original Parquet and authority export paths | Separate observed Build and fixed research cycle, no authority certification |
| 0004 §6 | Legacy Shadow feed and longer-term manager/dashboard design | V2 per-release, per-mode batch update; historical replay never counts as forward performance |

## #218 daily market calendar

[ADR 0006](0006-v2-calendar-migration.md) governs new #218 consumers.
P0 adds an offline synthetic preview; other callers keep their recorded
policy until migrated. Expand, migrate all callers, then retire the old
execution modes. Archives and frozen V1 remain unchanged.

| Earlier decision | Replacement for #218 | Retained |
| --- | --- | --- |
| 0005 §1 | Explicit exchange calendar, no axis selector or quote union | Free sources, defaults and benchmarks |
| 0005 §2, 0004 §§2, 4 | Input/warmup and historical membership instead of inferred common coverage; version references and controlled reusable views, not mandatory copies | One pinned 70/30 cycle, isolated Discovery, private operator evidence |
| 0005 §3, 0004 §3 | Shared daily model, not mode-specific expiry and stale-mark branches | Accounting, lots, costs, slippage, retries and causal clocks |
| 0005 §§4–5, 0004 §§2, 5–6 | F9 qualification and separate experimental admission, not blanket prior Validation for every simulation | Authorization, human admission, replay separation, immutable evidence, no real orders |
