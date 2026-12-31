# PrajnaTrade architecture

The single-package repository implements Data, Factor, Engine and App under [`prajna`](../../src/prajna/). For the operator path use the [current README](../../README.md). Existing V1/V2 installations and the independent daily catalog remain separate. The design and pinned-installation descriptions below do not authorize migration, a provider call, new exposure or a live account.

## Scope and transition

- **Installed workflows.** Check the [capability guide](../CAPABILITIES.md) and
  the installed version. [#430](https://github.com/ZombieIce/PrajnaTrade/issues/430)
  covers maintenance and recovery of existing ETF storage only. Existing grants, fixed cycles, reports
  and accounts stay with their original environment.
- **Independent daily catalog.** [#471](https://github.com/ZombieIce/PrajnaTrade/issues/471)
  uses TDX daily packages for incremental updates and Quark for history and
  independent reconciliation. Stock layout B uses monthly files with daily
  row groups and shared exact reads for small pools. This does not switch the
  existing ETF, minute or dashboard paths.
- **Ordinary dashboard.** [#454](https://github.com/ZombieIce/PrajnaTrade/issues/454)
  and [#418](https://github.com/ZombieIce/PrajnaTrade/issues/418) specify Tencent
  intraday marks and Tencent / Tonghuashun close checks. No new BaoStock
  requests, calendars, retries or fallback. Reuse authorized archives only.
  Local price tracking cannot establish formal Shadow qualification.

### Four-module target

[Spec #414](https://github.com/ZombieIce/PrajnaTrade/issues/414#四模块最小架构)
defines the business boundary. [#478](https://github.com/ZombieIce/PrajnaTrade/pull/478)
delivered one package for the four responsibilities. The
[workspace guide](../workspace-setup.md#single-package-workspace) describes
the installed entry point.

| Responsibility | Main implementation | What crosses the boundary |
|---|---|---|
| Data | [Intake](../../src/prajna/data/maintenance.py), [stock](../../src/prajna/stock_window.py) and [ETF](../../src/prajna/etf_window.py) windows | Versioned facts restricted to the selected dates, warm-up, symbols and fields |
| Factor | [Scores](../../src/prajna/factor.py) and [comparisons](../../src/prajna/features/comparison.py) | Visible values and fixed definitions. Future returns used for evaluation stay out of decisions |
| Engine | [Daily accounts](../../src/prajna/engine.py) and [execution](../../src/prajna/execution.py) | Fills, costs, positions, claims and closing balances for each account |
| App | [CLI and account state](../../src/prajna/app.py), [Validation](../../src/prajna/validation/) and [Shadow](../../src/prajna/shadow/) | Named operations, exposure records, restricted summaries and read-only board views |

For a named Development run the App resolves the study and checks its
current scope. Data reuses the admitted snapshot. Factor or the selected
strategy consumes the visible inputs. Engine applies the daily rules.
The App saves account progress separately from owner usage. A normal
`show` checks the binding and reads stored results. An explicit `audit`
also verifies history and inputs.

The [capability guide](../CAPABILITIES.md) separates real historical
Development runs from synthetic Validation and Shadow checks. A cutover
requires a separate decision. Preserve active accounts and unsettled items.
Prefer an explicit new account with an independent performance history.

#### Rules shared across stages

- Limit physical reads to admitted fields, symbols and sessions, including
  warm-up. Preserve missing values, field provenance and availability.
- Share fixed definitions. Reuse values within a stage only when inputs,
  revisions, timing, preprocessing and prior state match. A changed universe
  requires a new rank. Exclude labels and evaluation scores from decisions.
- Use one set of daily economic rules with independent accounts. Commit each
  open and close once. Check the prior state, reject conflicts and resume
  from a checkpoint. Settling a late order must not trigger another decision.
- Record Development exposure before publishing a slice. Apply business-date
  and visibility cutoffs. Record Validation usage separately before reading.
  Validation strategies receive restricted daily inputs without disk or network
  access. A renamed study, deleted report or restored account cannot renew
  first-use eligibility. Unknown exposure stays unknown.

## Archived V2 architecture

The remaining sections describe the prior installation and its design.
Use them for recovery and historical context. Paths under `src/prajna_core`
and the old setup commands apply only to that installation.

## Named ETF data reuse

See [personal ETF intake](../contracts/etf-personal-dataset.md) and
[ETF history](../contracts/etf-history.md) for the existing ETF workflow.

Prajna Data owns acquisition, coverage, calendars, normalization, corrections
and immutable versions of market and event facts. Compare the requested keys
with authorized holdings before transfer. Retain effective time, receipt and
first successful read separately. Publish corrections as new versions. A
provider batch, physical partition and research window may all differ.

Each consumer establishes its own admissible scope before opening any data.
The shared reader intersects the version, members, fields, sessions, necessary
warmup and as-of time with that scope. New personal ETF history combines source windows into an indexed member
file for each distinct member content. Append or correction publishes a new
file for each changed member. Other members retain their verified pins.
Original captures and signed source metadata remain available. Native daily
partitions retain their original checks on older sources. Resolve only required columns and
dates. An unsupported layout or missing fact must identify the affected range.
Never open protected rows to verify a different window.

| Consumer | Scope | Reuse and state |
|---|---|---|
| Factor | Open research range, necessary warmup and mature labels | Reuse field selection with Discovery. Pin definitions, parameters and dependencies. |
| Discovery | Frozen Development range | Reuse an admitted projection for the run. A new parameter set gets its own decisions and accounts. |
| Validation | Original candidate, authorized scoring days and adjacent warmup | Reuse physical selection and execution logic. Inspect and freeze do not open holdout prices. Record usage once and reopen the report without running again. |
| Shadow B | Independently permitted history and forward days | Bind ordered Data references once. Read the initial window when needed, then advance from committed state and new facts. Keep pending orders and the three ledgers separate from market data. |

One immutable observation can serve all three ledgers within an authorized
operation. Keep cash, positions, orders, fees and signals independent. Never
share a permission decision, protected observation or mutable strategy state
between stages. Check current authority, integrity, time and revocation at
the applicable read and commit boundaries. Existing versions must not require
a second history publication per account, phase or restart.

For personal price studies, use the existing dataset name. Preview is optional.
Match a supplied plan ID strictly. Reuse checked coverage within scope and
keep earlier holdouts protected. Ordinary viewing reads the saved result and
its controls. Explicit input verification and recomputation are separate.

For original Minimal ETF versions, Data checks the exact acquisition link,
receipt and native inventory once per day read. It opens only the two
requested partitions and projects selected columns after verifying the
complete object digests. A separately authorized B reference binds those
objects to independent facts and preserves the existing ledger interface.
For the daily route see [mode B](../contracts/named-real-forward-data.md#delayed-daily-simulation-mode-b).
The general observed Build workflow below retains its own contract.

## 1. Three-Directory Physical Isolation & Process Identities

```text
1. Public Platform Repo (PrajnaTrade/, Public Git)
   ├── src/prajna_core/            # Strangler-Fig V2 platform modules
   ├── src/prajnatrade/            # Frozen V1 reference & verified A-share engine
   ├── examples/strategies/
   │   └── demo_template/        # Synthetic-only template strategy for CI & docs
   ├── .github/skills/             # Project skills (frozen V1 prajnatrade-research/ + V2 define/data/discovery/validation/shadow; optional retro)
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
   │   ├── market_data/            # Raw evidence, fetch credentials, full policy-specific Builds
   │   ├── trusted_store/          # Validation 数据, policy-specific use records, receipts, releases
   │   ├── shadow_ledgers/         # <strategy_id>/<release_id>/<mode>/shadow.sqlite for observed
   │   └── knowledge/store/        # Canonical SQLite DB, WAL, backups (authorized intake writer only)
   └── [Discovery Identity Accessible] Materialized Dev View & Research Workspace
       ├── dev_snapshots/          # Materialized 70% Dev-only projections (strips build_id, trailing_hash, full-interval quality)
       ├── research_runs/          # Raw Discovery artifacts, curves, reports per strategy (RW)
       └── knowledge/published/    # Closed read-only E0–E2 Recall projection (cannot write/forge store)
```

> **Identity & permission matrix (`mode 0700` alone is not isolation):**
> - **Trusted Orchestrator Identity:** Owns `PrajnaData/` (`market_data/`, `trusted_store/`, `shadow_ledgers/`, `knowledge/store/`, credentials), materializes `dev_snapshots/`, slices declared `warmup_sessions` / `history_requirements` for Validation and Shadow cold starts, records observed use or enforces authority quotas, and emits `RedactedEvidenceSummary`.
> - **Authorized Knowledge Intake Writer:** Validates `artifact_ref` under `research_runs/` and its digest before appending E0–E2 proposals to `knowledge/store/` and atomically refreshing `knowledge/published/` (Discovery tools and `prajna-retro` submit proposals only).
> - **Discovery Research Identity:** `dev_snapshots/` (RO, no trailing hashes/build IDs), own `research_runs/` (RW), `knowledge/published/<scope>/<data_kind>/` (RO `E0–E2` Recall for the one authorized partition — cannot access `knowledge/store/` DB/WAL/backups or write/forge trusted `E3/E4`); raw evidence, full Builds, `trusted_store/`, `shadow_ledgers/`, and credentials are **DENY**.
> - **Restricted Plugin Execution Identity (Load-Time & Run-Time):** Receives allowed session inputs and orchestrator-injected cold-start warmup windows only (code identity is computed purely from bytes/AST without execution; parameter normalization and execution run restricted, fail-closed without fallback); cannot read `PrajnaData/` or write directly to `research_runs/` / `knowledge/` (sealing proves code integrity, not privilege inheritance).

## 2. Strangler-Fig Core (`src/prajna_core/`) & Dependency Rules

| Subpackage | Responsibility | Reuse / Boundary |
| --- | --- | --- |
| `src/prajna_core/contracts/` | Pure schema & validation types (`DataRequirement`, `DataSnapshot` / `DevDataProjection`, `StrategyManifest`, `StrategyCodeIdentity`, `StrategyDecisionContract`, `CandidateDigest`, `ValidationReceipt`, `StrategyRelease`, `ShadowResult`) | Zero internal business logic; `RedactedEvidenceSummary` concrete vocabulary finalized in `P1-T6`; Batch 2 follows `#155` v0 |
| `src/prajna_core/data/` | Pool union/dedup, incremental sync orchestration, quality checks, single-cut Discovery projection (70/30 for observed Builds) | Separate observed Builds; Phase 1 providers reuse `local_data.py` Parquet Build & provenance kernel via `legacy_v1` |
| `src/prajna_core/adapters/` | `legacy_v1.py` (sole bridge into `src/prajnatrade/`), `a_stock_data.py`, `ml4t_research.py`, and the native A-share decision adapter | **Hard wall:** only `legacy_v1.py` may import `prajnatrade.*`; `src/prajnatrade/` never imports `prajna_core.*` |
| `src/prajna_core/market/` | Market-specific rules (A-share trading status, `ADR 0002`/`0003`, whole-lot rules; future Crypto rules) | Whole-lot sizing allowed for `cn_*` (including `cn_etf`), rejected for `crypto_*` |
| `src/prajna_core/governance/` | Single-cut 70/30 Formal Trailing Validation gate, pre-validation `CandidateDigest` freeze, post-admission `StrategyRelease` freeze, observed overlap warnings or authority `(direction_id, trailing_sessions)` atomic quota, `E3/E4` redaction | Wraps/evolves `research_loop.py` + `plugins.py` without `Final Holdout`; forbids legacy `round detail` reuse; external plugins load/run in restricted identity |
| `src/prajna_core/registry/` | External Strategy Package loader (`--strategies-root`), manifest validation, bytes/AST `StrategyCodeIdentity`, release registry | Never scans `PrajnaTrade/` for private strategies |
| `src/prajna_core/knowledge/` | `Recall / Record / Reflect / Revise` API over `PrajnaData/knowledge/store/` + `knowledge/published/` (SQLite index + derived Markdown cards) | Writes via authorized intake writer only; Discovery default `Recall` strictly `E0–E2` on `published/`; `E3/E4` disabled until `P1-T6` ships |
| `src/prajna_core/scheduler/` | Batch daily orchestration: requirement merge → shared sync → failure-isolated strategy runs | Phase 2–4 deliverable; no 24/7 per-strategy daemons for A-share daily |
| `src/prajna_core/shadow/` | Observed release/mode ledger driver and `ShadowResult` projection | External one-shot scheduling; Global Shadow HTML remains a separate roadmap item |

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

For general observed daily definitions, the default is `observed_union`.
For named personal ETF datasets follow [the named intake contract](../contracts/etf-personal-dataset.md).
The [data skill](../../.github/skills/prajna-data/SKILL.md) describes the
shared archive, common coverage and frozen cycle. Even with explicit dates
a full-pool observed sync can create the first cycle. Changes to shared
coverage alone never recut it. An omitted date axis in archived evidence
still means `authority`; never silently reclassify an old Build.

#### Authority route only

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
are inside its cut. `prajna-discovery run` uses the existing macOS OS isolation, with only
the selected Development snapshot, the matching published Recall partition,
and its own writable research-run directory. Raw evidence, full history and
Trailing are not mounted. Synthetic loopback fixtures establish workflow
coverage only, not the current production-provider response shapes or a
real five-ETF acceptance result.

## 3. Six Core Modules & Skills Boundary

1. **Research Layer:** The default [workspace](../workspace-setup.md) registers these V2 skills:
   - [prajna-define](../../.github/skills/prajna-define/SKILL.md): preview defaults and their sources, confirm a cash-only starter. No market reads.
   - [prajna-data](../../.github/skills/prajna-data/SKILL.md): acquire evidence, disclose gaps and materialize Discovery 数据.
   - [prajna-universe](../contracts/universe.md): version independent pools and issue Discovery members. No strategy required.
   - [prajna-discovery](../../.github/skills/prajna-discovery/SKILL.md): compare variants on that projection. ML4T can support exploration.
   - [prajna-validation](../../.github/skills/prajna-validation/SKILL.md): authorized operator freeze, replay, report and human admission.
   - [prajna-shadow](../../.github/skills/prajna-shadow/SKILL.md): update an admitted simulated account. Keep replay separate from forward returns.

   `prajna-retro` is optional. Only authorized intake may write knowledge; no raw operator results. Frozen V1 `prajnatrade-research` is a separate entry point.
2. **Shared Data Lake:** The original provider exports and the observed daily Build are distinct. Both keep immutable provenance; neither a Discovery projection nor an observed quote certifies exchange completeness.
3. **Strategy Packages:** The same 策略代码 (strategy code) and explicit JSON state run under a restricted identity. The observed daily PrajnaTrade engine accounts for candidate and benchmark in all three stages; legacy `shadow.py` is not its runtime.
4. **Research Knowledge Base:** Platform-wide personal memory in external `PrajnaData/knowledge/` (v0: SQLite canonical index/revisions + auto-derived read-only Markdown finding cards, default automated Discovery `Recall` limited to `E0–E2`); raw trailing curves and daily ledger details never leave the trusted boundary (`trusted_store/` and `shadow_ledgers/`).
5. **Strategy Manager (roadmap, Phase 2–4):** Scans enabled Strategy Packages, merges compatible `DataRequirement`s, runs shared sync once, dispatches isolated Shadow updates, and isolates per-strategy failures.
6. **Global Shadow (roadmap, Phase 2–4):** Aggregates `ShadowResult` read models (`strategy_id`, `release_id`, `scope`, `data_kind`) across active releases into static zero-asset HTML (`overview_report.py` / `tracking_dashboard.py` lineage). Real-money execution is disabled.

## 4. ML4T Stages ↔ PrajnaTrade Governance & Evidence Tiers

| ML4T Workflow Stage | PrajnaTrade Stage & Tier | Access & Enforcement |
| --- | --- | --- |
| 1. Hypothesis | Discovery (`E0`) | Open to Agent + Human; recorded in Knowledge Base |
| 2. Data | Shared Data Lake | One cut per cycle. Named ETF datasets may choose 70/30 or another supported cut. Discovery sees only materialized Discovery 数据. |
| 3. Features / 4. CV & Diagnostics / 5. Backtest | Discovery (`E1–E2`) | No Validation 数据, full Build or protected report access. |
| Gate 5: OOS Holdout | Validation (`E3`, 30% Validation 数据) | Freeze the exact candidate before access. Authority retains its overlap quota; observed records use, warns on overlap and allows acknowledged repeats. Only the operator sees the full report. |
| 6. Paper Trade | Human Admission → Shadow Live | Observed: both complete, explainable results and a receipt allow human approval without a performance gate. Each approved version has separate replay and forward ledgers. Replay is not forward evidence. |
| 7. Live | **Disabled** | Real broker orders prohibited |

On the authority route only, typed A-share comparison (`prajna-discovery run --strategy ...`) requires a
versioned Development execution-evidence projection. A normal data sync
materializes the current format from verified sources; it does not rewrite
older artifacts or prior receipts. Historical projections remain readable for
research, but missing status, opening or action evidence is not inferred from
their schema. The current projection retains relevant negative execution
evidence even when opening price bands are not required. It carries only
partition-local availability proof, never the trusted archive identifiers.
A dividend notice first verifiably available after the split is kept on the
Trailing side even when its original publication date precedes the split.
