# V2 Unified Contracts (`src/prajna_core/contracts/`)

Contracts define pure data boundaries between modules so new strategies, data providers, knowledge tooling, and Shadow engines evolve independently without creating a third competing internal standard. Wherever possible, V2 contracts wrap or project existing verified schemas from `local_data.py`, `plugins.py`, `research_loop.py`, `shadow.py`, and ML4T.

## Batch 1 — Locked for Phase 0–1

| Contract | Producer → Consumer | Required Semantics & Reuse Anchor |
| --- | --- | --- |
| `DataRequirement` | `StrategyManifest` → `Strategy Manager` / `Shared Data Lake` | Declares `universe`, `market` (`cn_etf`, `cn_a_share_main_board`, future `crypto_*`), `data_kinds` (`bars`, `status`, `corporate_actions`, `dividends`, `fundamentals`), `frequency`, `price_basis`, and `history_range`. Compatible requirements deduplicate before sync; incompatible markets or price bases never silently merge. |
| `DataSnapshot` / `DevDataProjection` | `Shared Data Lake` → `Governance` / `ML4T Research Adapter` | Trusted `DataSnapshot` binds immutable `local_data.py` `build_id`, `snapshot_id`, trading calendar, `as_of`, and **single-cut 70/30** `split_descriptor` (`development` vs `trailing` hashes/dates — never chained atop 60/20/20; `split_identity := digest(split_descriptor)`). Materialized `DevDataProjection` exposed to Discovery strips `build_id`, `trailing_hash`, and full-interval quality summaries, exposing only Dev-derived `dev_snapshot_id` / `dev_slice_digest`, Dev calendar/`dev_as_of`, Dev trading status & corporate actions (for A-share prechecks), and Dev-only quality metadata. |
| `StrategyManifest` | `PrajnaStrategies/<id>/manifest.yaml` → `Strategy Registry` | Declares `strategy_id`, `market`, `data_requirements`, `warmup_sessions` / `history_requirements` (used by the trusted orchestrator to inject read-only cold-start prehistory into Validation and Shadow without direct `PrajnaData/` access), `benchmark`, `plugin_entrypoint`, parameter schema, `execution_policy` (whole-lot rules allowed for `cn_*` markets including `cn_etf`, rejected for `crypto_*`), and `schedule_policy`. |
| `StrategyCodeIdentity` | `Strategy Registry` / `Discovery` → `Adapters` / `Governance` | Discovery-safe cross-engine strategy identity computed **purely from file bytes and AST without executing code**: `plugin_id + dependencies_hash` + normalized parameter digest. Unchanged across Discovery, Validation submission, and runtime adapters. |
| `StrategyDecisionContract` | `Strategy Package` → `ML4T Adapter` / `PrajnaTrade Adapter` / `ML4T Live` | Pure JSON-serializable decision interface `decide(context, strategy_state, params) -> (DecisionIntent, next_strategy_state)` separating read-only platform `DecisionContext` from engine-persisted `strategy_state` (no instance attributes, no I/O, wall-clock reads, or unseeded randomness). `TargetAllocationIntent` round-trips V1 outputs (`None`, CASH weights, `purpose ∈ {monthly, risk_control, rebalance, initial}`, `cycle`, `fixed_amounts`, `purpose_orders`; no share quantities; Phase 6 extensible to `OrderIntent`). Rebalance anchor and monthly deferral share one pure reducer across adapters. Daily `(DecisionIntent, next_strategy_state)` matches across adapters under the same `StrategyCodeIdentity` for supported intents; fills and accounting follow each engine, with PrajnaTrade as sole A-share authority. |
| `CandidateDigest` | `Trusted Orchestrator` (frozen from Discovery submission) → `Formal Trailing Validation` | Frozen by the trusted orchestrator **before** Validation reads trailing data (`StrategyCodeIdentity`, runtime identity, execution/valuation/cost rules, `DataSnapshot`, and `split_identity`). `(CandidateDigest, split_identity)` is the reservation/idempotency key; actual quota deduction uses trusted `(direction_id, trailing_trading_sessions)` where `direction_id` is derived by the trusted orchestrator from operator-supplied `direction_key` at round open and `auto_validation_limit` (`K`) is an explicit positive integer supplied by the operator (no default, never read from `manifest.yaml`). Config-only edits yield a new `StrategyCodeIdentity` and `CandidateDigest`. Never exposed to Discovery before Validation. |
| `StrategyRelease` | `Governance` + `Human Admission` → `Strategy Manager` / `Shadow` | Frozen **only after** Validation receipt + Human Admission: separates the **immutable Release artifact** (`release_id`, `candidate_digest`, `validation_receipt_id`, `admission_record`) from **mutable lifecycle events** (`approved_tracking`, `paused`, `retired`). External plugin loading, parameter normalization, and running stay inside the restricted execution identity. |
| `ShadowResult` | `Shadow Engine` (`shadow.py` or future `ml4t-live`) → `Global Shadow` | Engine-agnostic operator read projection carrying mandatory `strategy_id`, `release_id`, `scope` (governance-assigned), `data_kind` (`synthetic` / `replay` / `real`), `as_of_session`, `cash`, `positions`, `pending_orders`, `fills`, `nav`, `flow_adjusted_return`, `drawdown`, `run_status`, and `alerts`. Nulls for missing/pre-first-submission accounting values (never fabricated zeros). Operator/Global Shadow use only — never passed directly into `prajna-retro` or `knowledge/`. |
| `RedactedEvidenceSummary` | `Trusted Orchestrator` (`E3` / `E4`) → `Knowledge Base` | Strict anti-leakage boundary generated solely by the trusted orchestrator redaction entrypoint (`P1-T6`). Minimal signed-off v1 7-field allowlist: `evidence_level` (`E3` \| `E4`), `scope` (`synthetic` \| `replay` \| `real`, governance-assigned), `data_kind` (`synthetic` \| `replay` \| `real`), `verdict` (`passed` \| `failed` \| `insufficient_evidence`), `metric_buckets` (2-decimal bucketed summary deltas: excess return, max drawdown, cost drag), `failure_codes` (finite enum: `excess_drawdown`, `cost_drag`, `low_fill_completion`, `data_gap`, `rule_violation`, `regime_degradation`, `other_policy_block`), and `applicability_tags` (finite enum: market domain, frequency). Logs, exceptions, and free text must not carry raw trailing curves, per-session dates/prices, or ledger rows. Legacy research-side `round detail` (`fills.candidate`) is forbidden in V2; Discovery has read-only Recall on `knowledge/published/` only and cannot write or spoof trusted `E3/E4` entries. Real `E3/E4` write-back is disabled until `P1-T6` ships. |

See the [Phase 0 Shadow Runtime Assessment](../architecture/shadow-runtime-assessment.md)
for the proposed `ShadowResult` field mapping, missing-data behavior, and
engine-switch acceptance gate.

### Batch 1 Python interface

The schemas are importable from `prajna_core.contracts`, a leaf package that
does not import other platform packages, V1, or ML4T. Constructors validate
and freeze their inputs; `to_json()` returns detached JSON primitives.

- `DataSnapshot` uses the first `floor(7 × sessions / 10)` sessions for
  Development and the remainder for Trailing, with both segments nonempty.
  Derived identities use SHA-256 over sorted, compact JSON. Only the trusted
  producer can establish Development provenance; `DevDataProjection` rejects
  trusted-only field names even inside its nested metadata.
- `StrategyCodeIdentity.from_sources()` accepts package-relative paths and the
  bytes of an already identified static dependency closure plus already normalized
  parameters. It does not load plugins or normalize their parameters. `CandidateDigest`
  binds that identity to the trusted snapshot, runtime, and rules; `StrategyRelease`
  references the frozen candidate digest separately from lifecycle events.
- `TargetAllocationIntent.from_legacy()` and `to_legacy()` preserve the parsed
  V1 intent, not the raw legacy `plugin_state` field. State travels separately
  through `decide_json()`, which validates the JSON boundary but is not a sandbox
  or a proof of purity. `DecisionStateReducer` specifies the adapter interface;
  runtime transition logic is owned by P1-T4b.
- `ShadowResult` computes `run_status` from trusted `ShadowStatusEvidence` at
  construction and leaves absent accounting null. The producer supplies verified
  deadline/provenance evidence and any blocking alerts, including when a higher
  priority lifecycle status takes precedence.

## Batch 2 — Approved v0 Direction (Phase 0 #155 Sign-Off)

Per the Phase 0 `#150` / `#155` acceptance decision ([Q9 survey and Batch-2 schema proposal](../research/research-knowledge-base-q9.md)), `PrajnaData/knowledge/` (outside Git) separates `knowledge/store/` (SQLite canonical index/revisions store written solely by an authorized knowledge intake writer verifying `artifact_ref` under `research_runs/` + digest, plus auto-derived cards) from `knowledge/published/` (closed read-only Discovery `Recall` projection strictly limited to `E0–E2`). In Phase 1 v0, `P1-T6`'s `RedactedEvidenceSummary` (`E3/E4`) is validated and stored in `knowledge/store/` strictly for human retrospective review; automatic `E3/E4` publication to Discovery `Recall` and sparse-aggregation thresholds are explicitly disabled in Phase 1 v0 and deferred until Phase 2 operational feedback:

- **`ResearchHypothesis` (`E0`):** market hypothesis, economic mechanism, falsification/kill criteria, lifecycle status.
- **`ExperimentResult` (`E1`–`E2`):** append-only attempt/index record (never overwriting outcomes) linking `hypothesis_id`, `strategy_id`, `DevDataProjection` (`dev_snapshot_id` / `dev_slice_digest` — never full-build or trailing split hashes), parameter digest, key ML4T metrics, and external artifact path under `research_runs/`.
- **`ResearchFinding` (`E0`–`E4`):** canonical finding revision + derived read-only Markdown card covering valid regimes, failure causes, supporting/contradicting references, and `RedactedEvidenceSummary` lineage.
