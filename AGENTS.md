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
GitHub Issues are the source of truth for specs and development tickets. See `docs/agents/issue-tracker.md`.

### Triage labels
Use the canonical labels `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, and `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs
Use the single-context root [glossary](GLOSSARY.md) and [ADR index](docs/adr/README.md). See `docs/agents/domain.md`.

## Context

- **V2 Architecture:** [docs/architecture/v2-overview.md](docs/architecture/v2-overview.md) and [ADR 0004](docs/adr/0004-v2-architecture-and-boundaries.md) with [ADR 0005](docs/adr/0005-v2-observed-daily.md) for #196 observed daily only and [ADR 0006](docs/adr/0006-v2-calendar-migration.md) for new #218 consumers — `src/prajna_core/` Strangler-Fig layout, ML4T + `a-stock-data` boundaries, and three-directory isolation.
- **V2 Contracts:** [docs/contracts/README.md](docs/contracts/README.md) — cross-module logical contracts.
- **Legacy V1 Architecture (Frozen):** [docs/agents/architecture.md](docs/agents/architecture.md) — frozen `src/prajnatrade/` modules, trusted stores, and v1 CLI flows (no new V2 features).
- **Tests:** [docs/agents/testing.md](docs/agents/testing.md) — how the suite is run and what each test file covers.
- **Standards:** [CODING_STANDARDS.md](CODING_STANDARDS.md) — review judgement calls; mechanical rules live in ruff/CI.
- **Worktrees:** [docs/agents/worktrees.md](docs/agents/worktrees.md) — parallel worktree workflow.
