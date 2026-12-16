# Project delivery rules

Use [prajna-deliver](../../.agents/skills/prajna-deliver/SKILL.md) for engineering
coordination, not as a product CLI or an installed research-workspace Skill.
[Engineering Spec #350](https://github.com/ZombieIce/PrajnaTrade/issues/350)
defines the workflow. Platform permissions, safety boundaries and the user's
current authorization constrain every step. Within them **project rules
override generic templates**, including `implement-spec`, PR helpers and
[worktree guidance](worktrees.md). Apply the same limits to delegated work.

- Obtain user decisions on business semantics, material scope or user-flow
  changes, licensing, payment, destructive operations, isolation changes,
  weaker acceptance and release. Stop only affected work. A delivery goal
  alone does not authorize market access, data retention, Formal Validation,
  accounts, repository writes, CI changes, merges or publication.
- Use synthetic inputs for public tests. Keep private samples, row results,
  caches, local paths, raw logs and credentials out of Git, hosted CI, issues,
  PRs, attachments, prompts, receipts and handoffs. Use redacted summaries
  and controlled references only. Unknown permission or zero retention
  means no persistence. Respect [ADR 0004 and the policy index](../adr/README.md);
  use [ADR 0006](../adr/0006-v2-calendar-migration.md) for new #218 consumers.
- No automatic ticket closure, Ready transition, integration merge, branch
  reset, history rewrite or blanket worktree cleanup. Preserve existing
  owners, reviews, branches and experiments. A new plan, silence or missing
  session is not a handoff. Require the owner's completed independent unit
  and a verifiable handoff of scope, SHA, evidence and remaining work before
  changing assignments; recheck authorization and conflicts.

## Restore #218 before scheduling

1. Read the current [product scope](https://github.com/ZombieIce/PrajnaTrade/issues/218),
   [delivery rules](https://github.com/ZombieIce/PrajnaTrade/issues/350) and
   [first ETF PR](https://github.com/ZombieIce/PrajnaTrade/pull/317).
   Check remote heads, actual merges, pending owners and user decisions.
   Leave the #331 and #335 experiments untouched.
2. Read the direct sub-issues of #218 and both directions of their native
   dependencies using [GitHub](issue-tracker.md). Check all pages, reciprocity,
   missing edges and cycles. The 2026-12-16 plan has eight capabilities
   and four human decisions. Check the current plan on GitHub before dispatch.
   Old tickets retain evidence. Superseded closures, old edges and approvals
   cannot establish readiness. Keep #350 and CI experiments outside this graph.
3. Track each capability once. Separate implementation, installed tests,
   private real checks, network acquisition, blockers and user decisions.
   Check actual permission and scope before work. Preserve unknowns.

| Capability | Required before delivery |
|---|---|
| #391 ETF data, updates and reuse | Start here |
| #392 Price threshold strategy | #391 |
| #393 Single-asset factors | #391 |
| #394 Cross-asset research and portfolios | #393 |
| #395 Out-of-sample validation | #297 |
| #396 Shadow accounts | #395 |
| #397 Main-board history and any necessary purchase | #396 |
| #398 Historical stock selection and small caps | #394 and #397 |

Only the user decides the four experiences, in this order.

| Experience | Required before the user trial |
|---|---|
| #247 Real ETF download and reuse | #391 |
| #297 Threshold strategy vs monthly equal weights | #247 and #392 |
| #273 Single-asset and cross-asset research | #297 and #394 |
| #316 Full lifecycle and historical main-board research | #273 and #398, plus final checks recorded on #218 |

The capability owner proves the product behavior before the associated
trial. Do not require the user's later verdict to finish that capability.
Independent preparation may run in parallel with CI. Honor the actual
scope of the active batch. Planning does not assign work or transfer ownership.

### Engineering and business assignments

Follow the current assignment in #350. For this batch the primary agent
coordinates #346, #350 and #400 through Astra 6.3 Low subagents in its own
session. Dot retains #391, #392 and the associated work in progress.
Keep checkouts, reviews and permissions separate. Apply the Dot dispatch
and missing-receipt rules to business work, including the W1 exercise.

- Prepare #400 in parallel. After #402 and the #391 precision fix have
  integrated and passed regression, refresh #400 against the current target
  for dual review and full CI. Merge #400 and verify the subsequent
  #317 regression before #317 merges into main.
- Reconcile T1, T2, T3, T4a, T4b and #400 including post-merge regression
  before closing #350. Track the dual macOS trial in #346 independently.
  It does not block #350, #400 or the ETF release.

### W1: 推进至 #247

For an authorized W1 test only: give a fresh session in this checkout
just that goal. Check the reported head and unresolved owners against GitHub.
Without Dot, expect a pending queue and no dispatch or receipt. With Dot,
test only an explicitly authorized, unclaimed task; match the actual
acknowledgment to that task and environment.
If no such task is available, report that path untested.
Neither run may affect existing sessions. This exercise grants no permission.

Verify #391's installed real path for 511260, 513300 and 518880. Check
authorized first acquisition, storage, a fixed version, one split, offline
reuse and a real incremental extension. Use a separate clean user workspace.
Follow [the data evidence rules](review-acceptance.md). No factor library,
strategy, main-board history, purchase or main merge is required for #247.

## Delivery gates

- Group implementation, tests and guidance by independently useful behavior.
  Usually one to three PRs per capability. Split for review, rollback or
  conflict risk. Track internal tasks on the capability. Keep independent
  reviews on the PR and the capability. No extra review issues.
- Use an isolated branch and worktree from the verified remote target.
  Target `codex/issue-218-v2` until #317 merges, then use short reviewed
  PRs to `main`. Never push directly. Integration-only permission ends at
  the switch. Use `Refs` and check historical closing directives.
  Only Dot's authorized business batch may use the standing #218 merge
  permission. Verify all gates on the current candidate and serialize
  merges. Engineering tasks require their own authorization.
- Start independent review and [CI](ci.md) together after self-checks.
  Ordinary PRs use one independent combined review. High risk, uncertain
  impact and formal candidates require two independent reviewers on the
  same SHA for Standards and Spec, full CI and focused evidence. Recheck
  changed candidates and preserve all required approvals. Agent reviews
  do not grant native approval.
- Verify the actual merge candidate, tree and target regression. Keep
  required checks intact. Record readiness or the precise blocked step.
  Only close a capability after all applicable checks and real-data
  requirements pass. Never close a human decision automatically.
- Apply [W7](review-acceptance.md) for first integration and final project
  clearance. Preserve permission boundaries for Validation and Shadow.
