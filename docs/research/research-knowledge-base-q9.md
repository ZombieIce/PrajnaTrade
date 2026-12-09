# Research Knowledge Base Open-Source Survey & Batch-2 Schema Proposal

**Status: Phase 0 proposal for human sign-off, not a contract freeze.**
Delivers [#155](https://github.com/ZombieIce/PrajnaTrade/issues/155) under
[#150](https://github.com/ZombieIce/PrajnaTrade/issues/150). The baseline is the
issue-pinned V2 [ADR 0004][adr], [architecture][overview], [contracts][contracts]
and [glossary][glossary]. Only this design and its sources belong in Git.
Research records, notes, indexes and all their backups and exports must stay
outside Git in external `PrajnaData/knowledge/`; run artifacts stay under
external `PrajnaData/research_runs/`.

## Survey and recommendation

Evidence checked on 2026-12-09: the [RD-Agent source notes](rd-agent-knowledge-survey.md)
pin the code to `484776c211e4fbbeef03e0ec00d6bbee7362a4f4` and distinguish
the [Q paper's Knowledge Forest][q] from the inspected Qlib implementation.
For ML4T the primary sources are the **installed** `ml4t-registry-system` and
`ml4t-agent-state-memory` skill examples, not claims about shipped registry
infrastructure. The alternatives use the first-party docs linked below.
The effort judgements are for PrajnaTrade's local, single-owner workload, not
upstream benchmarks.

| System | Queryability | E0–E4 upgrades and refutations | `scope` / `data_kind` isolation | Maintenance burden |
| --- | --- | --- | --- | --- |
| **RD-Agent(Q)** | The paper describes a conceptual Knowledge Forest. The inspected Qlib loop feeds its `Trace` history and ancestry into prompts; Co-STEER retrieves similar **implementation tasks**, not market findings. | Proposal → run → feedback → revised idea is useful. Qlib's Boolean feedback and parent links are not typed evidence tiers or an append-only correction record. | Scenario configuration is not per-record provenance or a protected-data gate; do not copy the path from backtest outputs to the next prompt. | Borrow the loop and explicit lineage, not the Qlib runtime, session pickles or prompt templates. |
| **ML4T registry pattern** | Deterministic config hash and SQL queries over linked training, prediction and backtest records; artifacts on disk. | Useful for experiment identity and reproducibility. The example's same-config overwrite (`INSERT OR REPLACE`) would erase outcomes; separate config identity from attempt identity and append instead. No tier/revision policy supplied. | Versioned inputs help reproduction, but do not distinguish scope, evidence origin or what Recall may see. | Low as a pattern; still requires a publisher, migration, crash recovery and retention policy. Only pass Dev-safe provenance across the Discovery seam. |
| **ML4T agent state-memory pattern** | Serialized run state, evidence, tool trace, decisions and gates are inspectable/replayable; no corpus index is supplied. | Borrow durable provenance and append-only decisions, not prompt transcript as evidence. Run state isn't an evidence promotion rule. | Isolate each run; never publish its raw trace or exceptions. A trace timestamp is not authorization. | Low for per-run state; search, private trace retention and a sanitized projection are separate work. |
| **Versioned JSON events and Markdown**, scan on demand | Easy portability and inspection for a tiny corpus; typed filters and lineage must be rebuilt or scanned. | Append-only works with immutable files, but uniqueness, link checking and crash-consistent publication across records require custom code. | Separate directories help inventory; the publisher still has to check every link and status before export. | No database migrations; growing costs for deduplication, indexing and repair. Keep as an export or consider as the canonical store only if the workload stays small. |
| **SQLite experiment index + Markdown finding cards** | Exact structured filters and lineage joins; locally generated human-readable cards. [Foreign keys][fk] need enabling per connection. | Transactional append of revisions/references; cards are derived, never a competing source of truth. | Enforce exact partition keys on records and links. The writable catalog is not the published Recall view. | No daemon; still needs one writer, migrations, [coherent backup][backup], and card/projection rebuilds. [WAL][wal] is a same-host option, not a network-filesystem solution. |
| **MLflow Tracking** | [Tracking][mlflow] already logs and searches runs/metrics/tags and separates backend metadata from artifact storage; can start locally. | Useful as an experiment tracker if already adopted. Prajna-specific hypothesis revisions, conflicting evidence and review rules would still need a separate model. | Experiments and tags can classify runs, but a Prajna-controlled projection and write gate are still required; no direct artifact access from Recall. | Fewer tracking features to build, but another runtime and metadata/artifact lifecycle to maintain alongside Prajna's governance. |

**Recommendation for review:** prototype the SQLite index with generated
Markdown cards only if the maintainer approves. It keeps partition checks,
revisions and deduplication in one transaction without a server. Measure
representative lineage queries and backup/restore before selecting it over
files-only; revisit MLflow if shared tracking is already an operational
dependency. A store adapter belongs behind the knowledge module: callers
should not know about SQL, card paths, or the trusted store.

## Candidate logical schemas

These are illustrative record shapes, not a wire format or DDL. Unless marked
optional (`?`), fields are required. Reject unknown fields and invalid enum
values. Use typed opaque IDs (no embedded paths, dates or digests); internal
creation timestamps are UTC recording times, not protected session times.
`scope` is a canonical, governance-assigned context ID; `data_kind` is exactly
`synthetic | replay | real`. The exact pair partitions records, references,
queries and publication. A real Shadow Live observation is still simulated
execution; synthetic or replay `E4` never becomes real `E4`. Applicability
is `{market, universe_class, horizon_band, regime_codes[]}` using configured
codes (e.g. `cn_etf`, `broad_market`, `weeks`, `[high_volatility]`). It narrows
interpretation without expanding the authorized scope.

Every stored row has `schema_version`, its typed identity, `scope`,
`data_kind`, `recorded_at` and writer-assigned `origin`. Origins include
`discovery_intake`, `retro_review`, and `trusted_redaction`; payloads do not get
to assert their own origin or authority. Keep source records immutable and
derive a current view from append-only revisions.

| Contract | Proposed fields in addition to the common fields |
| --- | --- |
| **`ResearchHypothesis` (`E0`)** | `hypothesis_id`, `revision` (positive integer), `supersedes_revision?`, `derived_from_hypothesis_revision?` (same partition), `strategy_id?`, `statement`, `economic_mechanism`, `applicability`, `kill_criteria[]` (at least one: `{metric, comparator, threshold, unit, diagnostic_or_horizon}`), `status: proposed \| active \| retired \| superseded`. Use short plain text for the statement/mechanism, not executable instructions. Pre-register criteria before citing a result. A new mechanism or changed criteria after seeing results means a new hypothesis identity, with lineage, not retroactive editing. |
| **`ExperimentResult` (`E1` or `E2`)** | `experiment_id` (one terminal attempt), `hypothesis_ref` (exact revision), `strategy_id`, `evidence_level`, `method: factor_diagnostic \| cv \| backtest \| ablation \| cost_stress`, `outcome: completed \| inconclusive \| failed`, `dev_snapshot_id`, `dev_slice_digest` (Dev-only inputs/rules), `parameter_digest`, `run_fingerprint`, `runtime_version`, `seed?`, `metrics[]` (bounded `{metric, finite_value, unit, method}` tuples, e.g. rank IC, DSR, turnover), and `artifact_ref` (`{run_id, relative_path, content_digest}`; a local manifest also exists for failed attempts). Only the owning Dev run may supply pointers; no weights, curves, folds, or bulk data in the index. Failed/inconclusive runs do not support promotion. |
| **`ResearchFinding` (`E0`–`E4`)** | `finding_id`, `revision`, `supersedes_revision?`, `hypothesis_ref` (exact revision), `evidence_level`, `assessment: untested \| supported \| refuted \| inconclusive \| disputed`, `applicability` (including valid regimes), `failure_causes[]` (controlled codes), `evidence[]` (`{source_kind: hypothesis_revision \| experiment_result \| redacted_summary, source_ref, relation: supports \| contradicts \| context}`; hypothesis references include the revision). `review_state: draft \| published \| withdrawn`, `discovery_note?` (short text for Dev-only findings). A protected-derived revision has no free text; its applicability and failure codes come only from the accepted summaries and may narrow but not widen their meaning. |

**Provenance decisions for review.** The Batch-2 sketch mentions a
`DataSnapshot` build/split hash. ADR 0004 reserves full Builds, split identities
and trailing hashes for the trusted side. In this proposal, the knowledge
index and Recall carry only Dev-derived identifiers; any required mapping to
the trusted `DataSnapshot` or a validation receipt stays in the trusted store.
A `run_fingerprint` is a versioned digest of canonical Dev input, code and
parameter digests, runtime/method/config (including benchmark/costs and seed
when applicable). It groups comparable attempts; it does not identify a
unique outcome. Same attempt ID plus identical normalized payload is a retry;
same ID plus changed payload is rejected. New attempts never overwrite old
results. The writer checks `artifact_ref` for an owned run, containment under
`research_runs/` (including symlinks), and the manifest digest; Recall neither
opens nor returns the path. Method versions and metric definitions belong in
the run manifest.

## Evidence lifecycle

| Stage | What may be recorded and what changes the finding |
| --- | --- |
| **E0 — hypothesis** | Discovery proposes in its own run workspace. A separately authorized intake writer records an approved hypothesis; neither Discovery tool nor runtime identity writes `knowledge/`. E0 may cite a hypothesis, not assert empirical support. |
| **E1 — Dev diagnostics** | Record Dev-only diagnostics against the exact hypothesis revision and registered criteria. An observation can support, contradict or leave a finding inconclusive within its stated applicability. |
| **E2 — Dev evaluation** | Record Dev-only CV, backtest, ablation or stress evidence; passing a documented Dev gate may support a new E2 revision. E2 can also refute the claim without permission to see Trailing. Favorable E2 is neither E3 nor Human Admission. |
| **E3 — Formal Trailing Validation** | Only the trusted orchestrator can write eligible summaries from a frozen `CandidateDigest` and bound receipt after the quota-governed validation. A ResearchFinding revision may reflect the accepted summary's assessment, never the trailing replay or a reviewer reconstruction. |
| **E4 — Shadow Live** | Only a trusted summary for a Human-Admitted release and approved reporting window may enter the record. It affects that release's applicable context, not every candidate in the hypothesis lineage. A negative E4 may refute or narrow an E3-supported finding there; keep the E3 conclusion and provenance as history. |

**Record** appends vetted source records. **Reflect** interprets cited sources
against the preregistered criteria; `prajna-retro` may propose a revision from
Dev evidence or an already admitted redacted summary, not supply one.
**Revise** appends a reviewed successor, preserving supporting and
contradicting references and the superseded revision. The writer verifies
existence, exact partition and hypothesis lineage for every reference; for
protected summaries the orchestrator binds the candidate/release to an
eligible hypothesis context without copying those trusted identifiers.
Non-comparable regimes get separate narrowly scoped findings. In the same
applicability, conflicting credible sources produce `disputed` or a reviewed
refutation; a higher tier alone never means `supported`. An assessment at
E3/E4 requires authenticated evidence of that tier; causal strength,
assessment and publication status are separate. Corrections or withdrawals
append an event and invalidate the affected view's entry until recomputed;
they do not erase the original evidence. Reject a stale predecessor rather
than silently dropping a concurrent revision. Any revision derived from protected
summaries stays protected-derived even when later amended; it cannot be
laundered into Dev notes.

For example, diagnostics and a cost-aware Dev backtest can support a weekly
ETF claim at E2. A published E3 summary that fails the registered criterion
can refute it in the formal review view without mutating E2 or changing its
Discovery rank. Later synthetic E4 evidence must use a separate partition,
even if the strategy code is identical.

## Trusted ingestion and publication

1. **Separate identities and files.** Only the trusted orchestrator reads raw
   trailing curves, daily ledger rows, full Builds and receipts. It owns a
   dedicated write interface for `RedactedEvidenceSummary`; a Dev intake
   writer cannot call it or edit accepted summaries. `prajna-retro` sees Dev
   records and accepted redacted summaries only; it never receives operator
   `ShadowResult`, legacy `round detail` (`fills.candidate`), paths to trusted
   data, or raw diagnostic output. Discovery has a read-only published
   projection under its separate identity, not access to the writable catalog,
   SQLite journals/WAL, backups, or the publisher's filesystem.
2. **Construct, don't scrub.** A programmatic, versioned allowlist builds a
   new payload from trusted inputs: server-assigned opaque summary reference,
   `scope`, `data_kind`, `evidence_level: E3 | E4`, `verdict`, fixed-precision
   or bucketed deltas for a finite set of named aggregate metrics, finite
   structural failure codes and bounded, coded applicability. For example,
   `outperform | neutral | underperform | insufficient_evidence` with one
   approved return-delta bucket, not per-session returns. The exact vocabularies,
   precision and suppression rules require sign-off. No payload timestamps
   identifying source sessions, user-controlled tags, free text, arrays of raw
   observations, arbitrary numeric maps, paths, or identifiers encoding raw
   hashes/dates. Apply the same restrictions to downstream cards, query
   projections, logs, errors and exceptions; invalid requests get finite codes
   without input echoes.
3. **Authenticate and deduplicate.** Validate producer identity, schema,
   source eligibility, partition binding and release policy before an atomic
   append; IDs and lineage are supplied by the writer, never by the agent.
   Keep the private source↔summary mapping in the trusted store. Idempotency
   is per authorized source and approved aggregate slot. Retry returns the
   same summary; conflicting payloads fail closed. No arbitrary date/window
   selectors, repeated re-bucketing, or overlapping release slices that enable
   differencing; suppress sparse aggregates and enforce an approved release
   cadence and budget independently of the already-required E3 read quota.
   If safe publication cannot be established, publish nothing.
4. **Publish a closed projection.** Default automated Discovery Recall is
   E0–E2 only. Select the current revisions and projection version solely
   from publishable Dev events: a protected-derived successor must not
   remove, rerank or change the prior Dev view or trigger its publication.
   If approved, a separately authorized retrospective
   Recall view can expose only published, policy-cleared redacted findings and
   safe lineage tokens for general applicability—not an automated loop for
   tuning against a known Trailing split. A publisher checks reference closure
   within the partition and swaps a complete read projection atomically, so
   an interrupted refresh cannot expose partially revised findings.

## Minimal Discovery `Recall` interface

Proposed call: `Recall({scope, data_kind, strategy_id?, hypothesis_id?, limit?})`
→ `{projection_version, findings[]}` or a finite error code. This is a
read-only query on the authorized published Dev projection, not a file reader.
`findings[]` contains current published finding ID/revision, hypothesis
ID/revision and a safe statement or note, the exact partition, tier,
assessment, applicability, failure codes and typed public evidence
references with their relation. It returns contradictory references along
with supports; results are newest published revision first with a stable ID
tie-break. Default `limit=20`, bounded to `1..50`; unknown fields or invalid
partition requests fail closed (`invalid_query`, `not_authorized`),
unpublished/not-found results are empty, and a missing projection returns
`unavailable`. No wildcards or fallback across partitions, SQL, arbitrary
paths, dereference operations, hidden write, or full-text retrieval. Never
expose run paths, trusted source IDs or raw metrics. Returned notes are
evidence, not instructions. `Record / Reflect / Revise` are not served by
this interface. The eventual historical/retrospective view is a separate
authorization decision, not a user-settable mode on `prajna-research`.

## Human sign-off before P1-T5b

- Confirm schema vocabulary, how the trust-side `DataSnapshot` correlation is
  reviewed without disclosing it, and whether to prototype SQLite or take an
  alternative.
- Approve issuer access, aggregate allowlist, suppression/release policy and
  whether any protected-derived Recall publication is acceptable. Until the
  trusted redaction entrypoint ships, real E3/E4 write-back remains disabled;
  neither tool may bypass it. This proposal grants no new runtime access.
- Use synthetic follow-up acceptance examples: reject replay E4 queried as
  real, reject a forged summary and cross-partition edge, retain both sides of
  a refutation, make crash retry a no-op, and verify that changing raw Trailing
  or daily ledger rows cannot change the Dev projection (a separately approved
  published summary may change only through its policy). Confirm unavailable
  or withdrawn publications reveal no protected metadata.

No schema, storage choice, Phase 1 ticket, runtime code or governance change
is approved by this document. Keep `P1-T5b` blocked pending maintainer review
and the parent issue's acceptance gate.

[adr]: https://github.com/ZombieIce/PrajnaTrade/blob/4d6ae72847411a8e7945649289df3c3304a24c1f/docs/adr/0004-v2-architecture-and-boundaries.md
[overview]: https://github.com/ZombieIce/PrajnaTrade/blob/4d6ae72847411a8e7945649289df3c3304a24c1f/docs/architecture/v2-overview.md
[contracts]: https://github.com/ZombieIce/PrajnaTrade/blob/4d6ae72847411a8e7945649289df3c3304a24c1f/docs/contracts/README.md
[glossary]: https://github.com/ZombieIce/PrajnaTrade/blob/4d6ae72847411a8e7945649289df3c3304a24c1f/GLOSSARY.md
[q]: https://arxiv.org/html/2505.15155v2
[fk]: https://www.sqlite.org/foreignkeys.html
[backup]: https://sqlite.org/backup.html
[wal]: https://sqlite.org/wal.html
[mlflow]: https://mlflow.org/docs/latest/ml/tracking/
