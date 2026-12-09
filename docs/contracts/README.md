# V2 Unified Contracts (`src/prajna_core/contracts/`)

Contracts define pure data boundaries between modules so new strategies, data providers, knowledge tooling, and Shadow engines evolve independently without creating a third competing internal standard. Wherever possible, V2 contracts wrap or project existing verified schemas from `local_data.py`, `plugins.py`, `research_loop.py`, `shadow.py`, and ML4T.

## Batch 1 — Locked for Phase 0–1

| Contract | Producer → Consumer | Required Semantics & Reuse Anchor |
| --- | --- | --- |
| `DataRequirement` | `StrategyManifest` → `Strategy Manager` / `Shared Data Lake` | Declares `universe`, `market` (`cn_etf`, `cn_a_share_main_board`, future `crypto_*`), `data_kinds` (`bars`, `status`, `corporate_actions`, `dividends`, `fundamentals`), `frequency`, `price_basis`, and `history_range`. Compatible requirements deduplicate before sync; incompatible markets or price bases never silently merge. |
| `DataSnapshot` / `DevDataProjection` | `Shared Data Lake` → `Governance` / `ML4T Research Adapter` | Trusted `DataSnapshot` binds immutable `local_data.py` `build_id`, `snapshot_id`, trading calendar, `as_of`, and **single-cut 70/30** `split_descriptor` (`development` vs `trailing` hashes/dates — never chained atop 60/20/20). Materialized `DevDataProjection` exposed to Discovery strips `build_id`, `trailing_hash`, and full-interval quality summaries, exposing only Dev-derived `dev_snapshot_id`, Dev calendar/`dev_as_of`, and Dev-only quality metadata. |
| `StrategyManifest` | `PrajnaStrategies/<id>/manifest.yaml` → `Strategy Registry` | Declares `strategy_id`, `market`, `data_requirements`, `warmup_sessions` / `history_requirements` (used by the trusted orchestrator to inject read-only cold-start prehistory into Validation and Shadow without direct `PrajnaData/` access), `benchmark`, `plugin_entrypoint`, parameter schema, `execution_policy` (whole-lot rules scoped strictly to A-share markets), and `schedule_policy`. |
| `CandidateDigest` | `Discovery` → `Formal Trailing Validation` | Frozen **before** Validation reads trailing data (`strategy_id`, `plugin_id` + `dependencies_hash`, normalized parameters, runtime identity, execution/valuation/cost rules, `DataSnapshot`/split identity). Quota is reserved against `(candidate_digest, split_identity)`. Config-only edits yield a new `CandidateDigest`. |
| `StrategyRelease` | `Governance` + `Human Admission` → `Strategy Manager` / `Shadow` | Frozen **only after** Validation receipt + Human Admission: separates the **immutable Release artifact** (`release_id`, `candidate_digest`, `validation_receipt_id`, `admission_record`) from **mutable lifecycle events** (`approved_tracking`, `paused`, `retired`). External plugin loading and running stay inside the restricted execution identity. |
| `ShadowResult` | `Shadow Engine` (`shadow.py` or future `ml4t-live`) → `Global Shadow` | Engine-agnostic operator read projection carrying mandatory `strategy_id`, `release_id`, `scope`, `data_kind` (`synthetic` / `replay` / `real`), `as_of_session`, `cash`, `positions`, `pending_orders`, `fills`, `nav`, `flow_adjusted_return`, `drawdown`, `run_status`, and `alerts`. Operator/Global Shadow use only — never passed directly into `prajna-retro` or `knowledge/`. |
| `RedactedEvidenceSummary` | `Trusted Orchestrator` (`E3` / `E4`) → `Knowledge Base` | Strict anti-leakage boundary generated solely by the trusted orchestrator redaction entrypoint: carries mandatory `scope`, `data_kind`, `evidence_level` (`E3` or `E4`), `verdict`, fixed-precision/bucketed aggregate metric deltas, finite structural failure enums, and applicability boundaries. Logs, exceptions, and free text must not carry raw trailing curves, per-session dates/prices, or ledger rows. Legacy research-side `round detail` (`fills.candidate`) is forbidden in V2; Discovery has read-only Recall on published knowledge and cannot write or spoof trusted `E3/E4` entries. Real `E3/E4` write-back is disabled until this trusted entrypoint ships. |

See the [Phase 0 Shadow Runtime Assessment](../architecture/shadow-runtime-assessment.md)
for the proposed `ShadowResult` field mapping, missing-data behavior, and
engine-switch acceptance gate.

## Batch 2 — Deferred Pending Phase 0 Q9 Knowledge Spike

The following logical contracts govern `knowledge/` (outside Git) and remain intentionally unpinned until the Phase 0 open-source survey (`microsoft/RD-Agent` Knowledge Forest, `ml4t-registry-system`, `ml4t-agent-state-memory`) completes. Any storage choice mentioned in early discussions (such as an SQLite experiment index plus Markdown finding cards) is strictly a **candidate option**, not a locked design:

See the [Q9 survey and Batch-2 schema proposal](../research/research-knowledge-base-q9.md)
for the Phase 0 evidence and recommendations pending maintainer sign-off.

- **`ResearchHypothesis` (`E0`):** market hypothesis, economic mechanism, falsification/kill criteria, lifecycle status.
- **`ExperimentResult` (`E1`–`E2`):** lightweight index pointer linking `hypothesis_id`, `strategy_id`, `DataSnapshot` build/split hash, parameter digest, key ML4T metrics, and external artifact path under `research_runs/`.
- **`ResearchFinding` (`E0`–`E4`):** distilled finding record covering valid regimes, failure causes, supporting/contradicting references, and `RedactedEvidenceSummary` lineage.
