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

## Execution ownership

Use the current division of work in the body of #350, even after closure.
It covers product, engineering, CI, documentation and all reviews, from
feature PRs through first release, stage and overall clearance. The special
assignments for #346, #350 and #400 ended. Their records are evidence only.

- **User:** decides business tradeoffs and manual acceptance. Only the user
  can accept the exact candidate and authorize Ready and merge into main.
  Publishing needs separate permission. Non-Dot execution requires the
  user to open a separate session and explicitly specify the task and
  boundaries. Record that scope at handoff to prevent overlap.
- **Project lead (主 Agent):** sets architecture, priorities and scope.
  Send execution goals only to Dot, never directly to workers. Read status
  and evidence, consolidate findings and make the final technical decision.
  Do not execute work, verify CI or conduct independent reviews. Request missing
  evidence through Dot. Technical decisions do not grant permission.
- **Dot:** sole execution coordinator. Assign subagents for research, PoCs,
  implementation, reproduction, tests, evidence, trial preparation and
  independent reviews. Manage PRs, track CI, verify the actual tested
  candidate and post-merge regression, and return the evidence. Organize
  rechecks for fixes, base drift, candidate changes and review disagreements
  under the [delivery gates](#delivery-gates).

## Assignment checklist

### 每次派工、接单和验收必核的八条

总工派给 Dot、Dot 拆给执行者、续办、修复和改派均适用。派工人写清目标与边界，接单人开工前对照实际入口逐条核对，交付时在原任务上回填实证与差距。子任务可引用父单的具体结论，只补差异。无关项写明原因，不能用八个勾或“沿用全部”代替判断。

| 项 | 派工与交付要回答的问题 |
|---|---|
| 1 业务目标 | 用户从哪个入口完成什么操作？给出可观察的成功结果和必须拒绝的情况。 |
| 2 复用要求 | 已有哪个模块、数据版本、接口或验收证据可用？新增部分只补哪项缺口？ |
| 3 架构边界 | 哪个模块、哪位负责人负责读写？谁只消费？明确不能改动的范围，禁止另建重复链路。 |
| 4 复杂度限制 | 选择能验证目标的最小改动。新增持久副本、通用机制、重复发布或人工步骤前，说明现有路径为何不足和代价。 |
| 5 真实验收 | 尽早通过正式入口做最小获准实测。分列合成、真实与未验；受阻时写明缺什么、谁处理，继续无关工作。 |
| 6 性能要求 | 分开入库一次、首次使用、增量、重启和复读。列适用的耗时、传输、正文及元数据读写、结果一致性；不以局部提速代替全程。 |
| 7 自主权限 | 明确可自行处理的修复、测试和恢复，以及停止条件。有效范围内不重复请示；缺权、撤回或耗尽不得绕行。真实留出、账户、合入和发布沿用原决定边界。 |
| 8 个人研究 | 写清原步骤、改后步骤、等待与手工操作增减及必要性。已有覆盖不重取、重洗、重登、重切或要求手工制包，保留现权、完整性、时点和留出隔离。 |

缺项由派工人和接单人用现有证据补齐；只有影响方向、权限或不可逆动作的缺口才暂停对应部分。总工审设计、重复建设与最终用户结果，Dot 负责工程组织、技术选择与交付证据。沿用已有独立评审，不新增审批、会签或固定等待。

## Personal research and Data reuse

Apply [the agreed scope](https://github.com/ZombieIce/PrajnaTrade/issues/414#prajna-data-架构精简定稿) and
[acceptance criteria](https://github.com/ZombieIce/PrajnaTrade/issues/430)
within the existing checklist. Record what the researcher can do now and
which changes still need implementation.

- Reuse existing Data versions, preferences, readers and result stores.
  Identify the missing fact before adding any storage or asking the user
  for a new decision. Avoid repeated preparation, technical IDs and
  artificial time limits within the same effective scope.
- Separate checks performed at ingestion from live checks at read and commit.
  Show that changing parameters, members or dates within coverage preserves
  source limits, protected dates, decision times and reproducibility.
- Measure direct execution through saved, readable output and process exit,
  including waits. Report optional preview, opening an existing report and
  detailed verification separately. Compare equivalent inputs and ledgers.
  Separate synthetic, real and unverified results.

## Current delivery: ETF research

Read [#414](https://github.com/ZombieIce/PrajnaTrade/issues/414), the assigned
capability, current native dependencies, owners and remote main before resuming.
Use the current [#218 order](https://github.com/ZombieIce/PrajnaTrade/issues/218)
and the assigned issue for sequencing. #415 records preview delivery and
outstanding evidence. Each review includes 个人研究 under #350, covering
user steps, ingestion versus run work, checks performed and remaining gaps.
No long-lived integration branch or separate review ticket. The later stages need their own assignments. Keep #413 Draft and
out of this work. Do not infer any permission to download, retain, validate,
trade or publish from the technical plan.

Use the current issue bodies. Earlier plans, comments, test names and archived
checklists cannot assign work or confer authority. See the
[named ETF boundary](../architecture/v2-overview.md#named-etf-data-reuse).
Report the usable result, evidence gap, actual blocker and next action.

For each stable-version PR require independent Standards and Spec reviews
in separate contexts plus full CI, exact candidate/tree verification and
post-merge main regression. The user alone authorizes Ready and merge
for a particular candidate. Record the two user decisions on #414: M1
Research Preview and M2 Stable candidate. Engineering evidence and each
human verdict are distinct; M1 is not a prerequisite for P0 engineering
delivery or independent later work. Retain the original #247/#297 verdicts.

## Historical #218 restoration only

<details>
<summary>Original migration and isolated W1 exercise. No current assignments.</summary>

The following schedule and W1 exercise describe the original release, **not**
the current queue. Consult them only to reconstruct that delivery.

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

### W1: 推进至 #247

For an authorized W1 test only: Dot gives a fresh session in this checkout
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

</details>

## Delivery gates

Before scoping a feature, compare the [capability guide](../CAPABILITIES.md)
with current main. Describe the user task, reusable workflow, verified data
scope, remaining gap and smallest user-visible acceptance case.
For every PR into main, Dot updates affected sections and adds one log entry
in the same PR. For unchanged behavior, record what was checked and why
there is no capability change. Independent review checks the claims against
the candidate and distinguishes synthetic evidence from real use. Dot
confirms the record against the landed tree after merge. Include changes
from any intermediate integration branches. Keep private artifacts local.

- Group implementation, tests and guidance by independently useful behavior.
  Usually one to three PRs per capability. Split for review, rollback or
  conflict risk. Track internal tasks on the capability. Keep independent
  reviews on the PR and the capability. No extra review issues.
- Use an isolated branch and worktree from the verified remote target.
  Since #317 merged, use short reviewed PRs to `main`. Never push directly. Integration-only permission ends at
  the switch. Use `Refs` and check historical closing directives.
  Verify current merge authority for the specific task. The original
  #391/#392 batch grants no authority for other work. Verify all gates on
  the current candidate and serialize merges.
- Start independent review and [CI](ci.md) together after self-checks.
  Reviewers must be independent of implementers. Ordinary PRs use one
  combined review. High risk, uncertain impact and formal candidates
  require two reviewers in separate contexts on the same SHA (Standards
  and Spec), full CI and focused evidence. Recheck affected changes
  after fixes, widen review if scope grows and repeat both independent
  reviews and full CI for every changed formal candidate. Preserve all
  required approvals. Agent reviews do not grant native approval.
- Verify the actual merge candidate, tree and target regression. Keep
  required checks intact. Record readiness or the precise blocked step.
  Only close a capability after all applicable checks and real-data
  requirements pass. Never close a human decision automatically.
- Apply [W7](review-acceptance.md) for first integration and final project
  clearance. Preserve permission boundaries for Validation and Shadow.
