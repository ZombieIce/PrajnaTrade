---
name: prajna-data
description: Declare V2 Strategy Package data requirements, route authorized data sync and Discovery data projection, and report unmet data capabilities without scraping.
---

# V2 data requirements

For **personal ETF portfolio Discovery in a fresh managed workspace**, start
with an existing named dataset if one matches. Its source permission and
freeze are checked on use; do not request a separate study Grant, silently
migrate an old workspace or download again to start a new strategy.
For a new dataset, preview coverage with `prajna-data etf-history --preview
--symbols <codes...> --start <date> --end <settled-date>`. With source
permission for local retention, repeat the exact request using `--execute
--personal-research --dataset NAME`. Record the version, reuse and missing
coverage; an acquisition receipt is not a frozen dataset. Follow the
[named-dataset contract](../../../docs/contracts/etf-personal-dataset.md) for
`etf-dataset --name NAME` cut preview/confirmation and the
[Discovery workflow](../prajna-discovery/SKILL.md#etf-portfolio-preview).
A confirmed sibling cut is not permission to access another source.
The local #430 candidate indexes complete legacy hits during authorized
intake. Execute may fetch gaps. Keep pinned offline replay read-only.
For an authorized upgrade of an existing named freeze, use the exact source
symbols and dates with `etf-history --offline --personal-research --dataset NAME`
without a version. This publishes a derived layout for the original warmup
and Development selection only. No registration or cut is needed.
Never rerun intake merely to change parameters or shorten a scoring window.

For **existing grant-bound studies** only, continue through their original
frozen study and current grant; do not convert their records into personal
datasets. A recorded same-owner, same-source preference can register the
permitted scope during sync; check `discovery_registration`. Otherwise
use the explicit current grant. Natural expiry does not move its cut; see
the [legacy grant terms](../../../docs/contracts/etf-history.md#reference-build-and-fixed-cycle).

For **the default private daily history of 511260, 513300 and 518880** use the installed
`prajna-data etf-history --start <date> --end <settled-date> --preview`.
Only with current personal research and local archival permission use
`--personal-research` and switch to `--execute`; repeat or extend against the
same private data root. Reopen with `--offline --version <etf_handoff_version>`.
Follow the [operator and Discovery steps](../../../docs/contracts/etf-history.md)
to bind one authorized exploratory Build and cut. Keep handles, calendars,
rows and timestamps private. Distinguish actual transfers, reuse, assumptions,
missing periods and rejected fields. Never infer a Validation grant.

For **local daily packages**, confirm the source, archival permission and
independent SHA-256 first. Run `prajna-data import-daily --workspace <outer>
--file <package.json> --sha256 <digest>` as operator. For manual real/replay
files also pass `--source <expected-id> --license-reference <archive-id>
--expect-data-kind <real|replay>` from independent records. Stop if rights or pins are unknown. Never use the
package itself as approval or compute the expected hash from received bytes.
Use a direct file outside managed assets. Verify offline with
`prajna-data version --workspace <outer> --version <version_id>`. Report
scope, data kind, source, license, interval, counts and the declaration-only
assurance level. Pass that same ID to `diagnose --version` (a field PASS does
not certify the source or grant eligibility) or report the rejection
reason and ID. Retry the same request after interruption. Never substitute
another version or expose raw data to Discovery. Publication is not coverage,
Validation or provider certification. See the [contract and synthetic
example](../../../docs/contracts/daily-import.md).

For the **historical main-board directory** use a licensed historical
interval package, never today's roster. Run `prajna-data directory
--workspace <outer> --version <id> --date <day> --as-of <same-day-ISO-with-offset>`
after settlement as operator. Report effective versus notice-supported
members, retired names, unresolved identities and unknown flags separately.
Keep private audit rows out of Discovery. See the [synthetic walkthrough
and historical checks](../../../docs/contracts/historical-directory.md).

For **historical index members or industry**, pin a licensed whole-snapshot
file with `prajna-data import-membership --workspace <outer> --file <json>
--sha256 <digest>`. Query `prajna-data membership --workspace <outer>
--version <historical-directory-id> --snapshots <snapshot-id> --series
<hs300|sz50|zz500|industry> --date <day> --as-of <same-day-ISO-with-offset>`.
Report source query and update dates, effective date, publication, excluded
or missing counts and any staleness. Use earlier periods only within an
explicit `--max-age-days`. Unknown timing is review-only, never a trading
signal. No weights or strict eligibility. Keep the [operator reports
private](../../../docs/contracts/membership.md).

For **selected Mainboard daily initialization** with no hand-written catalog,
use `prajna-data init-packs --workspace <outer> --source baostock-public-daily
--market cn_main_board --pack daily --start <date> --end <date> --preview`.
Inspect all-security directory and all-A upstream scope, 1–40 calendar days,
serial estimate, license and the exact **range** plan. No implicit access or
retention: only with explicit rights for the entire SDK capture and normalized
archive use the [range execution and recovery contract](../../../docs/contracts/init-packs.md#selected-mainboard-daily-range).
A zero-retention grant does **not** authorize this publication. Report individual
version IDs and gaps; a partial halt set must never imply full bars or PIT.

For **catalog-based Standard, Full or selected initialization** without a strategy, use
`prajna-data init-packs --workspace <outer> --catalog <trusted-plan> --preview`.
Confirm scope, license, independent hashes and estimate before dropping
`--preview`. Standard is the default; choose `--profile full` or repeat
`--pack <type>`. Do not start collectors, enable a port or use paid services
implicitly. Report each actual source, fallback, kind, first/last observation,
gaps and blocked shard. Keep successes; retry after resolving the cause.
Do not equate publication with market coverage, PIT or Validation.
See [snapshot contract and offline exercise](../../../docs/contracts/init-packs.md).

For **catch-up or historical audit** of one licensed shard use
`prajna-data update-packs --workspace <outer> --base <version_id> --pack <name> --catalog <plan> --as-of <ISO-with-offset>`.
Include five prior sessions plus all missed ones; crossing a month or
`--monthly` widens to 20. Use `--recheck START END` instead for history
only. Report settled versus available dates, gaps, changes and event axes.
Keep the data root outside `.prajna`. Restore missing base evidence before
attempting updates. Check corrections against the relevant partition, not
the latest unrelated audit. A late close must not hide unchanged volume.
Never promote an input shard, partial update or stale evidence. Keep the
existing base unless a successful update returns its replacement.
Default on-demand and `--trigger manual` share work. Only schedule with
explicit permission (`--schedule-at <ISO-with-offset>`). Use `--enqueue`
to defer. Keep the subscription ID private. Check `prajna-data update-jobs
list`, then `status`, `cancel` or `resume` with `--subscription <ID>` in
the same workspace. Run `update-jobs wake` for authorized due and interrupted
work after sleep; no OS timer is installed. Queued is not completed.
See [offline audit and range rules](../../../docs/contracts/update-packs.md).

For an **operator-only fixed daily Build**, use `prajna-data build-daily`
with the exact version, symbols, fields, date bounds and availability cutoff.
Use `prajna-data read-build --workspace <outer> --build <build_id>` only
for that list or a narrower selection. Report missing or corrupt evidence;
never select a different version as a fallback. Do not send operator rows,
IDs or paths to Discovery. A read list is not a research authorization or
a quality verdict. For a **cross-shard ETF review**, use the exact
`--etf-handoff-version` instead of `--version`. Recheck current full archive
authority and repeat its scope, kind, reference, `--purpose review`, field
grant and time ceiling on **both** commands. Do not backdate receipts or
start a cycle. See the [offline walkthrough](../../../docs/contracts/daily-build.md).

For **private daily market storage**, start with `prajna-data storage space
--workspace <outer>`. Report protected and reclaimable bytes and affected
references only to the operator. Use `backup` or `migrate` with `--to` a new
private data root. Keep the backup digest separately. Use `restore --from
<backup> --sha256 <snapshot_sha256>` into a fresh data root, then compare
the snapshot and original frozen Build read. Migration never switches a pin
or deletes the original. Only `cleanup` may remove verified duplicate writer
scratch. Stop on missing or changed evidence. This does not move legacy
archives or research ledgers. See the [offline steps](../../../docs/contracts/daily-storage.md).

For a **named fixed daily cycle**, the trusted operator runs
`prajna-data cycle-daily --name <name> --build <build_id>` with the
narrowest required fields, symbols, bounds and warmup. Replay with the
same name; a new name starts a separate cycle. Disclose Validation overlap
privately, never move an existing cut. For native ETF cycles, report the
count only with `validation_overlap_status: "known"` and an integer count.
Treat missing status, `unknown` or `null` as unverified history, never zero.
Even a known zero does not establish sample independence. Use `prajna-data project-daily
--name <name> --cycle <cycle_id>` for Discovery rows only. Never grant
the cache or Build to research code. See the [cycle and isolated
handoff](../../../docs/contracts/daily-cycle.md).

For **historical corrections**, run `prajna-data revision-impact --workspace
<outer> --receipt <completed-update-id>` as operator. Keep the affected
Builds, grants, projection IDs and protected dates private. Only on an
explicit recalculation request run `prajna-data recalculate-daily --workspace
<outer> --receipt <completed-update-id> --name <name> --cycle <cycle_id>`.
Compare the new input result with the original, separating retrospective
changes from time-gated values. Never replace the original, pass revised
rows to a worker, or rerun Validation or Shadow implicitly. See the
[synthetic correction](../../../docs/contracts/daily-revisions.md).

For **Minimal ETF** initialization from an empty workspace, run
`prajna-data minimal-etf --workspace <outer> --symbol 511260 --symbol 513300
--symbol 518880 --start 2024-04-29 --end 2024-04-30 --preview` with the
requested codes and dates. No main-board query or operator-supplied file.
Show plan, scope and estimate. Check access rights, rate limits and
[retry policy](../../../docs/contracts/acquire-daily.md) before replacing
`--preview` with `--execute`. If only one source attempt is permitted,
add `--no-retry` to **both** live preview and execution, verify
`estimate.attempt_limit: 1`, and do not relaunch on failure. Omit the
flag for local reads and fixtures. With no archival grant, report only transient
coverage or blockers; never claim publication. Only with independently
verified private retention rights add `--archive-reference <license-id>
--confirm-private-archive <plan_id>`. Use the same pins and scope with
`--offline` for exact reuse. Do not invent permissions or retry pauses.
Pass a recorded version to `diagnose --version`; keep the report private.

For a [fixed ETF-only handoff](../../../docs/contracts/minimal-etf.md#etf-only-consumer-handoff-355),
use `init-packs --publish-etf <minimal-version> ... --preview` with exact
`--etf-symbols`, `--start`, `--end`, `--expect-data-kind` and a currently
verified `--archive-reference`. Stop on missing rights, conflicts or gaps.
Only after approval replace preview with `--execute --confirm-private-archive <plan_id>`.
With the same current scope and grant reopen `--etf-handoff-version <id> --offline`
instead of publishing. No Mainboard, research grant or data transfer.

Alternatively use `prajna-data minimal-etf --workspace <outer>
--symbol 511260 --file <package.json> --sha256 <digest>`. Repeat
`--symbol` for every requested ETF; the licensed single-source file must
contain exactly that selection. Apply the same real/replay source, license
and kind pins as manual daily import. For offline reuse replace the file, pins and hash
with `--version <version_id>`; subsets are allowed. Report data kind, source,
calendar limits, first/last quotes, settled coverage, missing rows, reported
zero volume and explicit suspensions separately. Never stitch sources or
infer tradeability. See the [three-ETF synthetic walkthrough](../../../docs/contracts/minimal-etf.md).

To [archive one declared action response](../../../docs/contracts/init-packs.md#full-component-one-action-response),
use `init-packs --pack actions --local-actions` with an independently
pinned digest, source, archive grant, kind and daily directory version.
Check the preview before authorizing. Reopen `--action-version` offline
and diagnose it for review. An empty response is not an absence of events;
a declared implementation does not confirm settlement, issuer authenticity
or decision eligibility. Do not feed managed archive paths, including
those in another or migrated data root, to either file input. Review the
stored version instead. Detached copies are tracked by exact digest only
in the selected data root; matching bytes remain review-only once the
action input approval is prepared.

For a **single ex-date audit**, run `prajna-data actions-daily --workspace
<outer> --build <raw-build> --file <terms.json> --sha256 <digest> --basis
total_return --purpose decision` as operator. Verify the notice, license and
time at source. Never use retrospective adjustments in signals, add cash to
adjusted returns, treat plans as implementation or infer no action from an
empty ETF response. Keep evidence private. Report the selected basis, clocks,
reference comparison and gaps, not full-history coverage or an account credit.
See [raw, PIT and review examples](../../../docs/contracts/daily-actions.md).

For **licensed local share input**, select `init-packs --pack universe`
with either `--local-share-events` (versioned original notices/filings) or
`--local-share-report` (reported values only). Pin the external file digest,
source, data kind, license and existing directory version; follow the
[private preview and publication steps](../../../docs/contracts/init-packs.md#local-share-evidence).
No data grant follows from a hash. Keep event version and reported version
distinct. A prepared approval is not a version. Check `storage space` for
`pending_share_plans` after interruption; retry only the same authorized
input, never delete shared evidence. Replace a bound report only by
previewing and authorizing a new complete `--local-share-report` input, not
by `update-packs`. Use `diagnose --event-version <id> --symbols <codes> --fields
total_shares --purpose review` to inspect original presence only. Do not
infer PIT availability, coverage or a usable total market cap from this.

To **inspect a partial Standard inventory**, preview `init-packs --profile
standard --daily-collection <id>` with optional `--share-event-versions`
and `--share-report-versions`. Only approved versions bound to those exact
daily shards qualify. Check current rights for every input and approve the
[entire selection](../../../docs/contracts/init-packs.md#standard-mainboard-reference-inventory)
before publication. Recheck with `--standard-version <id> --offline`.
Exit 3 remains partial, including when all share references are present.
Report missing inputs and cutoffs. Never claim complete Standard coverage,
PIT eligibility, or authorization to collect further data.

To [review multiple approved windows](../../../docs/contracts/init-packs.md#review-approved-standard-windows-offline),
preview `init-packs --standard-windows <ids>`, optionally adding
`--resume-history <history_version>`. Confirm only the exact expanded set.
Recheck with `--history-version <id> --offline`. Distinguish uncovered dates
from verified closures and status-only halts. This is partial, not a fetch,
a Build, a reliable history or a new research grant.

To [review selected Mainboard and ETF versions together](../../../docs/contracts/init-packs.md#review-selected-standard-stock-and-etf-inputs),
use `init-packs --profile standard --stock-reference <id> --etf-symbols <codes>`
and optional `--etf-price-versions <ids>`. Verify each grant independently,
preview and confirm the exact set, then reopen with
`--selected-standard-version <id> --offline`. Use only approved Minimal ETF
source versions within the stock span. Preserve stock and ETF gaps and
clock/rights distinctions. This is a partial reference set, not automatic
Standard collection, a Build, a proof of historical/PIT coverage or a
research grant.

To [prepare a no-catalog Standard source plan](../../../docs/contracts/init-packs.md#prepare-a-governed-standard-source-plan),
preview `init-packs --standard-source baostock-public-daily --start ...
--end ... --etf-symbols ...`. Separate verified stock and ETF grants change
the confirmation. A separately authorized real run needs a new preview with
`--standard-transport isolated-baostock`, and the same transport and exact
plan ID at execution. Do not run on unknown rights or zero-retention authority.
Reopen only the exact original collection/version with `--offline`, not a
newer version; no worker starts during preview or offline replay. Report the
execution mode, observed requests versus reserved query allowance, and the
stop/block reason. An unknown count is not zero. This planner never
substitutes missing share evidence or publishes a Standard handoff.

To [publish a verified Standard input handoff](../../../docs/contracts/init-packs.md#publish-verified-standard-input-references),
preview `init-packs --publish-standard <selected_standard_version>
--expect-data-kind <real|synthetic>`. Confirm only a qualifying exact plan.
A partial result has no handoff ID: explain the missing evidence, do not
substitute or acquire new data by default. Recheck the version with
`--standard-handoff-version <id> --expect-data-kind <kind> --offline`.
This preserves exact licensed versions for downstream use; it is not
Build/Discovery/Validation authorization, PIT coverage or real-data proof
when executed on a fixture.

For [whole index and industry inventories](../../../docs/contracts/init-packs.md#full-components-whole-index-and-industry-snapshots),
verify current rights for the full source. Use `init-packs --pack index`
or `--pack industry` with `--membership-snapshot`, source, license and kind.
Preview and confirm each pack independently. Read its `--membership-version`
offline and diagnose the corresponding field for **review only**. Distinguish
query, reported update, economic effect and public disclosure. Do not infer
full historical membership or a decision cutoff from the number of names.

For [original ordinary filings](../../../docs/contracts/init-packs.md#full-component-original-ordinary-filings),
preview `init-packs --pack financial --local-filings` with separately verified
hash, source, kind and archive grant. Confirm the exact plan; read
`--filing-version` offline or diagnose it with `--purpose review`. Distinguish
originals from revisions, unknown receipts and missing audits. A prepared
plan, unversioned current snapshot or reported cumulative value cannot
substitute for the original. Never infer PIT or complete coverage. Never
pass a managed original or copy to `financials` or `indicators`. Use
independently authorized external inputs. The standalone sample command
cannot trace detached copies; indicators checks exact bytes in this data root.

For [reported unit ETF NAV](../../../docs/contracts/init-packs.md#full-component-bound-reported-etf-unit-nav),
use the dedicated `--pack nav --local-etf-nav` reference with an exact
archived Minimal ETF price version and independent input rights. Review
`--nav-version` only; keep unit NAV, missing price bars, declared
availability and unsupported ETF histories distinct. No substitution
for prices or authority to obtain or retain more data.

For **historical total market cap**, use `prajna-data capital --workspace
<outer> --version <directory-version> --file <events.json> --sha256
<digest> --date <session> --as-of <same-session-offset-timestamp>`.
Use only licensed evidence. Report unadjusted A-share close, effective
and published total shares, units and gaps. Never use circulating A shares,
free float, retrospective reports or unpublished year-end counts as substitutes.
Keep optional `--reported-version` comparison separate and private.
See [event contract and offline example](../../../docs/contracts/capital.md).

For **public valuation formulas** run `prajna-data indicators` with the
same capital options. Add `--filings <json> --filings-sha256 <digest>
--period <YYYY-MM-DD>` for consolidated filings. Trace unit, denominator,
visible revision and flags. Never substitute free float, quarter earnings
or vendor ratios. READY means calculable, not verified history. Keep this
operator result private. See [examples and limits](../../../docs/contracts/indicators.md).

For **offline field diagnostics**, use `prajna-data diagnose` to list the four
packages and reservation reasons. From the platform checkout, try
`prajna-data diagnose --sample examples/field-diagnostics-synthetic.json --symbols 600083 --fields close volume total_shares net_profit free_float_shares --purpose decision`.
For a **published** operator version, use
`prajna-data diagnose --workspace <outer> --version <version_id> --symbols <codes> --fields <names> --purpose decision`
with the exact import or pack receipt. Never convert a real archive into a
sample. Inspect `publication`, `data_kind` and the per-field `by_date` checks.
Keep results private. A reported snapshot is not a reconstructed decision
input. A null comparison does not mean agreement.
Report availability separately from quality, missing dates, usable cutoff,
impact and recovery per field. A reservation never triggers a source request;
a financial timeout does not invalidate a stock close. Diagnostics cannot
certify actual coverage, authorize Validation or publish data.
See the [field contract](../../../docs/contracts/field-diagnostics.md).

For **ordinary-company statements** use the private operator command
`prajna-data financials --sample examples/financials-synthetic.json --period 2023-12-31 --as-of 2024-04-29T15:31:00+08:00`.
Confirm license and independent digest for real inputs. Report company
scope, cumulative or quarterly basis, original notice, visible corrections,
receipt, missing fields and evidence tier. Never backdate a vendor update,
expose an operator report to Discovery or infer F9 or Validation permission.
See [filing contract and C checks](../../../docs/contracts/financials.md).

For an **offline synthetic calendar preview** only, run
`prajna-data calendar --sample examples/calendar-synthetic.json --as-of 2026-11-29T18:00:00+08:00`
from the platform checkout (or supply the sample's absolute path).
No strategy, setup, sync or network is needed. Report the Nov 27 settled
session even though both symbols lack reports. Distinguish closures, pending
settlement, listing, suspension and zero volume. Never treat this example as
real coverage or a Build. See [ADR 0006](../../../docs/adr/0006-v2-calendar-migration.md).
Existing history callers below retain their own policies during migration.

展示 Discovery 数据的可用范围，向操作者单列受保护的 Validation 数据区间。
不要把完整 Build 或验证明细交给策略代码。`dev_snapshot_id` 仍标识研究投影，
不代表完成回测。见 [ADR 0005](../../../docs/adr/0005-v2-observed-daily.md)。

For a private-storage error (for example an existing 0755 `market_data`), use
`prajna-setup verify` from the initialized outer workspace. With authorization
to repair, run `prajna-setup repair`, check the receipt, then retry the same
authorized sync. Stop on ownership, link, or user-file conflicts and report
the path. Never use recursive chmod or replace a user link.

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
2. **Update (operator).** For an everyday request like “帮我更新一下数据”,
   resolve the active Strategy Package and run `sync` directly; it plans local
   coverage internally. Use the Strategy Package the user named or the
   current package when unambiguous. If several are plausible and none is
   active, ask which one. Do not require a separate `plan` run:

   ```bash
   python -m prajna_core.data sync --strategy etf_daily
   ```

   Honor a user-specified ticker list (`--symbols 511260 518880 159612`) or
   inclusive interval (`--start 2022-05-20 --end 2025-01-07`). Neither changes
   the manifest. A different symbol set, a changed interval on `authority`,
   or an observed `--refresh` with explicit dates updates shared storage
   only (`request_scope: shared_data_only`). In contrast, a full-pool
   `observed_union` sync **even with explicit dates** can freeze the first
   usable cycle. Confirm those bounds before starting it. Later syncs
   preserve that cut unless a new cycle is explicitly requested. The installed `prajna-data` command exposes
   the same interface. Roots resolve like Setup (`--workspace` or explicit
   root overrides). Keep acquisition on the trusted operator side.

   When the user asks only for a preview or expressly says not to download,
   run `plan` instead. It makes no provider calls and writes no files, even
   with `--supporting-archive`. It reports verified local coverage, remaining
   gaps, and the last acquisition attempt without reducing the requested scope.
   The latest attempt's evidence and snapshot identity stay together. If a
   refresh was blocked, separately labelled `previous_coverage` and
   `previous_ready` describe historical coverage and the last usable Build;
   they do not qualify the current attempt.
   Repeat the same symbols, dates and date axis for the preview. A shared-only
   update does not establish full Strategy Package readiness.

   **Date axis.** New daily definitions and new requests without a selection
   default to `observed_union`: collect quotes and factors without querying
   exchange disclosures. Check `effective_config` and `config_sources`.
   `--date-axis authority` or `--date-axis observed_union` overrides the
   manifest for this request only, then the workspace and platform defaults
   apply if unset. Do not switch axes as error recovery, or rewrite existing
   packages. A missing selector on an archived requirement still means
   authority; use `receipt` or `rebuild` to read that original evidence.
   Observed requests accept supported Shanghai/Shenzhen ETFs and main-board
   stocks in one daily basket.

   ```bash
   python -m prajna_core.data sync --strategy mixed_daily --date-axis observed_union \
     --start 2020-01-01 --end 2025-01-07
   ```

   With an explicit interval query those bounds; with `auto`, disclose the
   bounded provider search separately from the evidence. `observed_ready`
   identifies an exploratory Build; it is not verified exchange history or
   eligible for the authority Validation pipeline. The separate
   [observed Validation workflow](../prajna-validation/SKILL.md) requires a
   selected Discovery candidate. Report the query, each symbol's observed
   first/last day, the common interval, and the first date with a valid adjusted
   close for all symbols as separate values. A day missed by every symbol
   cannot be detected from the union. Missing prices and adjustment evidence
   are never filled with invented quotes. Retrospective adjusted closes are
   separate from raw prices; do not treat them as inputs known at the time.
   An interrupted window is listed as failed or suspected truncated; completed
   windows, including valid empty vendor responses, are reused without implying
   exchange coverage. Recovered quotes retain their later capture time.
   **Fixed research cycle.** Keep the `cycle_id` from the first usable
   full-pool observed sync. Ordinary sync can extend shared coverage without
   moving the pinned Build, research interval or 70/30 split. Report coverage
   separately from the frozen interval. Inspect `prajna-data cycles --strategy
   etf_daily` on the trusted side. Only with the user's explicit request for
   another research cycle use `prajna-data sync --strategy etf_daily --new-cycle`.
   Report previous Validation dates shared with the new Validation or now
   in Discovery. Do not infer a completed Validation from calendar overlap.

   Reproduce a historical observed Build offline with the same
   `rebuild --build <id> --replay-data-root <separate-private-root>` entry;
   a replay is not authority evidence.

   **Authority route only.** `sync` preserves independently fetched Tencent
   prices, Sina factors and
   exchange evidence. A provider problem does not erase successful work.
   With an explicit or evidenced query interval, it can retain prices even
   when some official evidence is missing. Without a credible interval, leave
   that symbol unresolved. Report saved coverage and retry causes separately
   from research readiness. `coverage_updated` means shared coverage only,
   not strategy readiness. Exit 3 means retryable acquisition or pending
   publication; exit 2 identifies blockers. A failed refresh does not
   replace the last ready Build or Discovery 数据 projection.

   Distinguish exchange-calendar coverage, independently observed closes,
   provisional valuation, trade eligibility, and action/cash evidence. A quote
   gap is not a suspension. An observed close with unknown trading status
   can value a holding, but cannot support any fill. A validated provisional
   mark is disclosed, not a fabricated session observation. If required
   valuation is missing, do not report full-period results or rank the run.
   Do not relax price bands, backdate recovered evidence or infer a cash
   event from factors or an empty provider response.

   Use a `ready` result for ordinary isolated Discovery. For an explicitly
   scoring-only request, `scoring_only` can supply reliable valuation but
   cannot authorize fills without verified trading status. Never describe
   `valuation_incomplete` as complete scoring. Use a new run name.
   The operator checks the projection identity before
   launch; the script sees only `DEV_SNAPSHOT`, never Validation 数据. A new authorized
   calendar is split once, while the prior Build and split remain unchanged.

   Reopen an earlier operator snapshot receipt without fetching or writing:
   `python -m prajna_core.data receipt --receipt <snapshot_receipt_id>`.
   It pins the authorized interval, Discovery 数据 cut, qualification and identities;
   it is not Discovery input. For an exploratory result the receipt ID remains
   under `exploratory`, not a ready result.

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
   runs these calls or accesses the underlying Build. Hand off the selected
   projection to [prajna-discovery](../prajna-discovery/SKILL.md); use
   `prajna-discovery runs --strategy etf_daily` with the actual strategy ID
   to resume existing work without starting a new cycle.

## Capability gaps

On unsupported requirements or incomplete coverage, emit a structured JSON
report with `stage` (`sync`, `slice`, or `discovery`), a `code` identifying the
gap, the unmet `data_requirement`, `scope`, `data_kind`, and a `next_action`
for the operator. Describe only caller-visible details; omit trusted paths,
credentials, full Build IDs, and Validation 数据 details from Discovery reports.
Treat a blocked requirement as blocked: do not shorten its interval, silently
change vendors or price basis, fill missing observations, or add ad-hoc scraping
or provider fallbacks to research scripts.

## Observed acquisition tasks (trusted operator)

- In the same external workspace, run `prajna-data progress` to find the
  strategy, task ID, query interval and state. Inspect
  `prajna-data progress --task ID` for the current symbol, Tencent/Sina
  source, window, retry count, saved coverage, failed attempts and revisions.
  Saved windows are query receipts, **not** proof that every date traded.
- `prajna-data cancel --task ID` requests a stop at the next window boundary.
  Check the state again: a request is not a completed cancellation. Resume
  with `prajna-data sync --strategy etf_daily --resume ID` (use the original
  strategy and source). Report the new task ID and the prior one. Do not
  treat cancelled, interrupted or failed tasks as strategy-ready.
- Ordinary observed sync reuses compatible saved windows. Only to explicitly
  check a correction, use e.g. `prajna-data sync --strategy etf_daily --date-axis observed_union --symbols 513300 --start 2026-10-12 --end 2026-10-20 --refresh`.
  This updates the shared archive only. Report revision dates and acquisition
  timestamps to the operator; compare versions by separate replay, never
  change an existing account or research result. Do not give the task journal
  or trusted archive to Discovery.


### 仅旧 Grant 研究续接（#438）

新个人命名数据集沿用文首流程。已有冻结直接复用，不签发以下授权。

仅在用户已经明确同一来源、同一本机所有者和长期个人 Discovery 目的时，首次用
`authorize-etf-research --remember-etf-discovery-preference` 连同明确的有效期，
或已确认场景的 `--confirm-source-until-revoked` 记录偏好。已记录偏好后，
`etf-history --execute --personal-research` 对符合范围的已验证本机 handoff 自动登记，
查看 `discovery_registration`。单独登记可用 `--reuse-etf-discovery-preference`。
不得把下载同意当作研究许可；差异、过期或撤销应说明，不自动扩大范围。
原分片完整保留，可选择其已许可日期逻辑范围。先预览或离线检查；由用户许可的同步
才可补未覆盖日期，已覆盖不重复传输。Discovery 不接收越界行。
