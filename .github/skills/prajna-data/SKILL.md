---
name: prajna-data
description: Declare V2 Strategy Package data requirements, route authorized data sync and Development slicing, and report unmet data capabilities without scraping.
---

# V2 data requirements

1. **Declare.** In the external Strategy Package's `manifest.yaml`, list each
   `DataRequirement` under `data_requirements`: `universe`, `market` (matching
   the `StrategyManifest`), `data_kinds`, `frequency`, `price_basis`, and
   `history_range: auto` (from `prajna-define`) or an explicit
   `history_range: {start, end}` with quoted ISO dates. Automatic history asks
   acquisition to resolve evidenced available dates; it does not assert coverage.
   Resolve it only with the automatic-history entry point (step 2); the
   explicit-range `sync_requirements` still rejects unresolved `auto`. Never
   replace it with guessed dates or overwrite an explicit request.
   Use `frequency: 1d` and
   `price_basis: unadjusted` for Phase 1 sync. See the
   [synthetic template](../../../examples/strategies/demo_template/manifest.yaml)
   for the manifest layout.
   Declare cold-start `warmup_sessions` and `history_requirements` separately.
   A cash-only Define starter uses `0` and `{}` without manual input. Any later
   strategy lookback must use genuine authorized observations. A research brief
   is optional and is never a prerequisite for this data workflow.
2. **Automatic history (operator).** For a `prajna-define` ETF package with
   `history_range: auto`, run the public entry point (`prajna-data` once
   installed, or `python -m prajna_core.data`) against the external roots:

   ```bash
   python -m prajna_core.data plan --strategy etf_daily
   python -m prajna_core.data sync --strategy etf_daily
   ```

   Roots resolve like Setup (`--workspace`, or external root overrides).
   `plan` performs no market calls or persistent writes; before acquisition it
   names the unresolved coverage. On subsequent runs it reads verified archives to
   identify observed intervals, confirmed suspensions, missing sessions and the
   last pending or failed acquisition; dates beyond acquired evidence stay unresolved.
   A venue outage does not erase earlier verified coverage; check the last
   attempt's blockers separately. An explicit new authority archive does not
   inherit decisions from a different version with the same calendar.
   `sync` enumerates independent exchange listings,
   calendars, and halt/action disclosures before acquiring Tencent unadjusted bars
   and Sina factors. An explicit `--supporting-archive` is available for trusted
   archive-backed input; it is not required for the normal operator route.
   Preserved observations are reused by provenance and data kind; an omitted
   interior session stays retryable even when the response includes later bars.
   If a later request recovers it, the original collection time is preserved
   during archive replay, and the quote is unavailable to earlier decisions.
   Exit `3`
   (`retryable_failure` or `pending_publication`) identifies retry targets; exit
   `2` reports blockers before publishing a Development projection. Market gaps
   never become feature or order inputs. Safe provisional marks are valuations
   only and are marked in the A-share Development replay receipt. An actual open
   without a dated price band cannot fill an order, even without simulated
   slippage; the observation remains available for research and valuation.
   On `ready`, use `dev_snapshot_id` for isolated Discovery, with a new run name.
   A run name cannot reuse an existing directory. The operator verifies the
   projection identity before launching; the script reads `DEV_SNAPSHOT`.

   Reproduce a published Build in a separate private root without market calls:
   `python -m prajna_core.data rebuild --build <build_id> --replay-data-root <private-path>`.
   The replay receipt names replay scope and preserves the source data kind;
   it does not change the original Build identity or assert new market evidence.
3. **Explicit-range sync (trusted orchestrator only).** From `prajna_core.data.requirement_sync`,
   call `sync_requirements(data_root, requirements, supporting_archive, collected_at=..., price_provider=...)`
   with the manifest's validated requirements, the trusted supporting archive,
   a recorded collection time, and an explicit provider (`"tencent"` or `"tdx"`).
   The adapter deduplicates compatible requests by symbol and kind over their
   enclosing history interval. Phase 1 sync supports `cn_etf` and
   `cn_a_share_main_board` execution data, not fundamentals. See the
   [supporting archive contract](../../../docs/architecture/v2-overview.md#phase-1-provider-sync).
   For deterministic replay of the archived inputs, use
   `prajna_core.data.provider_build.rebuild_provider_build(data_root, replay_root, build_id)` in a separate root;
   do not refetch.
4. **Slice (trusted orchestrator only).** From `prajna_core.data.development`,
   call `materialize_dev_build(data_root, build_id=..., dev_snapshots=..., history_range=..., as_of=...)`
   for an explicit-range Build (automatic history slices itself), with the
   immutable Build ID, a `DateRange` matching the full authorized
   trading calendar, and the pinned `as_of`. Cut 70/30 once, never from a
   sealed V1 partition. Keep the trusted `DataSnapshot` private; mount only the
   materialized `DevDataProjection` under `dev_snapshots/` for Discovery
   ([materialization contract](../../../docs/contracts/README.md#development-materialization-and-discovery-research)).
   Discovery requests sync or slicing from the trusted orchestrator; it never
   runs these calls or accesses the underlying Build.

## Capability gaps

On unsupported requirements or incomplete coverage, emit a structured JSON
report with `stage` (`sync`, `slice`, or `discovery`), a `code` identifying the
gap, the unmet `data_requirement`, `scope`, `data_kind`, and a `next_action`
for the operator. Describe only caller-visible details; omit trusted paths,
credentials, full Build IDs, and Trailing information from Discovery reports.
Treat a blocked requirement as blocked: do not shorten its interval, silently
change vendors or price basis, fill missing observations, or add ad-hoc scraping
or provider fallbacks to research scripts.
