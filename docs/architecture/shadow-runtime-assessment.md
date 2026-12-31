# Shadow Runtime Assessment (Phase 0, #154)

> Historical assessment of the previous runtime. The current [single-package scope](v2-overview.md#scope-and-transition) separates synthetic Shadow checks from existing scheduled accounts.

**Recommendation:** Retain PrajnaTrade's `shadow.py` as the A-share daily
Shadow Live accounting authority. Do not adopt `ml4t-live`'s built-in Shadow
matching for this market. Lock the operator read model independently of that
decision in Phase 1 Batch 1, subject to the maintainer's [#150 acceptance
gate](https://github.com/ZombieIce/PrajnaTrade/issues/150). This is an assessment,
not an adapter, contract type, engine switch, or authorization to route orders.
Adapter/type work in `src/prajna_core/` depends on #151.

## Evidence and runtime comparison

The [#154 spec](https://github.com/ZombieIce/PrajnaTrade/issues/154) and parent
spec pin [ADR 0004][adr4], the [V2 overview][v2], the [V2 contracts][contracts],
and the [glossary][glossary] at `4d6ae72847411a8e7945649289df3c3304a24c1f`.
The [runtime](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/src/prajnatrade/shadow.py),
[scheduler](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/src/prajnatrade/shadow_schedule.py), and existing tests
were inspected at `9a11b44e84d0ab85ff6266bee32b7ba0408db5f6`.
Upstream evidence is the official [`ml4t/live` v0.2.0 release
commit][upstream] (`32aded14cd140f2b88536a5fcb38a9a726976030`), not a mutable
README or a claim that upstream passed the PrajnaTrade goldens.

| Requirement | PrajnaTrade today | `ml4t-live` v0.2.0 and fit |
| --- | --- | --- |
| Actual daily open ([ADR 0002](../adr/0002-actual-daily-open-execution.md)) | A signal schedules an intent for the next authorized session. Both recorded submission and durable commit must precede that session's 09:30 Asia/Shanghai open. The next batch retrospectively matches at the unadjusted first print, including a partial-halt resumption open with positive volume and separate price and resumption evidence. Missing, conflicting, or no-trade opens cannot produce fills. The next open is never an input to the signal that generated the order. Frozen legacy policies keep their recorded behavior. | `SafeBroker` returns `FILLED` for the entire accepted quantity during submission and immediately mutates its `VirtualPortfolio`; it does not send the order to the underlying broker. The price is the supplied limit or the available market/position price, not a calendar-bound future first print ([submission][submit], [price selection][price], [existing integration assertion][upstream-fill-test]). At the decision cutoff this settles too early; just delaying the call until the next bar does not prove a durably accepted pre-open intent, the correct price evidence, or a terminal missed deadline. |
| Whole-lot settlement (`actual-open-lot-v1`) | Freeze target weights/fixed amounts or purpose intents before the open; size at executable opens in frozen A-share lots. Settle sells before buys, using realized sell proceeds net of costs, with proportional cash scaling and no buying power from unfilled sells. Missing opens can leave unknown equity basis; incomplete batches do not advance the rebalance anchor or auto-resend. A satisfied zero-trade batch can advance it. | Quantity is already supplied at submission; virtual inventory tracking and generic risk limits do not establish A-share sizing, sell financing, shortfall or rebalance-anchor parity. Keep the existing rules. |
| Suspended valuation ([ADR 0003](../adr/0003-suspended-holding-carry-forward-valuation.md)) | `strict-close-v1` requires a confirmed close for held symbols. Opt-in `carry-forward-suspended-v1` uses an unbroken Trusted prior close only on evidenced Confirmed no trade, applies evidenced actions, keeps dividend receivables separate from spendable cash, and resumes on actual close without double adjustment. Carry-forward is for close NAV/drawdown only, never signals, fills, sizing, or warmup. Missing/conflicting evidence fails closed. | Virtual account marks and cached-price fallbacks are not a confirmed-halt valuation policy. No equivalence established for valuation gaps, receivables, corporate actions, or A-share disposal tax lots. |
| Decision timing, warmup and scoped pauses | `after-close-common-v1` uses common valid observations by the frozen after-close cutoff (default 15:30 Asia/Shanghai); late inputs pause new signals without suppressing eligible prior orders. Monthly deferral can recover only within the same month; an unrecovered cycle is not executed. Release pause likewise permits settlement without new signals. Feed/execution/ledger/version blockers are scoped to the affected version; scheduler-level input failures may block the batch. The runtime builds its observation window from the verified feed (`_build_input`); existing cold-start fixtures cover history and an independent initial account. V2 additionally requires the trusted orchestrator to inject declared verified prehistory through the prior session at cold start, read-only, with current-session inputs supplied separately by their cutoff. The legacy fixture does not establish that restricted load/run identity or the V2 injection boundary. | The upstream engine consumes an async stream ([run loop][engine]); its feed/risk controls do not establish a finite calendar batch, common observations, the monthly state machine, scoped release failures, or trusted warmup injection. V2 does not need a resident per-strategy daemon. |
| Atomic replay and crash restart | `Ledger.freeze_input` commits a content-addressed input independently before computation. `Ledger.commit_day` publishes the result and `progress` in one SQLite transaction, with unique `(version_id, date)`, expected predecessor, actual persistence time, and content binding. Reruns verify and return `already_committed`; a crash before the day commit resumes from the frozen input or blocks on changed inputs, and a crash after commit does not duplicate fills. Catch-up can account for missed sessions but cannot backdate order eligibility. Scheduler ticks also persist deduplicated `MISSED_SIGNAL_DEADLINE` alerts. | Upstream has generation-checked durable state replacement, including the virtual portfolio, and a separate hash-chained JSONL audit journal ([state write][save], [persistence][persistence], [fault tests][upstream-persistence-test]). The accepted-order path saves state and then journals the fill; it can report acceptance with persistence confirmation failure and warn not to retry. UUID order IDs and timed duplicate checks are not a `(release, session)` replay key. The optional [quiescent trace export][trace] also needs caller-supplied fills/account checkpoints. These mechanisms do not show atomic publication of a calendar day, its fills and its progress. |
| Per-release isolation and Global Shadow | V1 normally uses one operator-selected `shadow.sqlite` with logical separation by `version_id`, which equals the V1 `release_id` in this runtime. That is not physical isolation. V2 Strategy Manager should do one compatible data sync and launch finite failure-isolated batches into `PrajnaData/shadow_ledgers/<strategy_id>/<release_id>/shadow.sqlite` with independent cash, positions, state and warmup. Global Shadow reads only `ShadowResult`; it neither opens engine-specific stores nor executes strategies. | A configurable store can host a single account, but upstream persistence and order traces do not supply this release binding, isolated SQLite layout, or a compatible read projection. Even a future use of upstream stream/risk tools would not make their virtual accounting authoritative. |

## `ShadowResult` mapping for Batch 1

Proposed lock: one latest verified accounting snapshot per trusted
`(strategy_id, release_id, scope, data_kind)` binding, with operational status
and alerts read at a consistent operator cutoff. Use a read-only ledger
snapshot; resolve the last committed day for the bound version using
`progress.last_committed_date` and `Ledger.verified_day`, checking both the
result hash and the frozen input hash and matching the release/artifact
identity. `D` below is that day's `result_json`; `I` is its verified
`input_snapshots.input_json`. A later attempted target may be blocked while
accounting still reflects `D`. Never present a stale account as belonging to
that failed target. A past `already_committed` response must not rewind the
latest account.

All keys below are required; `null` means unavailable or not applicable,
not a zero balance/return or an empty book. Before the first commit the
accounting date, numbers and collections are `null`; an opening account is
not a committed day. After a valid commit use empty collections only for
verified emptiness. Missing required identity, contradictory provenance,
or ledger integrity failure prevents publication of that accounting
projection; surface an operator error instead of filling defaults.

| Field | Exact source and interpretation |
| --- | --- |
| `strategy_id` | Trusted V2 Registry binding from `StrategyManifest.strategy_id` through the candidate/release identity chain, or an explicit trusted legacy migration binding. Not present in V1 `days` or `progress`; `D.execution.strategy` is an implementation selector, not this ID. Do not infer it from a plugin name, folder name, or candidate label. |
| `release_id` | The verified immutable release ID from the trusted store/registry. For V1 require `progress.release_id`, `progress.version_id`, `days.version_id`, `D.version_id`, and `D.release.release_id` to agree where a day exists, and verify `D.artifact_hash`/`I.release.artifact_hash` against the bound artifact. A physical directory name is not proof; a migrated V2 release with a different ID requires an explicit verified binding to its legacy ID and artifact. |
| `scope` | Required run scope from the trusted release/run binding, validated against the feed and committed evidence. For an unmigrated legacy release this is its verified `artifact.scope`, checked against `D.scope`, `I.data_kind` under V1 schema rules, and the authorized calendar/opening-account scope where present. V1 calls feed kind `scope` in the day and scheduler; `scope_pauses.scope` is a blocker category, not this field. Preserve scope on replay; do not overwrite it with the projection's `data_kind`. |
| `data_kind` | Required trusted provenance classification: `synthetic` for a synthetic run, `replay` for historical re-execution/reconciliation of real observations, `real` only for verified real post-admission forward observation. V1 `Feed`/calendar support only `synthetic` and `real`, and `I.data_kind` is omitted for the legacy synthetic encoding; that omission is readable only under the verified V1 format, not a V2 default. A V1 `real` label establishes real inputs, not forward timing. For real ETF reports, `_period_kind` supplies timing evidence from `committed_at`, the close and the next authorized open (`historical_reconciliation`, `postapproval_forward_observation`, or `unclassified_calendar_horizon`); it is not itself proof of admission or a verified run binding. Do not promote unknown/mixed lineage to `real`: separate replay/forward performance windows with a verified baseline, or withhold the affected projection/metrics until provenance is bound. |
| `as_of_session` | `days.date = D.date = progress.last_committed_date`, a trading-session date, not report generation, persistence time, or scheduler target. `null` with no committed day. |
| `cash` | `D.cash`, end-of-session spendable CNY after settlement, charges, and applicable flows/actions. No dividend receivables or unfilled sell proceeds. Do not replace a recorded deficit with zero. |
| `positions` | `D.positions` keyed by symbol: `quantity` (shares), `close` (actual confirmed unadjusted close or `null`), `market_value` (CNY), and `valuation_price`/`valuation_basis` from that holding when present. For strict-close rows without those keys, a held, valued position has `valuation_price = close` and basis `actual_close`; an unheld symbol has no valuation price and basis `not_held`. Keep carry-forward valuation price separate from actual close and preserve its basis. Do not infer acquisition/tax lots from quantities; `D.purpose_positions` and `D.acquisition_lots`, when present, are separate audit evidence. |
| `pending_orders` | `D.next_orders` in stored order, the intents for the next execution session **as of this committed snapshot**, not a live venue order book or an outstanding-intent count as of wall-clock now. Include only intents with recorded `persisted_before_deadline = true` and a valid `submitted_at < deadline`; use `D.orders` on settlement for outcomes (including `missed_deadline`), never recycle them as pending. Copy `order_id`, `symbol`, `signal_date`, `execution_date`, `submitted_at`, `deadline` and sizing intent: `side`, `quantity`, `target_weight`, `order_sizing_mode`, `fixed_amount`, `purpose_order` when recorded. A weight/amount intent can have no side or share quantity yet; never pre-size it or fill in a timestamp. An older shape with no deadline flag requires verification against its commit timestamp and deadline, not a default of `true`. |
| `fills` | `D.fills` for `as_of_session` only, in settlement order; join to the attempt by `order_id` when needed. Copy `date`, `order_id`, `symbol`, `side`, `quantity`, `raw_open`, `price`, `fee`, and `slippage`, retaining available `price_basis`, `open_evidence`, and lot/tax details as operator audit evidence. `raw_open` is the fill reference; `price` includes modeled slippage. Neither terminal unfilled attempts nor expected lots are fills. Do not synthesize venue IDs or execution timestamps for retrospective accounting. |
| `nav` | `D.nav` (CNY), the committed close account value, not an open or a quote: cash + marked holdings + dividend receivables. Preserve carry-forward marks and applicable cash/tax accounting; do not recreate NAV from cash and tradable quotes. |
| `flow_adjusted_return` | Cumulative decimal return from the beginning of the verified accounting window, not `investment.daily_return` or `report_summary.total_return`. Where `D.investment` is present, use `wealth_index - 1` for the full release history. Its daily factor is `NAV / (prior NAV + external_cash_flows.net)`, chained on the prior index; with an opening account lacking a prior mark, the first valued day seeds `1` and has no daily return. For an explicitly verified subwindow, rebase to its verified wealth baseline; never inherit performance from a different provenance window. For policies proven not to admit external flows, derive `D.nav / baseline_nav - 1`: use the verified previous NAV at window start, or the first valued day if the account legitimately has no prior NAV. Missing/unverifiable baseline or index, broken chain, or nonpositive denominator gives `null`, not a fallback to raw NAV return. Dividends and corrections are account activity, not external funding. |
| `drawdown` | Current nonpositive decimal drawdown, not worst historical drawdown or an absolute percentage. Compute `W_today / max(W_baseline, W_1, …, W_today) - 1` over the same verified window as the return, with rebased flow-adjusted wealth `W`; for verified no-flow history NAV gives the equivalent ratio. The window includes the baseline. Missing/invalid wealth, broken history or unverified peak yields `null`; do not use comparison `max_drawdown` or opportunity `max_abs_drawdown`. |
| `run_status` | Proposed engine-neutral values (priority order): `ended` from terminal `progress.state`, `retired`/`paused` from verified effective lifecycle at the operator cutoff, `blocked` from a matching unresolved scoped pause or confirmed failed attempt, `not_started` when admitted but no committed day exists, then `committed_with_anomalies`/`committed` from `D.status`. If a higher-priority lifecycle state applies, retain any block in alerts. A replay response `already_committed` is an attempt outcome, not a new account state; use the verified day status. Do not use a historical `release_state_at_signal_point` as current lifecycle, or infer current attempt success from `progress` alone. |
| `alerts` | Operator records with source, session, code and category, plus available message, observation time and next action: join `scope_pauses` for the bound version (`session`, category `scope`, `code`, `message`, `recorded_at`), bound `schedule_notifications` (`date`, `code`, `message`, `observed_at`, `next_action`), `D.anomalies`, and same-day `D.orders` outcomes other than `filled`/`no_trade_required`. Include latest known blocked-attempt reason/anomalies where applicable, notably `scope_pause_not_recorded`; do not claim a failed write was durable. Pauses later than last committed date remain active; earlier ones are history. Scheduler notices are evidence of an observation, not proof it remains active; keep a batch notice with empty release ID batch-scoped unless the orchestrator explicitly binds it. Deduplicate using each source's native identity (and order ID for outcomes), preserve source distinctions, and never leak these messages outside the operator boundary. |

The binding, current lifecycle and latest attempt context are external
joins, not extra columns assumed to exist in V1. `days.status`,
`progress.state`, scheduler notices, and update responses are distinct
sources. The legacy stock-income path persists cash-flow/wealth fields
conditionally; the general ledger has neither a native `flow_adjusted_return`
field nor a native daily drawdown. Synthetic stock-income tests do not imply
support for a real dividend-stock Shadow feed (the verified real custom feed
path is currently schema 3 `cn_etf`; Phase 3 owns the dividend-stock feed).

**Operator only.** `ShadowResult` may feed Global Shadow and trusted operator
views. No raw projection, ledger rows, alerts/free text, operator logs, or
legacy `round detail` may flow directly to `prajna-retro` or `knowledge/`.
Only the trusted redaction entrypoint may publish `RedactedEvidenceSummary`
with explicit scope/kind, allowlisted fields, finite enums and fixed
precision/buckets. Real E3/E4 write-back remains disabled until it ships.

## Acceptance gate and reusable evidence

Phase 0 can conclude with a retain verdict. The maintainer confirms Shadow
authority and Batch-1 fields under #150 before Phase 1 proceeds. A future
engine switch requires a separately reviewed, pinned comparison on the same
authorized calendar, feed, release inputs and frozen rules, without modifying
upstream internals to make its built-in results pass:

1. **Replay parity:** Reconcile day-by-day intents, terminal order outcomes,
   actual fills and prices, cash/positions, NAV, dividend receivables/tax,
   returns/drawdown and rebalance/deferral state. Require exact identity,
   sequence, status, dates, lots/shares, and tax lots; absolute error
   ≤ 0.01 CNY for currency and ≤ 1e-6 for dimensionless metrics. Include a
   trusted resumed open, a halt/shortfall partial basket and satisfied
   zero-trade anchor, a suspension action and resumption, a late-close
   recovery and month rollover, and disposal tax across holding periods.
2. **Restart and isolation:** Prove equality to uninterrupted accounting with
   the same commitment clock: interrupt after input freeze, after computation
   before commit, and after commit before reporting; rerun the same day and
   catch up multiple days. No duplicate fills/flows or rewritten days; changed
   inputs fail closed and a missed pre-open deadline never becomes eligible.
   Prove separate release files/accounts, one blocked release not affecting
   another, read-only and cutoff-bound warmup injected by the trusted
   orchestrator, and no broker routing.
3. **Ledger mapping:** Compare all projected fields from both engines on the
   same goldens, including empty/unstarted, stale/blocked, paused, ended,
   partial and unfilled cases, and synthetic, replay and verified real
   lineage. Exercise missing tags, mismatched identities/hashes, and absent
   metrics without manufacturing zeros or labelling replay as real. Prove
   Global Shadow can consume the read model without knowing the engine and
   that the operator-to-knowledge boundary fails closed. A #152 backtest pass
   or upstream paper/Shadow tests alone cannot satisfy this gate.

Existing reference evidence (inspected; no new tests or upstream parity run):

- [`test_shadow_cli.py`](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/test_shadow_cli.py): next-open fills and
  duplicate reruns, persistence cutoff and backfill, pre/post-commit
  interruption, tamper rejection, paused settlement without new signal.
  [`test_shadow_schedule.py`](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/test_shadow_schedule.py):
  unavailable feed, deduped missed-deadline alert and feed scope mismatch.
- [`test_shadow_feed_v3_valuation_cli.py`](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/test_shadow_feed_v3_valuation_cli.py):
  trusted resumed and full-day halt cases, carry-forward/action parity,
  fail-closed gaps and changed frozen inputs.
  [`test_evidence_loop_cli.py`](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/test_evidence_loop_cli.py):
  per-version pause isolation and pause persistence failure.
- [`test_open_lot_settlement_cli.py`](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/test_open_lot_settlement_cli.py):
  open sizing and no phantom sell buying power.
  [`test_decision_timing_observations_cli.py`](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/test_decision_timing_observations_cli.py)
  and [`test_stateful_rebalance_cli.py`](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/test_stateful_rebalance_cli.py):
  late-data recovery, intra-month deferral/rollover, warmup/own account,
  restart, and zero-trade or incomplete rebalance anchors.
- [#74 public-CLI synthetic golden](../acceptance/issue-74-synthetic.md),
  [`test_stock_income_cli.py`](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/test_stock_income_cli.py), and
  [`test_issue124_stock_golden_cli.py`](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/test_issue124_stock_golden_cli.py):
  integration and stock-income flow, dividend, and disposal-tax oracles.
  These establish reference cases, not the V2 physical isolation,
  `ShadowResult` implementation, or real-stock feed capability.

[adr4]: https://github.com/ZombieIce/PrajnaTrade/blob/4d6ae72847411a8e7945649289df3c3304a24c1f/docs/adr/0004-v2-architecture-and-boundaries.md
[v2]: https://github.com/ZombieIce/PrajnaTrade/blob/4d6ae72847411a8e7945649289df3c3304a24c1f/docs/architecture/v2-overview.md
[contracts]: https://github.com/ZombieIce/PrajnaTrade/blob/4d6ae72847411a8e7945649289df3c3304a24c1f/docs/contracts/README.md
[glossary]: https://github.com/ZombieIce/PrajnaTrade/blob/4d6ae72847411a8e7945649289df3c3304a24c1f/GLOSSARY.md
[upstream]: https://github.com/ml4t/live/commit/32aded14cd140f2b88536a5fcb38a9a726976030
[submit]: https://github.com/ml4t/live/blob/32aded14cd140f2b88536a5fcb38a9a726976030/src/ml4t/live/safety.py#L1399-L1477
[price]: https://github.com/ml4t/live/blob/32aded14cd140f2b88536a5fcb38a9a726976030/src/ml4t/live/safety.py#L1989-L2012
[upstream-fill-test]: https://github.com/ml4t/live/blob/32aded14cd140f2b88536a5fcb38a9a726976030/tests/integration/test_shadow_mode.py#L138-L168
[engine]: https://github.com/ml4t/live/blob/32aded14cd140f2b88536a5fcb38a9a726976030/src/ml4t/live/engine.py#L466-L520
[save]: https://github.com/ml4t/live/blob/32aded14cd140f2b88536a5fcb38a9a726976030/src/ml4t/live/safety.py#L2087-L2104
[persistence]: https://github.com/ml4t/live/blob/32aded14cd140f2b88536a5fcb38a9a726976030/src/ml4t/live/persistence.py#L293-L396
[upstream-persistence-test]: https://github.com/ml4t/live/blob/32aded14cd140f2b88536a5fcb38a9a726976030/tests/unit/test_secure_persistence.py#L319-L457
[trace]: https://github.com/ml4t/live/blob/32aded14cd140f2b88536a5fcb38a9a726976030/src/ml4t/live/engine.py#L1006-L1021
