# V2 Architecture Overview

> Authoritative design rationale lives in [ADR 0004](../adr/0004-v2-architecture-and-boundaries.md). Contracts live in [docs/contracts/README.md](../contracts/README.md). Legacy v1 internals (`src/prajnatrade/`) are documented in [docs/agents/architecture.md](../agents/architecture.md) and are **frozen**.

## 1. Three-Directory Physical Isolation & Process Identities

```text
1. Public Platform Repo (PrajnaTrade/, Public Git)
   ├── src/prajna_core/            # Strangler-Fig V2 platform modules
   ├── src/prajnatrade/            # Frozen V1 reference & verified A-share engine
   ├── examples/strategies/
   │   └── demo_template/        # Synthetic-only template strategy for CI & docs
   ├── .github/skills/             # Project skills (frozen V1 prajnatrade-research/ + V2 prajna-define/research/data/retro)
   │                               # Upstream ml4t-* & a-stock-data reside in user/env skills outside repo
   └── docs/ & tests/

2. External Private Strategy Workspace (PrajnaStrategies/, --strategies-root)
   └── <strategy_id>/              # Optional private Git; never in PrajnaTrade/
       ├── manifest.yaml           # DataRequirement, universe, benchmark, plugin ref
       ├── strategy/               # Python strategy code (sealed by Release digest)
       ├── config/                 # Parameter presets
       ├── tests/                  # Strategy unit tests
       └── releases/               # Immutable Release metadata pointers

3. External Private Data & Research Boundaries (outside Git)
   ├── [Trusted Identity Only] PrajnaData/
   │   ├── market_data/            # Raw evidence, fetch credentials, full Parquet Builds
   │   ├── trusted_store/          # 30% Trailing payloads, quota ledger, receipts, releases
   │   ├── shadow_ledgers/         # <strategy_id>/<release_id>/shadow.sqlite + Global HTML
   │   └── knowledge/store/        # Canonical SQLite DB, WAL, backups (authorized intake writer only)
   └── [Discovery Identity Accessible] Materialized Dev View & Research Workspace
       ├── dev_snapshots/          # Materialized 70% Dev-only projections (strips build_id, trailing_hash, full-interval quality)
       ├── research_runs/          # Raw Discovery artifacts, curves, reports per strategy (RW)
       └── knowledge/published/    # Closed read-only E0–E2 Recall projection (cannot write/forge store)
```

> **Identity & permission matrix (`mode 0700` alone is not isolation):**
> - **Trusted Orchestrator Identity:** Owns `PrajnaData/` (`market_data/`, `trusted_store/`, `shadow_ledgers/`, `knowledge/store/`, credentials), materializes `dev_snapshots/`, slices declared `warmup_sessions` / `history_requirements` for Validation and Shadow cold starts, enforces quotas, and emits `RedactedEvidenceSummary`.
> - **Authorized Knowledge Intake Writer:** Validates `artifact_ref` under `research_runs/` and its digest before appending E0–E2 proposals to `knowledge/store/` and atomically refreshing `knowledge/published/` (Discovery tools and `prajna-retro` submit proposals only).
> - **Discovery Research Identity:** `dev_snapshots/` (RO, no trailing hashes/build IDs), own `research_runs/` (RW), `knowledge/published/<scope>/<data_kind>/` (RO `E0–E2` Recall for the one authorized partition — cannot access `knowledge/store/` DB/WAL/backups or write/forge trusted `E3/E4`); raw evidence, full Builds, `trusted_store/`, `shadow_ledgers/`, and credentials are **DENY**.
> - **Restricted Plugin Execution Identity (Load-Time & Run-Time):** Receives allowed session inputs and orchestrator-injected cold-start warmup windows only (code identity is computed purely from bytes/AST without execution; parameter normalization and execution run restricted, fail-closed without fallback); cannot read `PrajnaData/` or write directly to `research_runs/` / `knowledge/` (sealing proves code integrity, not privilege inheritance).

## 2. Strangler-Fig Core (`src/prajna_core/`) & Dependency Rules

| Subpackage | Responsibility | Reuse / Boundary |
| --- | --- | --- |
| `src/prajna_core/contracts/` | Pure schema & validation types (`DataRequirement`, `DataSnapshot` / `DevDataProjection`, `StrategyManifest`, `StrategyCodeIdentity`, `StrategyDecisionContract`, `CandidateDigest`, `ValidationReceipt`, `StrategyRelease`, `ShadowResult`) | Zero internal business logic; `RedactedEvidenceSummary` concrete vocabulary finalized in `P1-T6`; Batch 2 follows `#155` v0 |
| `src/prajna_core/data/` | Pool union/dedup, incremental sync orchestration, quality checks, single-cut 70/30 Development materialization | Reuses `local_data.py` Parquet Build & provenance kernel via `legacy_v1` |
| `src/prajna_core/adapters/` | `legacy_v1.py` (sole bridge into `src/prajnatrade/`), `a_stock_data.py`, `ml4t_research.py`, and runtime decision adapters (ML4T Backtest + PrajnaTrade A-share; Phase 6 ML4T Live) | **Hard wall:** only `legacy_v1.py` may import `prajnatrade.*`; `src/prajnatrade/` never imports `prajna_core.*` |
| `src/prajna_core/market/` | Market-specific rules (A-share trading status, `ADR 0002`/`0003`, whole-lot rules; future Crypto rules) | Whole-lot sizing allowed for `cn_*` (including `cn_etf`), rejected for `crypto_*` |
| `src/prajna_core/governance/` | Single-cut 70/30 Formal Trailing Validation gate, pre-validation `CandidateDigest` freeze, post-admission `StrategyRelease` freeze, `(direction_id, trailing_sessions)` atomic quota, `E3/E4` redaction | Wraps/evolves `research_loop.py` + `plugins.py` without `Final Holdout`; forbids legacy `round detail` reuse; external plugins load/run in restricted identity |
| `src/prajna_core/registry/` | External Strategy Package loader (`--strategies-root`), manifest validation, bytes/AST `StrategyCodeIdentity`, release registry | Never scans `PrajnaTrade/` for private strategies |
| `src/prajna_core/knowledge/` | `Recall / Record / Reflect / Revise` API over `PrajnaData/knowledge/store/` + `knowledge/published/` (SQLite index + derived Markdown cards) | Writes via authorized intake writer only; Discovery default `Recall` strictly `E0–E2` on `published/`; `E3/E4` disabled until `P1-T6` ships |
| `src/prajna_core/scheduler/` | Batch daily orchestration: requirement merge → shared sync → failure-isolated strategy runs | Phase 2–4 deliverable; no 24/7 per-strategy daemons for A-share daily |
| `src/prajna_core/shadow/` | Per-release ledger driver, `ShadowResult` emitter, Global Shadow static HTML generator | Phase 2–4 deliverable; decoupled from `shadow.py` vs `ml4t-live` via `ShadowResult` |

CI enforces editable + wheel out-of-repo import tests, zero circular imports inside `prajna_core`, zero `prajnatrade -> prajna_core` imports, and zero `prajna_core -> prajnatrade` imports outside `src/prajna_core/adapters/legacy_v1.py` (verified with negative absolute, relative, and reverse-import fixtures).

### Phase 1 provider sync

`prajna_core.data.requirement_sync.sync_requirements(root, requirements, source,
collected_at=..., price_provider="tencent")` merges compatible `DataRequirement`
objects into a sorted symbol/kind union and the enclosing history interval.
Phase 1 supports daily, unadjusted execution Builds for `cn_etf` and
`cn_a_share_main_board`; incompatible markets, frequencies or price bases and
fundamentals are rejected before acquisition. `price_provider="tdx"` explicitly
selects the HTTP daily ZIP packages. Neither route silently changes vendors or
shortens the requested interval.

`source` is a trusted schema-version-1 supporting archive (`schema_version`,
`data_kind`, `stock_pool`, `evidence`) in the existing V1 input layout. Its pool
must match the merged universe. It supplies independently confirmed exchange
calendars, listing/profile and per-session security status, plus issuer action
and no-event coverage evidence; it cannot supply competing price archives.
Dividend observations require an explicit `source_role`; issuer dividend and
share-adjustment terms require `original_path` pointing to archived announcement
bytes. Vendor dividend pages and announcement titles/links do not establish
entitlements or complete no-event coverage.

Original provider responses, selected/rejected endpoint decisions and the merged
requirement are archived by hash and linked to the Build by a V2 acquisition
record (`provider_builds/<build_id>.json`, read with
`prajna_core.data.provider_build.provider_acquisitions(root, build_id)`). The
V2 writer in `prajna_core/data/provider_build.py` reaches V1 storage only through
public primitives re-exported by `adapters/legacy_v1.py`; the Build manifest and
identity stay in the unchanged V1 content-v1 layout. Tencent lots are normalized to
shares without inventing turnover; TDX retains exact share volume and CNY amount
in archive evidence. ETF Sina qfq/hfq `s/u` factors are archived separately and
cross-checked against trusted actions, never substituted for execution OHLC.
Missing bars need independent suspension evidence; incomplete full-window
coverage fails before publication and leaves `current` unchanged.

`prajna_core.data.provider_build.rebuild_provider_build(source_root, replay_root, build_id)`
reconstructs into a separate root from the frozen manifest, acquisition record and
content archives, without source Parquet tables or network access. It first
reproduces the Build in a private scratch root and publishes into `replay_root`
only when the regenerated manifest/table hashes are identical. Builds retain the existing V1 Parquet layout and
Snapshot export; Shadow feed export remains ETF-only. Hermetic tests use invented
provider-format transport responses and pinned audit fixtures, not live-market
acceptance evidence.

### Automatic ETF history

`python -m prajna_core.data plan|sync|rebuild|discover` (`prajna-data` when
installed) is an operator entry point for one confirmed `prajna-define` package
(`cn_etf`, unadjusted daily, `history_range: auto`). `plan` is read-only and
identifies unresolved history without browsing private data or making market
calls. `sync --strategy <id>` resolves listing dates, exchange calendars and
authoritative halt/action coverage, then acquires the missing unadjusted
Tencent history and corroborates actions with archived Sina factors. An
explicit `--supporting-archive` still selects the strict archive-backed route.
Unrecognized or incomplete venue evidence fails closed with source, market,
and date context rather than implying normal trading. The 15:31 Shanghai
settled boundary is independent of delayed vendor publication.

Each instrument retains its own history. The shared strategy snapshot uses
the intersection of evidenced sessions, and the Development projection is
one 70/30 cut. Verified price ranges and factor receipts are tracked in the
trusted data lake by provenance and data kind. Reports distinguish retryable
transport failure, pending publication, missing or zero-volume observations,
confirmed suspension, provisional valuation, suspect quotes and blocking
evidence conflicts. No fake bar, price-band or positive-volume observation
is manufactured. A V2 actual-open row requires a trustworthy unadjusted opening
trade and positive volume, with no contradictory venue evidence. If a halt
notice's historical availability is unverified, its retrospective status is
kept in the trusted Build, not backdated into Development inputs.

Ready syncs publish immutable Parquet tables under
`market_data/auto_history/builds/<build_id>/` in the same external evidence
lake. The automatic policy's manifest is intentionally distinct from the
frozen V1 Build format: it permits explicit retained unknown sessions. Both
market and authority originals are linked to content-addressed evidence; the
Build, table bytes, archive references and strategy snapshot are checked before
use. `prajna-data rebuild --build <id> --replay-data-root <separate-path>`
recomputes the Build and snapshot from that archive without network access.

`strategy_snapshot(data_root, build_id)` verifies and opens the trusted
A-share input. Use an after-close signal cutoff at or after 15:31. An observed actual open
can be replayed without inventing a price band, but a nonzero simulated
slippage fill requires dated band evidence.
`value_unknown_sessions(equity_curve, valuation_marks)` applies provisional
marks only to already-held positions; no orders, cash or price series change.
Development exposes marks only when both the date and the source observation
are inside its cut. `discover` uses the existing macOS OS isolation, with only
the selected Development snapshot, the matching published Recall partition,
and its own writable research-run directory. Raw evidence, full history and
Trailing are not mounted. Synthetic loopback fixtures establish workflow
coverage only, not the current production-provider response shapes or a
real five-ETF acceptance result.

## 3. Six Core Modules & Skills Boundary

1. **Research Layer:** Reuses native `ml4t-*` skills (`ml4t-strategy-workflow`, `ml4t-research-operator`, `ml4t-engineer`, `ml4t-diagnostic`, `ml4t-backtest`). Custom skills stay minimal:
   - `prajna-define`: pool/frequency confirmation, read-only feasibility preview and a Registry-valid cash-only starter with `history_range: auto`; optional editable brief, no manual dates or warmup. Acquisition resolves automatic history before sync; Define does not access market evidence.
   - `prajna-research`: orchestration (uses minimal read-only `E0–E2` Recall on `knowledge/published/` once shipped — explicitly disabled/no-op until then; 70% Development-only scope, route to `ml4t-*`, run Dev-segment A-share rule precheck via unified decision adapter, hand off frozen `StrategyCodeIdentity` submission to Validation). Coexists cleanly beside frozen V1 `.github/skills/prajnatrade-research/`.
   - `prajna-data`: `DataRequirement` declaration in `manifest.yaml`, deterministic sync/slice commands, capability-gap reporting (no ad-hoc scraping).
   - `prajna-retro`: submits proposals to the authorized knowledge intake writer (`Record / Reflect / Revise`); never writes `knowledge/store/` directly, never reads operator `ShadowResult` or legacy `round detail`, and accepts `E3/E4` feedback exclusively from the trusted `RedactedEvidenceSummary` entrypoint (disabled until that entrypoint ships).
2. **Shared Data Lake:** Deterministic `a-stock-data` + existing `market_provider.py`/`etf_acquisition.py` adapters feed `local_data.py` content-addressed Parquet Builds (enforcing `#153` Eastmoney `/ 10` dividend normalization, unit normalization, `price_basis` canonicalization, raw-vs-factor separation, full `history_range` coverage verification, and TDX missing-package error handling); `ml4t_research.py` consumes materialized 70% Development-only views; `export-snapshot` / `export-shadow-feed` serve Validation and Shadow (note `local_data.py` `export-shadow-feed` currently supports `cn_etf` only; dividend-stock Shadow feeds belong to Phase 3).
3. **Strategy Packages:** Self-contained directories in `PrajnaStrategies/<id>/` implementing the pure JSON-serializable `StrategyDecisionContract` (`decide(context, strategy_state, params) -> (DecisionIntent, next_strategy_state)`) so the same decision logic produces identical daily `(DecisionIntent, next_strategy_state)` under the same `StrategyCodeIdentity` across ML4T Discovery, PrajnaTrade Formal Validation, A-share Shadow (`shadow.py`), and future Phase 6 `ml4t-live` (fill/accounting outcomes follow each engine's rules, with PrajnaTrade as sole A-share authority). Trusted orchestration freezes `CandidateDigest` before Validation and `StrategyRelease` only after Human Admission; external plugin loading, parameter normalization, and execution always run inside the restricted plugin identity.
4. **Research Knowledge Base:** Platform-wide personal memory in external `PrajnaData/knowledge/` (v0: SQLite canonical index/revisions + auto-derived read-only Markdown finding cards, default automated Discovery `Recall` limited to `E0–E2`); raw trailing curves and daily ledger details never leave the trusted boundary (`trusted_store/` and `shadow_ledgers/`).
5. **Strategy Manager (Phase 2–4):** Scans enabled Strategy Packages, merges compatible `DataRequirement`s, runs shared sync once, dispatches isolated Shadow updates, and isolates per-strategy failures.
6. **Global Shadow (Phase 2–4):** Aggregates `ShadowResult` read models (`strategy_id`, `release_id`, `scope`, `data_kind`) across active releases into static zero-asset HTML (`overview_report.py` / `tracking_dashboard.py` lineage). Real-money execution is disabled.

## 4. ML4T Stages ↔ PrajnaTrade Governance & Evidence Tiers

| ML4T Workflow Stage | PrajnaTrade Stage & Tier | Access & Enforcement |
| --- | --- | --- |
| 1. Hypothesis | Discovery (`E0`) | Open to Agent + Human; recorded in Knowledge Base |
| 2. Data | Shared Data Lake (`70% Development`, single cut) | Deterministic sync; Discovery identity reads materialized Development view only (never stacked on 60/20/20) |
| 3. Features / 4. CV & Diagnostics (Gates 1–4) / 5. Backtest | Discovery (`E1`–`E2`: CPCV, DSR, SHAP, cost & ablation) | Agent iterates freely with ML4T inside materialized 70% Development view |
| Gate 5: OOS Holdout | **Formal Trailing Validation (`E3`, 30% Trailing)** | **Programmatic hard boundary:** trusted orchestrator reads `trusted_store/`, freezes **`CandidateDigest`**, enforces per-direction overlapping-interval atomic debit-before-read quotas, injects Development prehistory warmup (scoring starts Trailing Day 1) into **restricted plugin identity**, emits bound receipt + redacted summary; **`StrategyRelease`** freezes only after Human Admission |
| 6. Paper Trade | **Human Admission → Shadow Live (`E4`)** | **Programmatic hard boundary:** engine-by-market (`shadow.py` for A-share Phases 2–5; `ml4t-live` reserved for Phase 6 Crypto), isolated per-release SQLite ledger on verified live feeds with orchestrator-injected historical warmup |
| 7. Live | **Disabled** | Real broker orders prohibited |

Typed A-share comparison (`prajna-data discover --strategy ...`) requires a
versioned Development execution-evidence projection. A normal data sync
materializes the current format from verified sources; it does not rewrite
older artifacts or prior receipts. Historical projections remain readable for
research, but missing status, opening or action evidence is not inferred from
their schema. The current projection retains relevant negative execution
evidence even when opening price bands are not required. It carries only
partition-local availability proof, never the trusted archive identifiers.
A dividend notice first verifiably available after the split is kept on the
Trailing side even when its original publication date precedes the split.
