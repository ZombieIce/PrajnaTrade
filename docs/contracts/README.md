# V2 Unified Contracts (`src/prajna_core/contracts/`)

## Delivery evidence for #218

The contracts below describe implemented interfaces, including synthetic-only
rehearsals. A historical issue number identifies the implementation that
introduced a contract. Follow [#218](https://github.com/ZombieIce/PrajnaTrade/issues/218)
for the current delivery plan and the [acceptance matrix](../agents/review-acceptance.md)
for required evidence. A synthetic-only entry leaves real acceptance pending.
Do not change input labels, invent timestamps or weaken existing checks.

Contracts define pure data boundaries between modules so new strategies, data providers, knowledge tooling, and Shadow engines evolve independently without creating a third competing internal standard. Wherever possible, V2 contracts wrap or project existing verified schemas from `local_data.py`, `plugins.py`, `research_loop.py`, `shadow.py`, and ML4T.

For independent declarations and pinned study requests without execution, see
[the factor registry](factor-registry.md). See also the
[synthetic operator and family inventory](factor-market.md).

For isolated one-shard collection, see [bounded source acquisition](acquire-daily.md).

For the dated #218 operator path, see [F9 evidence by actual use](use-evidence.md)
for the distinction between availability, affected decisions and verified coverage.

See [strategy compute environments](strategy-compute.md) for offline preparation,
lock-bound code identity, and exact replay of frozen dependencies.

For #196 observed daily use [ADR 0005](../adr/0005-v2-observed-daily.md),
[observed Validation](#observed-validation-v2-daily-205) and the
[Shadow account contract](observed-shadow.md). Batch 1 authority quotas
and legacy feed references below do not apply to that path. The
[display terms](../../GLOSSARY.md#v2-daily-language) in `display_labels`
on Define, plan/sync, scan, runs and operator reports are CLI presentation
only. Single-run receipts and canonical archived computations keep their
original keys and identity rules.

## Batch 1 — Locked for Phase 0–1

| Contract | Producer → Consumer | Required Semantics & Reuse Anchor |
| --- | --- | --- |
| `DataRequirement` | `StrategyManifest` → `Strategy Manager` / `Shared Data Lake` | Declares `universe`, `market` (`cn_etf`, `cn_a_share_main_board`, future `crypto_*`), `data_kinds` (`bars`, `status`, `corporate_actions`, `dividends`, `fundamentals`), `frequency`, `price_basis`, and `history_range`. Compatible requirements deduplicate before sync; incompatible markets or price bases never silently merge. |
| `DataSnapshot` / `DevDataProjection` | `Shared Data Lake` → `Governance` / `ML4T Research Adapter` | Trusted `DataSnapshot` binds immutable `local_data.py` `build_id`, `snapshot_id`, trading calendar, `as_of`, and **single-cut 70/30** `split_descriptor` (`development` vs `trailing` hashes/dates — never chained atop 60/20/20; `split_identity := digest(split_descriptor)`). Materialized `DevDataProjection` exposed to Discovery strips `build_id`, `trailing_hash`, and full-interval quality summaries, exposing only Dev-derived `dev_snapshot_id` / `dev_slice_digest`, Dev calendar/`dev_as_of`, Dev trading status & corporate actions (for A-share prechecks), and Dev-only quality metadata. |
| `StrategyManifest` | `PrajnaStrategies/<id>/manifest.yaml` → `Strategy Registry` | Declares `strategy_id`, `market`, `data_requirements`, `warmup_sessions` / `history_requirements` (used by the trusted orchestrator to inject read-only cold-start prehistory into Validation and Shadow without direct `PrajnaData/` access), `benchmark`, `plugin_entrypoint`, parameter schema, `execution_policy` (whole-lot rules allowed for `cn_*` markets including `cn_etf`, rejected for `crypto_*`), and `schedule_policy`. |
| `StrategyCodeIdentity` | `Strategy Registry` / `Discovery` → `Adapters` / `Governance` | Discovery-safe cross-engine strategy identity computed **purely from file bytes and AST without executing code**: `plugin_id + dependencies_hash` + normalized parameter digest. Unchanged across Discovery, Validation submission, and runtime adapters. |
| `StrategyDecisionContract` | `Strategy Package` → `ML4T Adapter` / `PrajnaTrade Adapter` / `ML4T Live` | Pure JSON-serializable decision interface `decide(context, strategy_state, params) -> (DecisionIntent, next_strategy_state)` separating read-only platform `DecisionContext` from engine-persisted `strategy_state` (no instance attributes, no I/O, wall-clock reads, or unseeded randomness). `TargetAllocationIntent` round-trips V1 outputs (`None`, CASH weights, `purpose ∈ {monthly, risk_control, rebalance, initial}`, `cycle`, `fixed_amounts`, `purpose_orders`; no share quantities; Phase 6 extensible to `OrderIntent`). Rebalance anchor and monthly deferral share one pure reducer across adapters. Daily `(DecisionIntent, next_strategy_state)` matches across adapters under the same `StrategyCodeIdentity` for supported intents; fills and accounting follow each engine, with PrajnaTrade as sole A-share authority. |
| `CandidateDigest` | `Trusted Orchestrator` (frozen from Discovery submission) → `Formal Trailing Validation` | Frozen by the trusted orchestrator **before** Validation reads trailing data (`StrategyCodeIdentity`, runtime identity, execution/valuation/cost rules, `DataSnapshot`, and `split_identity`). `(CandidateDigest, split_identity)` is the reservation/idempotency key; actual quota deduction uses trusted `(direction_id, trailing_trading_sessions)` where `direction_id` is derived by the trusted orchestrator from operator-supplied `direction_key` at round open and `auto_validation_limit` (`K`) is an explicit positive integer supplied by the operator (no default, never read from `manifest.yaml`). Config-only edits yield a new `StrategyCodeIdentity` and `CandidateDigest`. Never exposed to Discovery before Validation. |
| `ValidationReceipt` | `Formal Trailing Validation` → `Human Admission` | Immutable, trusted-only, content-addressed evidence binding the frozen `CandidateDigest`, split, quota reservation, scoring sessions, cold-start warmup sessions, provenance, and aggregate result. Only the associated `RedactedEvidenceSummary` can be submitted to human-review knowledge intake. |
| `StrategyRelease` | `Governance` + `Human Admission` → `Strategy Manager` / `Shadow` | Frozen **only after** Validation receipt + Human Admission: separates the **immutable Release artifact** (`release_id`, `candidate_digest`, `validation_receipt_id`, `admission_record`, plus the receipt's governance-assigned `scope` / `data_kind`) from **mutable lifecycle events** (`approved_tracking`, `paused`, `retired`). External plugin loading, parameter normalization, and running stay inside the restricted execution identity. |
| `ShadowResult` | `Shadow Engine` (`shadow.py` or future `ml4t-live`) → `Global Shadow` | Engine-agnostic operator read projection carrying mandatory `strategy_id`, `release_id`, `scope` (governance-assigned), `data_kind` (`synthetic` / `replay` / `real`), `as_of_session`, `cash`, `positions`, `pending_orders`, `fills`, `nav`, `flow_adjusted_return`, `drawdown`, `run_status`, and `alerts`. Nulls for missing/pre-first-submission accounting values (never fabricated zeros). Operator/Global Shadow use only — never passed directly into `prajna-retro` or `knowledge/`. |
| `RedactedEvidenceSummary` | `Trusted Orchestrator` (`E3` / `E4`) → `Knowledge Base` | Strict anti-leakage boundary generated solely by the trusted orchestrator redaction entrypoint (`P1-T6`). Minimal signed-off v1 7-field allowlist: `evidence_level` (`E3` \| `E4`), `scope` (`synthetic` \| `replay` \| `real`, governance-assigned), `data_kind` (`synthetic` \| `replay` \| `real`), `verdict` (`passed` \| `failed` \| `insufficient_evidence`), `metric_buckets` (2-decimal bucketed summary deltas: excess return, max drawdown, cost drag), `failure_codes` (finite enum: `excess_drawdown`, `cost_drag`, `low_fill_completion`, `data_gap`, `rule_violation`, `regime_degradation`, `other_policy_block`), and `applicability_tags` (finite enum: market domain, frequency). Logs, exceptions, and free text must not carry raw trailing curves, per-session dates/prices, or ledger rows. Legacy research-side `round detail` (`fills.candidate`) is forbidden in V2; Discovery has read-only Recall on `knowledge/published/` only and cannot write or spoof trusted `E3/E4` entries. Real `E3/E4` write-back is disabled until `P1-T6` ships. |

See the [Phase 0 Shadow Runtime Assessment](../architecture/shadow-runtime-assessment.md)
for the proposed `ShadowResult` field mapping, missing-data behavior, and
engine-switch acceptance gate.

### Batch 1 Python interface

The schemas are importable from `prajna_core.contracts`, a leaf package that
does not import other platform packages, V1, or ML4T. Constructors validate
and freeze their inputs; `to_json()` returns detached JSON primitives.

- `DataRequirement.history_range` accepts a `DateRange` (YAML/JSON
  `{start, end}`) or the literal `"auto"`. Automatic history requests evidenced
  per-symbol availability through the latest settled session; it does not
  supply dates, certify coverage or declare a strategy lookback. The data
  planner must resolve it before explicit-range provider sync, which fails
  clearly before data access on unresolved automatic requirements, including
  mixtures with dated requirements. Existing dated manifests retain identical
  field values, serialization and identity; omitted, null or malformed ranges
  remain invalid. `StrategyManifest` fields and cold-start validation are
  otherwise unchanged. Define generates explicit `warmup_sessions: 0` and
  `history_requirements: {}` for its no-lookback cash starter, without weakening
  existing positive lookback requirements.
- `StrategyManifest.benchmark` preserves the old string wire form and identity.
  For a daily unadjusted ETF package with whole-lot execution, an explicit
  `{kind: monthly-equal-weight-v1, constituents: [...]}` selects at least two
  distinct declared symbols. Membership is unordered and serialized in
  canonical order. `MonthlyEqualWeightBenchmark` freezes the schedule,
  execution, pending-order, dividend-purchasing-power and cost-basis versions;
  unknown rule versions are rejected. Trusted `freeze_candidate` binds the
  basket and the same actual execution/valuation/cost inputs used by the
  candidate before quota reservation or any Trailing read. This contract
  alone is not evidence of executable or complete market data.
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

### Observed daily ledger

For `observed_union`, the trusted caller supplies only authorized sessions and
bars to `ObservedPanel`. Each fresh `ObservedReplay` owns one empty account and
one decision state. Pass the same prices, costs, clock and capital to the
candidate and the independent benchmark. `run_observed` runs these same
`step()` transitions to completion. A step returns the settled `equity` point,
`attempt`, `fills`, next `signal`, `strategy_state` and skipped decisions.
A failed step invalidates the instance; start again with the same frozen
inputs. `result()` refuses an interrupted or unfinished interval.

By default the first signal comes from the first eligible scoring close.
When `score_start` is given, preceding dates in the **already authorized**
panel are history, not scored days. Only the immediately preceding close, if
timely at the frozen cutoff, can submit an intent for the first scoring
opening. No trades, holdings or strategy state carry from another account.
Without a next authorized opening the batch emits no further orders.
Two optional observed `schedule_policy` fields support the
[three-ETF threshold example](../../examples/threshold/README.md):

- `settle_last_open: true` lets the candidate consume a final opening
  attempt at that close. Preserve the returned state, discard any prospective
  order, and never extend the calendar. By default there is no terminal call.
- `signal_note_key` names a top-level strategy state field to copy, when
  non-null, into each emitted signal as `strategy_note`. This is a strategy
  explanation, **not** execution evidence. It cannot update the ledger or
  replace an opening price. No note is copied by default.

`observed-open-lot-v2` converts target weights and sparse absolute
`target_amounts` at raw opening prices, flooring to 100-share lots. An omitted
amount target leaves that position alone; zero exits it. `clear=True` is
canonical CASH-only allocation. Portfolio reductions sell core then swing
lots; native fees and slippage apply per order. Incremental `purpose_orders`
still select one book per symbol and amount; legacy `fixed_amounts` remain buy
budgets, not desired position values. For these buys, `lot_orders` retain
the original `target_amount` and the pro-rata `allocated_amount`, even at
zero cash. The executable lot count includes fees and slippage **before**
cash scaling. A funding shortfall is `cash_constrained`; a
remainder below one lot is not a failed executable target. A missing opening,
an unfunded lot or an unfilled executable quantity never qualifies as a
completed group. Orders expire after this single attempt.
A partial basket can still have a complete return series. Missing required
marks or adjusted endpoints suppress complete performance. The adjusted
ledger never contributes spendable cash.

Read `context.previous_order_attempted` once per distinct `date`: it includes
`signal_date`, actual `fills`, `shares`, `cash`, `lot_orders`, `expired`,
`batch_complete` and raw `opening_prices` for the requested legs with quotes,
**including legs already at their target**. The last attempt remains visible
on a hold. Never substitute a carried close for an absent open. Strategies,
not the matcher, own retry counts and anchor policy. Checked pre-cycle
replays preserve the historical v1 feedback and receipt layout.

### Development materialization and Discovery research

`prajna_core.data.development.materialize_dev_build(data_root, build_id=...,
dev_snapshots=..., history_range=DateRange(...), as_of=...)` verifies and exports
an existing immutable V1 Parquet Build through `adapters/legacy_v1.py`. It reads
the **complete Build**, never a sealed V1 Discovery partition. The supplied
authorized history range must match the complete input calendar; `as_of` is an
ISO session date at or after its end. `materialize_dev_projection(...)` accepts
the equivalent full `calendar`, `raw_bars`, `corporate_actions`, and `derived`
tables directly, with an explicit `data_kind="synthetic"` or `"real"`.

The result holds a trusted `snapshot` (`DataSnapshot`), a Discovery-safe
`projection` (`DevDataProjection`), and its `path`. The orchestrator retains
the trusted descriptor; **never serialize `result.snapshot` into Discovery's
workspace**. The Dev-derived directory contains only `projection.json` and
`bars.parquet`, `trading_status.parquet`, `corporate_actions.parquet`. Publication
is staged and content-addressed; an existing differing artifact is an error.
Private output inside Git is rejected. IDs include Dev rows, calendar, and
Dev-only quality/provenance (`scope`, `data_kind`, row counts), not Build IDs,
source evidence IDs, trailing hashes, or full-interval quality.

Rows require timezone-aware `available_at`. Bars/status are conservatively
limited to information available by the corresponding session end in
Asia/Shanghai (also checking `close_available_at` and `status_available_at`);
retroactive corrections arriving later cannot replace historical observations.
Actions must be available by Dev end. An updated Build containing only a late
replacement cannot recover its missing original observation: retain/replay
the original archived evidence instead. Only unadjusted bars are exported;
full-interval `derived`/back-adjusted series are never exposed. A-share status,
halt windows, numeric price bands, and cash/share-action terms survive, while
their full-evidence references are removed.

**Observed-union exception.** An observed Build keeps the retrospective union
and its all-symbol adjusted-close anchor, but the executable research axis is
separate: a date needs at least one originally settled raw observation visible
by the frozen signal clock. A recovered-only date cannot introduce a past
signal or opening attempt. The starting date also needs original settled raw
and retrospective adjusted closes for every symbol; ledger marks need not all
predate the strategy signal. If no such starting date exists, Discovery is
blocked. The executable axis is cut once; the operator report separates
`research_interval` from the Build's retrospective `common_interval` and `nav_start`.

**Research cycle and display names.** The first full-strategy observed sync
with a usable Discovery projection pins its Build, calendar, split receipt
and projection for that strategy. Compatible strategies can reference the
same immutable files but have independent cycle IDs. Subsequent ordinary
sync reports current acquisition coverage alongside the **retained** research
interval; an extension, correction, or strategy edit is not permission to
split again. Only `sync --new-cycle` on the full package can open another
cycle. The append-only operator index (`cycles --strategy NAME`) links each
cycle to its predecessor and lists exact previous Validation sessions that
remain in Validation (`dates`) or move to Discovery (`now_in_discovery`).
Overlap records describe calendar exposure, not evidence that Validation
has run. Changes to the signal clock or universe can make the original
projection incompatible; restore the original configuration or explicitly
open another cycle. Do not reinterpret an archived projection.

The operator resolves a strategy name and exact cycle to one Discovery
projection before entering the isolated worker. Neither the Build nor the
overlap calendar is passed to the strategy. Completed comparison receipts
record a display nickname, cycle, run name, UTC completion time, projection
and research identity. Only the operator receipt binds the run and comparison
digest to the full cycle ID: the ID commits to Validation data and does not
belong in the Development report or its digest. `runs` checks both bindings;
names are not execution identities. For pre-cycle reports it matches the
comparison's strategy name and checks the original receipt's shared identity,
projection and provenance, listing absent metadata in `not_recorded`. This
does not verify an unrecorded report digest. Legacy projections remain usable
by exact ID. These commands do not mutate legacy packages, Builds or receipts.

For a pre-cycle standard-library run, use `discover --strategy <id>
--dev-snapshot <original-id> --policy <original.json> --replay-run <old-name>
--run <new-name>`. This is an operator-side reference to the original completed
receipt and comparison, not a path or a switch to ignore a lock. It also works
for older packages that explicitly persisted `observed_union`. The exact
original inputs must reconstruct the recorded research identity before worker
startup. OS isolation and projection checks still apply. Only a complete
canonical match to the old report may publish a fresh receipt. Its selection
digest binds `replay_of`, and `cycle_id` remains null: no later cycle is
inferred from a shared projection. The old format did not record an interpreter
fingerprint or full-report digest; this is reproduction, not an assertion of
historical authenticity. Runs recorded with a lock require that original lock.

Observed sync freezes the Strategy Package's `observed_signal_clock` into the
Development identity and split receipt. The default is 15:31 Asia/Shanghai;
configured after-close cutoffs from 15:00 to 23:59 in Asia/Shanghai are
supported. A changed clock requires an explicit new research cycle. Timely raw rows go
in `bars`. Later-known raw data on an already eligible Development date can
appear in `recovered_bars` only if known by Development's end. This table also
holds ordinary same-day closes published after an explicitly earlier strategy
cutoff; only typed replay uses such prices as they become available. Strategy
inputs and weights use the signal clock; the public closing ledger uses the
separate end of that Shanghai day. The default ML4T frames, feature/label
helpers and data feed never merge `recovered_bars`. The observed-only
`adjusted_marks` table supplies retrospective opening and closing levels from
the same dated adjustment terms, without source IDs or full-interval series.
They never enter signals, sizing or cash. The report carries separately
tracked adjusted units from the purchase open through successive closes. A
sale disposes of the corresponding proportion of these units at the sale
open; retained units keep their basis. This leaves the raw cash and holdings
unchanged and preserves execution costs without crediting a second cash
distribution. If an endpoint lacks adjustment evidence (including a legacy
close-only projection), the affected full return and ranking stay unavailable.
An observed projection alone is never authority evidence. The legacy
`formal_validation_eligible: false` flag still excludes it from the
authority runner. See the separate observed Validation policy below.

`ML4TResearchAdapter(path)` verifies the materialized digest and exposes detached
Pandas `frame()` views. `features(lookback=...)` uses lagged, per-asset returns
without filling missing sessions. On the authority axis lookback counts calendar
sessions; on the observed axis it counts each symbol's real timely bars strictly
before the feature date. Observed features are still keyed to their actual dates
and missing symbols are not inserted into a cross-section.
`training_set(horizon=..., lookback=...)` uses calendar-session label endpoints
on either axis and excludes missing targets or labels crossing the cut. Native
`polars(table=...)` and `ml4t_prices()` views require `pip install -e '.[ml4t]'`;
`ml4t_prices()` maps session dates/symbols to timezone-aware
`timestamp`/`asset` and raw OHLCV for `ml4t.backtest.DataFeed`. This is a research
data adapter, **not** an A-share execution/accounting or Validation authority.

`DiscoveryWorkspace(dev_snapshots=..., research_run=..., published=...,
scope=..., data_kind=...)` and
`run_discovery(source, workspace=..., timeout=...)` launch a fresh Python process
with a verified macOS kernel sandbox: Dev and only the authorized Recall
partition `knowledge/published/<scope>/<data_kind>/` are RO (other partitions
are denied),
only its own `research_runs/<run>/` is RW, all other research/trusted data is
denied. Environment credentials and inherited descriptors are removed; network,
process spawning, symlink escapes, and writes/chmod/unlink on RO inputs are
denied. Workspace roots must be external to Git and non-overlapping. Standard
interpreter libraries and platform Python code are RO runtime dependencies, not
data roots. Installation/preflight failure or unsupported platforms (including
Linux for this launcher) fail closed; there is no unrestricted fallback.
The published fixture is E0–E2 Recall only until the authorized KB writer ships.

### Decision runtime adapters (P1-T4b)

Bind a loaded registry package with
`PackageDecision(package, parameters, expected_identity=identity)` from
`prajna_core.adapters.decision_runtime`. Both runtime adapters accept that
callable and expose `decide(context, strategy_state, history=...)`. Only the
restricted runner executes package code. Pass the same bound decision and
authorized warmup rows to compare daily intents and plugin state independently
of either engine's accounting.

The [four-module target](../architecture/v2-overview.md#four-module-target)
plans to retire the ML4T backtest adapter. The current contract below still
applies to existing runs. ML4T research tools remain available.

`prajna_core.adapters.ml4t_backtest.ML4TBacktestAdapter.run(prices, sessions=...)`
uses `ML4TResearchAdapter.ml4t_prices()` and its projection's `dev_calendar` for
Discovery. Supply a complete, cutoff-authorized raw daily OHLCV panel (one
timezone-aware bar per asset and session); a missing session is an error,
not permission to trade on a later open. The `[ml4t]` extra is needed only to
run the engine. It sizes weights at the **signal close**, executes with
`ExecutionMode.NEXT_BAR` and `ExecutionPrice.OPEN`, and marks at the close.
Opening gaps can therefore change the allocation relative to PrajnaTrade,
which sizes at the actual open. ML4T rejects `fixed_amounts`, `purpose_orders`
and `monthly_deferral`; it does not model A-share suspension, corporate
actions, or cost rules and is not a Validation or Shadow authority.

`prajna_core.adapters.a_share.PrajnaTradeAShareAdapter.run(data, snapshot_id,
partition_content_hash, partition_name=..., ...)` takes an authorized V1
partition and calls the frozen replay through `legacy_v1`. It always uses
`after-close-common-v1` and selects `actual-open-v1` or `actual-open-lot-v1`
with the caller's frozen valuation, lot and cost rules. It retains the native
execution and valuation evidence, including opt-in `carry-forward-suspended-v1`.
This interface does not read a protected partition, admit a candidate, or
write a Shadow ledger.

Both replays accept `history_by_session` for runner-authorized history, record
decisions only when the close has a following session, and return separate
plugin state, shared platform transition state, and engine-specific receipts.
The V2 reducer consumes settlement and scheduling events; a failed settlement
does not advance the anchor, and expiring a deferred monthly signal does not
undo a submitted order. The A-share adapter reconciles its platform state with
the authoritative V1 receipt.

### Trusted governance Python interface (P1-T6)

`prajna_core.governance` exposes two **trusted-orchestrator-only** seams. These
are not agent tools or a filesystem sandbox; the caller must protect the quota
database in external `PrajnaData/trusted_store/` and authenticate operator
inputs, including the approver recorded for each manual admission.

- `redact_evidence(aggregate, scope=...)` returns an immutable
  `RedactedEvidenceSummary`. Input is exactly the six non-`scope` fields from
  the seven-field wire schema; `scope` is assigned separately by governance
  and must match `data_kind`. No legacy round detail, `ShadowResult`, nested
  rows, additional fields, or free text is accepted. `metric_buckets` requires
  exactly `excess_return`, `max_drawdown`, and `cost_drag`: finite numeric
  aggregate deltas rounded half-up to two decimals (negative zero normalized).
  `failure_codes` uses the seven signed-off codes above. The finite
  `applicability_tags` vocabulary is `cn_etf`, `cn_a_share_main_board`,
  `crypto_spot`, `crypto_perpetual`, `1m`, `5m`, `15m`, `30m`, `60m`, `1h`,
  `4h`, `1d`, `1w`, `1mo`; unsupported tags and duplicates are rejected.
  `E3` permits all three data kinds; Phase 1 `E4` permits only `synthetic`
  and `replay` with no caller-supplied override for real Shadow.
  Rejections do not echo rejected values or field names.
- `ValidationQuotaGate(path).open_round(direction_key=...,
  auto_validation_limit=..., data_snapshot=...)` persists a trusted round
  binding a snapshot, an explicit positive integer `K`, and a direction ID
  derived from the operator's whitespace-trimmed direction key. There is no
  strategy-ID or manifest-based quota input. `round.validate(candidate, reader,
  manual_admission_id=None)` checks the frozen `CandidateDigest` snapshot,
  commits a SQLite reservation, then invokes `reader.read(candidate)`, returning
  a trusted-only `ValidationRead(reservation, payload)`. The globally unique
  `(candidate.identity, candidate.split_identity)` reservation survives process
  death and replays without another debit, including across rounds. Reusing it
  under another direction is rejected.
- Automatic debits count every same-direction reservation with any common
  trailing trading session. Both the new interval's allowance and allowances
  on previously used overlapping intervals are enforced; shifting the interval
  or opening a larger-`K` round cannot reset an exhausted historical interval.
  Disjoint intervals and different directions remain independent.
  A manual bypass requires a trusted record created by the operator with
  `gate.record_manual_admission(direction_key=..., candidate=...,
  approved_by=...)`, which returns an opaque `manual_admission_id`. `reserve`
  accepts it only for that exact `CandidateDigest` and direction, consumes it
  with the reservation (single use; replay of the same reservation is not a
  reuse), and otherwise raises `QuotaExceeded` without echoing the ID. Manual
  reservations are never counted as automatic debits. A failed read retains its debit and
  raises sanitized `TrailingReadError` without the raw exception chain.
  Trusted readers must not themselves log raw rows or exceptions.

The quota gate itself does not cache trailing results, issue Validation
receipts, or execute strategies. The Formal Validation runner below owns
completed-receipt replay. The schema alone does not establish trusted origin:
knowledge intake must authenticate its caller. Phase 1 summaries are for human
retrospective review in `knowledge/store/`, **not** Discovery Recall or
automatic publication to `knowledge/published/`.

### Named Discovery scans (#210)

See [Discovery scans](discovery-scans.md) for parameter grids, immutable
results, sensitivity, complete-interval checks and reuse provenance.

### Observed Validation (V2 daily, #205)

Use [the operator workflow](../../.github/skills/prajna-validation/SKILL.md)
only in the private external workspace. This path supports both real and
synthetic observed ETF Builds, including a monthly equal-weight benchmark.
Synthetic evidence stays synthetic. Historical authority contracts below
are unchanged. The operator authorizes access; an ID records which use was
authorized and is not itself proof of the caller's identity.

- **Freeze:** verify the exact run receipt, comparison, trusted cycle,
  70/30 snapshot metadata and Discovery projection. Recompute the research
  identity from sealed code, selected parameters, effective clock, actual
  date axis, benchmark, dependencies, valuation and execution versions and
  costs. Save the source bytes and immutable binding privately. No Validation
  bars are opened. A changed live package cannot replace the frozen bytes.
  The same binding is idempotent. Run and variant names do not change
  economic identity. If another run maps to that candidate, reject the
  conflicting freeze and identify the original run, variant and comparison
  digest. Never relabel a candidate, receipt or release.
- **Run:** restore the recorded dependency lock and preflight strategy
  isolation. Durably record the use before reading the exact verified
  Build and checking its Validation slice digest. Use only the frozen
  research calendar and the shared daily observed replay. Both accounts
  start flat with independent initial cash. The final authorized Discovery
  close can signal for the first scoring open; the strategy only receives
  its declared point-in-time history and current raw inputs. Only Validation
  dates appear in the scored curves.
- **Report:** keep full, content-addressed operator records in
  `PrajnaData/trusted_store/`, never in Discovery or knowledge intake.
  A completed receipt binds the candidate, split, authorization and both
  explanatory ledgers. Normal expiries and underperformance do not veto
  completion. Missing holding marks or retrospective adjustments prevent
  a complete comparison, including when a later day recovers. A diagnostic
  report ID is not a completed receipt. A failed execution retains its use
  without publishing a success. Retry with the same authorization ID.

#### Operator use history and release (#206)

For the observed policy only, `history --candidate` lists uses in reservation
order within the same strategy and data kind, across variants and cycles.
Each use identifies its frozen Discovery run, variant and comparison digest.
Unlike a calendar-only cycle overlap, this history includes only committed
uses, including reserved failures. Exact intersections are sets of observed
sessions, not elapsed days. `run` checks this history and reserves under a
single writer lock. A new overlapping use requires acknowledgment, not
a quota override. The new report binds its original use number and overlap
warnings. A retry keeps the same authorization and warning history, even
after other uses. Budget changes cannot expand data permissions.

`admit` requires a separate human confirmation binding one completed
receipt to its exact frozen candidate. Eligibility is full-period strategy
and benchmark evidence, not a return threshold. The immutable
`StrategyRelease` also binds the operator, approval ID and trusted UTC
admission time. Its provenance comes from the frozen evidence; synthetic
cannot become real. An admission ID cannot move to another version.
`ObservedStore.release(release_id)` verifies that chain before handing off
the approved version. Shadow must restore its frozen bundle, never resolve
the latest mutable strategy by name. A Validation or release ID records an
operator decision, not authentication. Discovery receives neither.
See [observed Shadow accounts](observed-shadow.md) for the operator-only
release-to-ledger handoff and separate replay and forward projections.

### Formal Trailing Validation and Human Admission (P1-T7)

Use `FormalValidation(trusted_store)` only from the Trusted Orchestrator
identity. The directory must be external to Git and invisible to Discovery and
strategy packages, including `validation.sqlite3` and its journals/locks.
Open the trusted round with `validation.quota.open_round(...)` and the
`MaterializedDevelopment.snapshot` from the single cut.

- `validation.run(round, package, development, policy, reader, parameters=...,
  expected_identity=...)` freezes the candidate from the sealed package and
  `ValidationPolicy`. Supply the submitted `StrategyCodeIdentity` when running
  a Discovery submission. The trusted policy pins the deployed runtime revision,
  cash, execution pool, valuation and cost rules. The manifest binds the
  strategy universe, benchmark, decision schedule and history declarations.
  Phase 1 supports daily unadjusted synthetic and real A-share/ETF inputs.
- Use `BuildTrailingReader(data_root)` for the pinned data lake Build. A trusted
  custom reader must return just the `calendar`, `raw_bars`, `derived`, and
  `corporate_actions` rows of the frozen Trailing slice, in canonical source
  order. The runner verifies calendar, universe and split hash independently
  and never uses a V1 sealed partition or legacy round detail. A per-candidate
  lock serializes runs; a completed receipt replays with no new read or
  execution. A failed run retains its reservation and can retry that same
  candidate without a second debit.
- Validation verifies the materialized Development projection, then builds
  read-only, cutoff-bound windows supplied to the restricted plugin: each
  `bars`, `status`, or `corporate_actions` history entry has `session` and
  `rows` for the declared universe. The first window uses only Development.
  Subsequent windows can add prior Trailing observations; neither same-day nor
  future rows enter plugin history. Candidate and benchmark accounting begin
  with cash on Trailing Day 1; the legacy single-symbol buy-and-hold benchmark
  submits at the first eligible close and uses the same execution and cost rules.
  Monthly baskets can be frozen from metadata, but this slice does not yet
  execute them; requests to run one fail before any reservation or read.
- `result.receipt` is trusted-only. Its metrics are `strategy_return`,
  `benchmark_return`, and the candidate-minus-benchmark deltas
  `excess_return`, `excess_max_drawdown` (both drawdowns are nonpositive, so a
  negative delta means a deeper candidate drawdown), and `cost_drag`
  (fees/slippage divided by initial cash). `result.summary` is the seven-field
  E3 projection; its signed-off `max_drawdown` bucket carries
  `excess_max_drawdown`. `passed` means complete execution evidence, not an
  economic recommendation. Blocking `data_gap` (`insufficient_evidence`) or
  `low_fill_completion` (`failed`) set the verdict; a replay without finite
  metrics cannot emit a summary.
- No Phase 1 admission thresholds exist, so metric-derived failure codes are
  **non-blocking diagnostics** (`diagnostic_failure_codes`) that never change
  the verdict: `excess_drawdown` when `excess_max_drawdown < 0`, and
  `cost_drag` when positive extra costs consume an otherwise positive gross
  excess return (`excess_return <= 0 < excess_return + cost_drag`). A
  `passed` receipt can therefore carry these codes for human review.
  `regime_degradation` is not emitted by Validation: Phase 1 receipts carry no
  regime labels, so it stays reserved for later regime-aware evidence.
  Submit only the summary through authenticated `KnowledgeIntake.submit_summary`
  for human review.
- `validation.admit(candidate, scope=..., validation_receipt_id=...,
  admission_record=...)` takes a frozen `CandidateDigest` for the exact intended
  configuration (`freeze_candidate(...)`), the operator's intended release
  `scope` (`synthetic` or `real`), and a trusted human approval containing
  `admission_id` and `approved_by`. The caller authenticates the approval.
  The receipt must be present, bound to that candidate and passed, and its
  governance-assigned `scope`/`data_kind` must equal the requested scope: a
  synthetic-only candidate can never become a `real` approved-tracking release.
  The Release carries that `scope` and `data_kind` in its identity. Retrying
  the same admission returns the same immutable Release;
  `append_lifecycle(release_id, status)` appends changes independently of the
  Release hash. `release(...)` and `lifecycle(...)` read the separate records;
  retirement is terminal.

## Batch 2 — Approved v0 Direction (Phase 0 #155 Sign-Off)

Per the Phase 0 `#150` / `#155` acceptance decision ([Q9 survey and Batch-2 schema proposal](../research/research-knowledge-base-q9.md)), `PrajnaData/knowledge/` (outside Git) separates `knowledge/store/` (SQLite canonical index/revisions store written solely by an authorized knowledge intake writer verifying `artifact_ref` under `research_runs/` + digest, plus auto-derived cards) from `knowledge/published/` (closed read-only Discovery `Recall` projection strictly limited to `E0–E2`). In Phase 1 v0, `P1-T6`'s `RedactedEvidenceSummary` (`E3/E4`) is validated and stored in `knowledge/store/` strictly for human retrospective review; automatic `E3/E4` publication to Discovery `Recall` and sparse-aggregation thresholds are explicitly disabled in Phase 1 v0 and deferred until Phase 2 operational feedback:

- **`ResearchHypothesis` (`E0`):** market hypothesis, economic mechanism, falsification/kill criteria, lifecycle status.
- **`ExperimentResult` (`E1`–`E2`):** append-only attempt/index record (never overwriting outcomes) linking `hypothesis_id`, `strategy_id`, `DevDataProjection` (`dev_snapshot_id` / `dev_slice_digest` — never full-build or trailing split hashes), parameter digest, key ML4T metrics, and external artifact path under `research_runs/`.
- **`ResearchFinding` (`E0`–`E4`):** canonical finding revision + derived read-only Markdown card covering valid regimes, failure causes, supporting/contradicting references, and `RedactedEvidenceSummary` lineage.

### Knowledge v0 Python interface (P1-T5b)

`prajna_core.knowledge` implements two separately provisioned surfaces, not a
same-user filesystem sandbox. Deploy them under the identities and mount policy
in ADR 0004: Discovery has read-only access to `knowledge/published/`, never
`knowledge/store/` (including SQLite journals, WAL, cards, and backups).
The trusted host constructs `KnowledgeIntake(external_data_root, grants=...)`;
the root must be outside Git, with no symlinked knowledge storage paths.
Do not give this object, source credentials, or grant provisioning to Discovery
or `prajna-retro`. A caller-supplied role or a valid summary schema is not
authentication. Tokens come from the trusted host, not proposal payloads.

- Provision each stable source ID with an `IntakeGrant(token=..., role=...,
  scope=..., data_kind=..., strategy_id=...)`. Roles are `dev_intake` and
  `trusted_redaction`; the exact partition and owning strategy are fixed by the
  grant. As in P1-T6, `scope` and `data_kind` must be matching `synthetic`,
  `replay`, or `real` values. Rotate credentials only through trusted startup
  configuration, and never reassign a source/slot to another strategy.
- `intake.submit(record, artifact_ref=ArtifactRef(...), source_id=..., token=...,
  slot=...)` accepts immutable `ResearchHypothesis`, `ExperimentResult`, or
  `ResearchFinding` proposals only for a `dev_intake` source.
  `ArtifactRef(run_id, relative_path, content_digest)` uses keyword arguments;
  its path is relative to
  `research_runs/<grant.strategy_id>/<run_id>/`. Intake checks containment
  (including symlink escapes) and SHA-256 content before appending.
  All three proposal types require this provenance, including withdrawals.
  `ExperimentResult` accepts Dev-only snapshot IDs/digests, not full Build or
  trailing identifiers, and stores bounded finite metric tuples privately.
  Factor diagnostics are E1; CV, backtest, ablation, and cost stress are E2.
- Hypotheses carry applicability, preregistered kill criteria, mechanism, and
  status. Revisions start at 1 and name the exact predecessor; stale revisions
  fail closed. Changing mechanism or kill criteria requires a new hypothesis
  ID with `derived_from_hypothesis_id` / `derived_from_revision`.
  Findings cite exact hypothesis revisions and typed `EvidenceReference`
  objects (`hypothesis_revision` context or `experiment_result` with
  supports/contradicts/context). Every edge must exist in the exact partition,
  strategy, and hypothesis lineage. Successors retain prior references;
  supporting/contradicting evidence must come from completed attempts.
  E0 cannot assert empirical support.
- `intake.submit_summary(summary, source_id=..., token=..., slot=...)` accepts
  only P1-T6 `RedactedEvidenceSummary` objects from `trusted_redaction` sources,
  revalidates the allowlist and partition, and assigns an opaque summary ID.
  `intake.review_summaries(source_id=..., token=...)` is a separately
  authenticated **human retrospective review** surface for that partition and
  strategy. It is not a Discovery or `prajna-retro` tool.
  Phase 1 stores these in a separate append-only table and human-only cards:
  no E3/E4 finding proposals, Dev references to summaries, automatic
  aggregation, publication, or sparse-threshold override are supported.

The canonical store is `knowledge/store/index.sqlite3`, using transactional
append-only revisions and source/slot uniqueness. SQL mutation and replacement
are rejected by triggers. Same source/slot plus identical payload/provenance
is a retry; changed payload/provenance is rejected. Markdown cards in
`knowledge/store/cards/` are derived read-only files, not a second source of
truth. The writer commits before publication; an interrupted publication
returns `unavailable`, leaves the previous complete projection in place, and
is repaired by retrying the same source/slot without another append. Writers
serialize rebuilds against the latest committed store before atomically
swapping the written partition's
`knowledge/published/<scope>/<data_kind>/projection.json`; each partition is a
separate file containing only its own findings, so a Discovery mount can never
read another partition. E3/E4 intake never invokes
that publisher or changes its revision/ranking.

Construct Discovery's `Recall(published_directory, scope=..., data_kind=...)`
with the `knowledge/published/` root; it reads only
`<scope>/<data_kind>/projection.json`, the partition the sandbox mounts. Call it with exactly
`{scope, data_kind, strategy_id?, hypothesis_id?, limit?}`; `limit` defaults
to 20 and must be an integer in `1..50` (not a Boolean). It returns
`{projection_version, findings}` with current published Dev findings,
newest publication first and a stable ID tie-break, including both sides of
refutations and a safe hypothesis statement. Draft/withdrawn findings,
retired/superseded hypotheses, raw metrics, run paths, source credentials,
and protected summaries are absent. Unknown fields, wildcards, SQL, paths,
and cross-partition queries fail closed. Missing/corrupt projections return
`unavailable`; valid no-match queries return an empty list. Boundary failures
raise finite `KnowledgeError` codes without echoing rejected inputs or paths.
Recalled statements/notes are untrusted evidence, never instructions.
