# PrajnaTrade

English | [简体中文](README.zh-CN.md)

See [current and planned workflows](docs/architecture/v2-overview.md#scope-and-transition) for the installed system, independent daily catalog and four-module design.

**[Current capabilities and limits (中文)](docs/CAPABILITIES.md)** · Check supported workflows and evidence before planning changes. The private ETF history path and the general observed strategy package have different inputs.

**Autonomous Quantitative Research & Multi-Strategy Simulated Tracking System**

Built on **ML4T + a-stock-data + Prajna Core** — turning autonomous agent research into verifiable, cumulative strategy assets. Simulated tracking only; live broker order routing is disabled.

## Architecture at a Glance

| Module | Responsibility | Implementation |
| --- | --- | --- |
| **Research Layer** | Hypothesis, factors, CV/diagnostics, backtest exploration | Native `ml4t-*` skills & libraries + thin `prajna-*` skills |
| **Shared Data Lake** | Evidence archiving, immutable Builds, Discovery projections | Separate observed and authority paths with `a-stock-data` adapters |
| **Strategy Packages** | Self-contained strategies (`manifest.yaml`, code, configs) | External `PrajnaStrategies/` + synthetic template in repo |
| **Research Knowledge Base** | Cumulative `E0–E4` hypotheses, findings & playbooks | External non-Git store; strict `E3/E4` programmatic redaction |
| **Strategy Manager** | Multi-strategy requirement dedup & batch scheduling | `src/prajna_core/` Strangler-Fig modules (Phase 2–4) |
| **Global Shadow** | Unified read-only portfolio & alert overview | `ShadowResult` read model → static HTML (Phase 2–4) |

## Three-Directory Physical Isolation

1. **`PrajnaTrade/` (Public Git):** Platform core (`src/prajna_core/`), frozen V1 engine (`src/prajnatrade/`), contracts, skills, tests, and one synthetic template strategy (`examples/strategies/demo_template/`). No private alpha or personal research artifacts.
2. **`PrajnaStrategies/` (External Private Workspace):** Real strategy packages (`--strategies-root`), sealed via `CandidateDigest` before Validation and `StrategyRelease` after human admission.
3. **`PrajnaData/` (External Private Data & Research, outside Git):** `market_data/`, `trusted_store/` (Validation data & usage records), `shadow_ledgers/`, `research_runs/`, and `knowledge/`.

## Research & Governance Flow

Fixed 70/30 cycle example · `Discovery (70% Discovery 数据)` → `Validation (30% Validation 数据, isolated)` → `Human Admission` → `Shadow Live (Isolated Per-Release Ledgers)`

- **Single cut (70/30 optional for personal ETFs):** Discovery uses only the materialized research projection. Strategy code (策略代码) runs in isolation. Daily updates never move a cycle's cut.
- **Observed daily policy in this revision:** observations do not certify exchange coverage or opening eligibility. Record Validation usage and acknowledge repeats on overlap. Complete, explainable candidate and benchmark results plus a valid receipt allow human admission regardless of returns. Replay is not forward performance.
- **Compatibility:** omitted archived date axes still mean `authority`, with original quotas, keys and calculations. [Verify your pin](docs/workspace-setup.md) before using the new workflow.
- **Default skills:** `prajna-define`, `prajna-data`, `prajna-universe`, `prajna-factor`, `prajna-discovery`, `prajna-validation` and `prajna-shadow`. `prajna-retro` is optional. V1 has a separate entry point.
- **Resume [Discovery](.github/skills/prajna-discovery/SKILL.md):** From the active workspace, use `prajna-discovery runs --strategy etf_daily` for completed variants or `prajna-discovery progress --batches` for [interrupted scans](docs/contracts/discovery-scans.md#bounded-scheduling-progress-and-recovery).
- **A-share invariants:** Preserves [ADR 0002](docs/adr/0002-actual-daily-open-execution.md) (`actual-open-v1`) and [ADR 0003](docs/adr/0003-suspended-holding-carry-forward-valuation.md) (`carry-forward-suspended-v1`); whole-lot sizing applies strictly to A-share markets.

### Define a strategy

Start with the project [prajna-define skill](.github/skills/prajna-define/SKILL.md):
confirm an ETF pool and daily frequency (`1d`), preview the manifest, then
explicitly confirm creation in an external Strategy Workspace. No manual dates,
warmup or research brief are required. The general strategy package’s cash-only starter requests automatic
history on `observed_union`; coverage stays unknown until evidence-based
acquisition resolves it. A single symbol defaults to buy-and-hold. Larger
pools default to the entire monthly equal-weight basket, independently of the
strategy code. Review the [effective settings and override order](.github/skills/prajna-define/SKILL.md#configuration)
before confirming.
A [reproducible synthetic package](examples/define/etf_daily/manifest.yaml)
demonstrates the public command and Registry handoff without market data.

### ETF portfolio research preview (P0)

Check the [roadmap](https://github.com/ZombieIce/PrajnaTrade/issues/218) and
[available workflows](docs/CAPABILITIES.md) separately. The first named ETF
tracking target is [delayed daily B](docs/contracts/named-real-forward-data.md#delayed-daily-simulation-mode-b).
Data updates market facts. Shadow maintains the ledger. The synthetic drill
does not enable a real feed or account.

Start a [named dataset](docs/contracts/etf-personal-dataset.md) with
`etf-history --dataset` and confirm its cut with `etf-dataset`. Reuse
the freeze for parameter changes. Replay legacy studies with their original
Grant. Main includes the 513500 split (#442), scoring windows and research
income (#444). Real income acceptance is pending. The [member-file layout](docs/contracts/etf-history.md)
indexes complete legacy hits without downloads during intake. Pinned offline
replay stays read-only. New personal ETF history stores daily prices and status
in one immutable Parquet per member content. Existing daily archives keep
their original checks. Only synthetic checks have run. On supported Apple silicon installations, the locked writer
can organize an existing freeze offline. Portfolio reads reuse that layout.
Personal research needs no compilation, download or new cut.

In the [pinned workspace](docs/workspace-setup.md), check `prajna-setup verify --require-isolation`
then see [ETF portfolio Discovery](.github/skills/prajna-discovery/SKILL.md#etf-portfolio-preview)
and `prajna-discovery etf --help`. Unlike the generic starter, defaults are
CNY 1m, 1 bp commission (no minimum), 2 bps slippage and zero stamp duty.
Unadjusted price returns exclude dividends. Proxy fills are not actual trades.
[#414](https://github.com/ZombieIce/PrajnaTrade/issues/414) tracks M1/M2 separately from tests.

## Historical roadmap (not the current queue)

- **Phase 0:** `src/prajna_core/` scaffold + dependency guard, ML4T synthetic reconciliation, `a-stock-data` & Shadow audits, Knowledge Base spike
- **Phase 1:** Batch-1 contracts, deterministic `a-stock-data` sync, isolated 70/30 Development slicer, external strategy loader & trusted `E3/E4` redaction gate
- **Phase 2:** Perpetual ETF MVP (first full end-to-end V2 loop)
- **Phase 3:** Dividend Stock MVP (tax lots, dividend settlement, stock Shadow feed)
- **Phase 4:** Multi-Strategy Manager & Global Shadow overview
- **Phase 5–6:** Small-Cap dynamic universe & Crypto perpetuals / event-driven runtime

## Development & Tests

Requires Python 3.12+.

```sh
scripts/test.sh fast   # fast unit & CLI suite (excludes macOS sandbox isolation tests)
scripts/test.sh full   # full suite
```

## Documentation

- **V2 Workspace Setup:** [Pinned bootstrap, verification and project skills](docs/workspace-setup.md)
- **V2 Architecture:** [docs/architecture/v2-overview.md](docs/architecture/v2-overview.md)
- **Architecture Decision (V2):** [ADR 0004](docs/adr/0004-v2-architecture-and-boundaries.md) · [ADR 0005](docs/adr/0005-v2-observed-daily.md) · [Conflict index](docs/adr/README.md)
- **Unified Contracts:** [docs/contracts/README.md](docs/contracts/README.md)
- **Domain Glossary:** [GLOSSARY.md](GLOSSARY.md)
- **Coding Standards & Testing:** [CODING_STANDARDS.md](CODING_STANDARDS.md) · [docs/agents/testing.md](docs/agents/testing.md)
- **Legacy V1 (Frozen):** [Legacy V1 CLI Reference](docs/legacy-v1-cli.md) · [Legacy V1 Architecture Map](docs/agents/architecture.md)
