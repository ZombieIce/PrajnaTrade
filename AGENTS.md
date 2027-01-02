## Start or resume engineering

Read the [current queue](https://github.com/ZombieIce/PrajnaTrade/issues/218)
and the owning issue before claiming work. Follow the
[Cloud and Mac handoff](docs/agents/issue-tracker.md) for ownership, test scope
and what may leave the Mac. A clean Cloud checkout needs no private task sheet.
When the user directly assigns this Cloud session to implement an issue, it
owns that scope and can develop and run synthetic tests without a local Dot
acknowledgment. Check for overlapping work first. Open a Draft PR targeting
`main` when the assignment covers repository writes. A status inquiry grants
no such authority. Independent review, CI and release permissions still apply.

## Start with shipped capabilities

Before discussing features, writing specs, filing issues or planning work, read
[the capability guide](docs/CAPABILITIES.md) and check subsequent main changes.
Identify the existing user path, supported inputs, verified outcome and smallest
remaining gap. Reuse existing names and entry points. Every change landing on
main must update the guide and its log in the same PR, including a scoped
no-change entry for internal work. Follow [delivery ownership](docs/agents/delivery.md).

The project lead handles documentation directly, including Specs, issues,
standards, task sheets and documentation-only PRs. No Dot handoff is needed.
Dot coordinates product engineering. Use the [ownership rules](docs/agents/delivery.md#execution-ownership)
for mixed changes and user-assigned specialist work.

For Prajna Data, check [personal research and reuse](docs/agents/delivery.md#personal-research-and-data-reuse)
before adding preparation or permission steps. For the [four-module target](docs/architecture/v2-overview.md#four-module-target),
check [reuse and retirement](docs/agents/delivery.md#personal-research-and-data-reuse)
in every batch. Preserve active research and recovery until a separate cutover decision.

## Single-package rebuild

For [#488](https://github.com/ZombieIce/PrajnaTrade/issues/488) Step 1, use
[ADR 0007](docs/adr/0007-v3-unified-strategy.md) for synthetic contract tests.
Keep the current package intact until a separate implementation decision.

Follow [#414](https://github.com/ZombieIce/PrajnaTrade/issues/414#四模块最小架构)
and [the retirement checks](docs/agents/review-acceptance.md#four-module-review).
Keep Data, Factor, Engine and App in one product package, `src/prajna`.
Use the [takeover criteria](https://github.com/ZombieIce/PrajnaTrade/issues/414#单包业务接管验收).
The development lead coordinates shared changes. Assign only affected modules.
Reuse working algorithms, existing entry points and ingestion evidence.
Use focused tests while developing. The lead verifies the integrated package
once and reuses unaffected development-window results under the review rules.
Keep named research to one step within coverage. Leave active installations,
accounts and scheduled work untouched until a separate cutover decision.

## Agent skills

### Engineering delivery
Apply the [eight assignment requirements](docs/agents/delivery.md#assignment-checklist)
to every handoff, subtask, resumption, fix and reassignment. Reuse the same
record for acceptance and delivery.
For a delivery goal (e.g. “推进至 #247”), resumption or Dot handoff, start with
[prajna-deliver](.agents/skills/prajna-deliver/SKILL.md). For implementation,
review and PRs, read [project delivery rules](docs/agents/delivery.md) before
using generic workflows. In every plan and review (including re-review), state
**个人研究**: what changes for the researcher, what happens at ingestion versus
each run, and what the evidence proves or leaves unverified.

### Issue tracker
Use the owning issue for scope, handoff and acceptance. Link the PR there.

### Triage labels
Use the canonical labels `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, and `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs
Use the single-context root [glossary](GLOSSARY.md) and [ADR index](docs/adr/README.md). See `docs/agents/domain.md`.

## Context

- V1 and V2 references describe prior installations and recovery. New work follows #414.
- **Tests:** [docs/agents/testing.md](docs/agents/testing.md) — how the suite is run and what each test file covers.
- **Standards:** [CODING_STANDARDS.md](CODING_STANDARDS.md) — review judgement calls; mechanical rules live in ruff/CI.
- **Worktrees:** [docs/agents/worktrees.md](docs/agents/worktrees.md) — parallel worktree workflow.
