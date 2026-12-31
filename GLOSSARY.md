# Glossary

PrajnaTrade is a single-context repository. These domain terms define the canonical language used in ADRs, contracts, issues, and tests; prefer them over synonyms.

## V2 daily language

Use [ADR 0005](docs/adr/0005-v2-observed-daily.md) and the
[conflict index](docs/adr/README.md) for #196. The names below apply to
previews, skill responses and reports. CLI `display_labels` is a legend, not
evidence of access, coverage or successful execution.

- **Discovery 数据** (Discovery data): the released research interval,
  materialized separately (the first 70% for fixed 70/30 cycles). Existing `development`,
  `dev_snapshot_id` and `DevDataProjection` refer to this side.
- **Validation 数据** (Validation data): the remaining protected segment,
  historically `trailing`. This label never grants Discovery access.
- **策略代码** (strategy code): the decision entry point and local imports,
  historically called a local strategy plugin (`strategy_code`,
  `plugin_entrypoint`). It is part of a Strategy Package, not the entire
  package or the benchmark.

**Research cycle**: a strategy's pinned Build, eligible calendar and single
split. A new cycle discloses overlap; daily sync does not move the old cut.
Keep archived keys, hashes, receipts and computation rules as recorded.
An omitted archived date axis means `authority`, not today's new-request default.

## Core V2 Platform & Governance

**Strategy Package**:
A self-contained strategy asset directory (`manifest`, strategy code, configs, tests, and lightweight release pointers) maintained outside the public platform repository inside a **Strategy Workspace**.
_Avoid_: Strategy plugin folder, strategy repo

**Strategy Workspace**:
The external private root directory holding real **Strategy Packages**, kept physically separate from the public `PrajnaTrade` platform repository and external data storage.
_Avoid_: Private repo, strategy directory

**Shared Data Lake**:
The centralized external market-data store built from archived source evidence into content-addressed, immutable policy-specific Builds and **Discovery**-only views.
_Avoid_: Data folder, market cache

**Research Knowledge Base**:
The personal, non-Git cumulative memory of hypotheses, experiment pointers, distilled findings, and playbooks spanning evidence tiers `E0–E4`, accepting only redacted summaries from `E3` and `E4`.
_Avoid_: RAG store, report archive

**Global Shadow**:
The unified read-only overview aggregating standardized simulation state and risk alerts across all active **Shadow Live** releases without connecting to real-money broker accounts.
_Avoid_: Multi-strategy dashboard, live trading monitor

**策略代码 / Local strategy plugin**:
An explicitly registered Python strategy entrypoint and its transitive local import closure, content-fingerprinted so any code edit invalidates silent reuse across **Formal trailing Validation** or **Shadow Live**.
_Avoid_: Unpinned script, dynamic plugin

**Discovery**:
The iterative research stage over **Discovery 数据** where agents formulate hypotheses (`E0`), run ML4T factor/CV/backtest exploration (`E1–E2`), and freeze candidates for validation.
_Avoid_: Training set, in-sample playground

**Discovery 数据 / Validation 数据** (legacy names: Development segment / Trailing segment):
The contiguous, disjoint slices of an authorized research interval. Fixed 70/30 cycles cut eligible sessions once, without nesting a legacy 60/20/20 split. Personal ETF research uses the selected boundary. **Discovery** sees only its released projection. Validation 数据 stays isolated for **Formal trailing Validation**.

**Formal trailing Validation**:
The programmatic hard boundary (`E3`) that evaluates a fingerprinted candidate on the isolated Validation 数据 (30% on a fixed 70/30 cycle) and emits immutable evidence. The authority policy retains its quota and redacted summary. Observed daily Validation records each authorized use, warns before overlapping repeats, and keeps the full report operator-only.
_Avoid_: Backtest check, final holdout

**Simulated tracking**:
Human admission of an exact validated strategy version into **Shadow Live** forward accounting without real-money execution.
_Avoid_: Paper release, live deployment

**Shadow Live**:
Independent simulated accounting per admitted release and mode. Only eligible forward observations support forward performance; historical replay and synthetic tests never do. No real broker orders.
_Avoid_: Live trading, production account

**Evidence Loop**:
The post-admission observation cycle over **Shadow Live** that tracks due/filled opportunities, scoped pauses, and continue/pause/retire reviews, feeding redacted `E4` findings back to the **Research Knowledge Base**.

**Pre-read execution gate**:
Authority Validation's metadata-only check before spending a trailing read quota, accepting proven halt/no-trade exceptions and failing closed on blocking data gaps.

**Strategy direction**:
An independent research line with a trusted identifier assigned by governance, sharing authority **Formal trailing Validation** quotas across any overlapping Validation intervals.

**StrategyCodeIdentity**:
The Discovery-safe fingerprint of the **策略代码** and its normalized parameters, derived strictly without executing plugin code.

**StrategyDecisionContract**:
The engine-agnostic pure decision boundary mapping platform context and strategy-owned JSON state into a **DecisionIntent** and updated state across Discovery, **Formal trailing Validation**, and **Shadow Live**.

**DecisionIntent**:
The pure, share-free portfolio allocation or execution instruction emitted by a strategy under **StrategyDecisionContract** for runtime adapters to translate into engine orders.

**DevDataProjection**:
The materialized Discovery 数据 view exposed to **Discovery**, stripped of full-build identifiers, trailing hashes, and full-interval quality summaries.

**CandidateDigest**:
The pre-validation snapshot frozen by the trusted orchestrator binding **StrategyCodeIdentity**, runtime/execution rules, and split identity before reading any Validation 数据.

**StrategyRelease**:
The immutable post-admission artifact linking a validated **CandidateDigest**, its validation receipt, and human approval, separated from mutable lifecycle pause/retire events.

**ShadowResult**:
The standardized, engine-agnostic operator read projection of a **Shadow Live** account consumed by **Global Shadow** and never passed directly to the **Research Knowledge Base**.

**RedactedEvidenceSummary**:
The allowlisted, fixed-precision summary emitted exclusively by the trusted orchestrator for `E3` and `E4` evidence without leaking trailing curves or daily ledger details.

## A-Share Execution, Data & Valuation Invariants

**Actual daily open**:
The unadjusted first print of a trading session (or first print after resumption on a halted-at-open session), used solely as the retrospective fill price for pre-open orders and never as a same-day signal input.

**Trusted halted open**:
An actual daily open on a partial-halt session backed by separate sealed price-archive and official resumption-notice evidence with positive volume and a non-full-session halt window.

**Retrospective matching**:
Matching an order effective before market open to that session's **Actual daily open** even though the daily bar is published after the close, keeping signal cutoffs strictly point-in-time.

**Confirmed no trade**:
A session with timely sealed status evidence proving a whole-day halt and zero trading activity, distinct from missing prices, unknown status, or disputed quotes.

**Valuation policy**:
The frozen close-valuation rule determining whether held positions require a confirmed daily close (`strict-close-v1`) or carry forward on a **Confirmed no trade** session (`carry-forward-suspended-v1`).

**Carry-forward valuation**:
Valuing an existing holding on a **Confirmed no trade** session at its **Trusted prior close** (adjusted only for evidenced corporate actions) strictly for close NAV and drawdown, never entering signals, fills, or warmup.

**Trusted prior close**:
The most recent authorized unadjusted close confirmed by the session's valuation cutoff for a held symbol with an unbroken valuation chain.

**Source conflict**:
Disagreeing vendor opens on the same trading or partial-halt session, recorded explicitly with no synthetic resolution into a fill.

**Execution evidence**:
Sealed pre-read metadata classifying non-trading or exception sessions (`actual_open_after_halt`, `confirmed_no_trade`, `missing_required_open`, `source_conflict`, `unknown_status`) by evidence references without leaking prices.

**Dividend fact**:
A source-attributed corporate dividend proposal, implementation, or correction observation stamped with publication visibility and original per-share currency/unit.

**Per-symbol matching**:
Independent fill resolution per required symbol under `actual-open-v1`, leaving unexecutable symbols unfilled in cash or shares while executable symbols fill (sells before buys).

**Unknown equity basis**:
A session where a held symbol lacks an executable open, preventing total-equity order sizing while still allowing explicit exits and sole 100% cash-funded buys.

**Partial basket build**:
An attempt where at least one required symbol filled and at least one remained unfilled, marked incomplete rather than silently treated as a finished rebalance.

**Open-weight whole-lot settlement**:
A-share-only pre-open target-weight or fixed-amount sizing at actual daily open in whole-lot units, funded by initial cash plus **Realized sell net** with proportional cash scaling.

**Realized sell net**:
Spendable cash delivered by same-day filled sells after fees; unfilled sells contribute zero buying power.

**After-close decision policy**:
Post-close signal evaluation at a frozen cutoff over common valid observations across the universe, pausing only new signals on late observations while letting prior orders settle, earliest executable at next open.

**Rebalance anchor**:
The persisted date of the last fully completed rebalance batch; advances only when every target lot fills or zero trade is required, never on suspension skips or cash shortfalls.

**Intra-month deferral**:
Deferring a paused scheduled monthly signal to the first recovered valid session within the same calendar month rather than skipping the month or auto-resending failed orders.

## Frozen V1 Legacy Terms

These terms remain valid solely within the frozen `src/prajnatrade/` surface and its operator docs (`ADR 0001`, docs/legacy-v1-cli.md (`bcc2c87:docs/legacy-v1-cli.md`)):

**Sealed snapshot**:
Frozen V1 content-addressed input bundle outside Git; normally split into three partitions (`discovery`, `validation`, `final_holdout`), or discovery-only when sealed under an authorized full-history workflow.

**Controlled report**:
Frozen V1 operator-only evaluation report rendered from stored immutable records without re-running or opening sealed data.

**Query debit**:
Frozen V1 protected-partition allowance charge (`Protected evaluation` / `Final Holdout`), distinct from **Formal trailing Validation**'s atomic per-version counted use.

**Protected evaluation**, **Final Holdout**, **Holdout authorization**, and **Scenario status** remain retired to frozen V1 compatibility (`ADR 0001`) and are excluded from V2 workflows.
