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

1. Read the current [#218 roadmap and A–I](https://github.com/ZombieIce/PrajnaTrade/issues/218),
   responsibility tickets, [#317 integration index](https://github.com/ZombieIce/PrajnaTrade/pull/317)
   and #350. Compare open PRs, merged commits, actual reviews, required
   checks, private handoff references and explicit human decisions. Pin the
   current remote head of `codex/issue-218-v2`; verify #317 is its sole Draft
   to `main`. Reconcile discrepancies instead of trusting a historical table.
   #331 and #335 are **do not merge** experiments. Leave them untouched.
   #349 has a separate owner and lifecycle; read its own record.
2. With [GitHub](issue-tracker.md), paginate #218's `subIssues` and include
   the independent #319, #320, #321 and #342. Follow `blockedBy` and `blocking`
   recursively in both directions, including all pages. Check reciprocity,
   missing nodes and cycles. Compare to the current approved graph (#350
   migration: 98 + 4 nodes, 155 direct edges). #327, #346 and #350 are
   outside it. M/F/S/C units are planning groups, not new dependencies.
   If the graph or evidence cannot be verified, provide a provisional plan
   for uncertain work and withhold its dispatch. Do not infer readiness from
   numbers, labels, issue state, cached counts or the absence of an open PR.
3. Read each ticket's latest evidence and human verdicts. Check
   prerequisites against current acceptance criteria and open defects:
   implementation needs integration **and** verified behavior;
   review needs both applicable axes on the same candidate; human approval
   needs the user's explicit verdict for that version and scope. Separate
   eligibility from authorization. Preserve unconfirmed work as pending.

### W1: 推进至 #247

For an authorized W1 test only: give a fresh session in this checkout
just that goal. Check the reported head and unresolved owners against GitHub.
Without Dot, expect a pending queue and no dispatch or receipt. With Dot,
test only an explicitly authorized, unclaimed task; match the actual
acknowledgment to that task and environment.
If no such task is available, report that path untested.
Neither run may affect existing sessions. This exercise grants no permission.

Recompute from the graph, not this example. Reconcile #224 and #319 first,
then #228 and, in parallel, #225. Verify #228's installed Standard producer,
immutable version, consumer contract and recovery without waiting for
downstream work; a preview or #347 alone cannot release it. Once eligible,
parallelize #226, #229 and #342, reusing prior Full PRs.
Follow #226 into #227 and #232; #230 needs #227 and #229, #231
needs #225 and #229. Join #230, #231, #232 and #342 at a **new** #233 review.
Reconcile P2 identities, fields and ranking including #239 + #242 → #320;
all of #243–245 must clear before a **new** #246 review.

[#246](https://github.com/ZombieIce/PrajnaTrade/issues/246) checks the offline
installed path, negative cases and preparation plan, not real-data readiness.
For [#247](https://github.com/ZombieIce/PrajnaTrade/issues/247), require the
complete licensed two-date B sample, reviewed isolated version, guide and
organizer's real `prajna-data` / `prajna-universe` smoke before inviting the
user. The user initiates real acquisition via PrajnaData in another clean
workspace. No hand-built catalog or preloaded answers. Report authorized
reuse separately from actual transfer. Escalate baseline differences rather
than fitting the result. #247 gates #259, not #250; independent technical
work still needs its own prerequisites, scope and authorization.

## #218 delivery gates

Use the [review and acceptance record](review-acceptance.md) for each capability.

- One independently testable behavior per PR. Combine related tickets
  only when all prerequisites hold; split for rollback, concurrency or
  review risk. Start an isolated branch and `.worktrees/<unique>` from the
  verified integration SHA. Target `codex/issue-218-v2` by PR only, never
  push directly to integration or main. Use `Refs` for #218 and actual
  responsibility tickets. Record base/head, producer, public Skill or CLI,
  consumer, positive/negative reproduction, regressions, risks and gaps.
- After self-checks, independent review and existing [CI](ci.md) can run
  concurrently. Keep current required checks and approvals. Use a fresh
  reviewer independent of implementation to check the diff and user path. Recheck
  changed heads, findings and affected behavior; expand if risk grows.
  Reconcile a moving target against the actual merge result. No integration
  with unresolved blockers, stale evidence or failed checks. Record merge
  SHA and integration regression. An Agent report is not repository approval.
- Stage and overall reviews require two fresh independent non-implementers
  on the same fixed SHA, Standards and Spec in parallel. After fixes via PR,
  reconfirm both on the new SHA. Track both conclusions in the review ticket
  and #317 within write authority. Feature review cannot replace them.
- Only the user decides #247, #273, #297 and #316. The first three hold
  #259, #286 and #306 respectively and affected successors, not every
  independent task. Before #297, lifecycle testing uses only independently
  authorized isolated examples, never user Validation data or real admission.
  #315 covers the entire main-to-candidate diff and A–I; it opens only
  #316. A changed final SHA requires overall review and final experience
  again. Keep #317 Draft and #218 incomplete until explicit #316 clearance.
  Ready, merge to main and release each still need actual authorization.
  Never auto-close human tickets; reconcile historical closing references
  and the technical-ticket allowlist before final integration.
