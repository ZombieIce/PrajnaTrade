# ADR conflict index / 冲突索引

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
