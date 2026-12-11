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
   The existing explicit-range sync below rejects unresolved `auto` before data
   access. Report this capability gap until automatic acquisition is available;
   never replace it with guessed dates or overwrite an explicit request.
   Use `frequency: 1d` and
   `price_basis: unadjusted` for Phase 1 sync. See the
   [synthetic template](../../../examples/strategies/demo_template/manifest.yaml)
   for the manifest layout.
   Declare cold-start `warmup_sessions` and `history_requirements` separately.
   A cash-only Define starter uses `0` and `{}` without manual input. Any later
   strategy lookback must use genuine authorized observations. A research brief
   is optional and is never a prerequisite for this data workflow.
2. **Sync (trusted orchestrator only).** From `prajna_core.data.requirement_sync`,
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
3. **Slice (trusted orchestrator only).** From `prajna_core.data.development`,
   call `materialize_dev_build(data_root, build_id=..., dev_snapshots=..., history_range=..., as_of=...)`
   with the immutable Build ID, a `DateRange` matching the full authorized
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
