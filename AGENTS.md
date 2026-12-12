## Agent skills

### Issue tracker
GitHub Issues are the source of truth for specs and development tickets. See `docs/agents/issue-tracker.md`.

### Triage labels
Use the canonical labels `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, and `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs
Use the single-context root `GLOSSARY.md` and `docs/adr/` layout. See `docs/agents/domain.md`.

## Context

- **V2 Architecture:** [docs/architecture/v2-overview.md](docs/architecture/v2-overview.md) and [ADR 0004](docs/adr/0004-v2-architecture-and-boundaries.md) with [ADR 0005](docs/adr/0005-v2-observed-daily.md) for #196 observed daily only ([conflict index](docs/adr/README.md)) — `src/prajna_core/` Strangler-Fig layout, ML4T + `a-stock-data` boundaries, and three-directory isolation.
- **V2 Contracts:** [docs/contracts/README.md](docs/contracts/README.md) — cross-module logical contracts.
- **Legacy V1 Architecture (Frozen):** [docs/agents/architecture.md](docs/agents/architecture.md) — frozen `src/prajnatrade/` modules, trusted stores, and v1 CLI flows (no new V2 features).
- **Tests:** [docs/agents/testing.md](docs/agents/testing.md) — how the suite is run and what each test file covers.
- **Standards:** [CODING_STANDARDS.md](CODING_STANDARDS.md) — review judgement calls; mechanical rules live in ruff/CI.
- **Worktrees:** [docs/agents/worktrees.md](docs/agents/worktrees.md) — parallel worktree workflow.
