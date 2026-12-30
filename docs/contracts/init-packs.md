# Initialize licensed snapshots independently (#228)

> [Current source policy](../architecture/v2-overview.md#scope-and-transition)
> limits BaoStock to authorized offline archives. Any live BaoStock examples
> below describe legacy syntax only. Do not request data, calendars, retries
> or fallback from that source.

## Selected Mainboard daily range

Use the installed operator outside Discovery, with a private workspace.
Preview is read-only, does not contact a provider and needs no catalog:

```bash
board() {
  prajna-data init-packs --workspace "$ws" --market cn_main_board \
    --source baostock-public-daily --pack daily \
    --start 2024-04-29 --end 2024-05-08 "$@"
}
board --preview
```

The range pins two [acquire-daily](acquire-daily.md) plans: April 29–May 3,
May 4–8 inclusive. See the source scope **before** granting permissions:
the upstream receives calendar, all-security directory (including excluded
securities) and all-A queries, not just the main board. The source calendar
alone defines open dates. Each worker receives at most five natural dates;
one invocation accepts at most eight serial shards, including a shorter final
shard. Review the displayed order, field list, units and aggregate ceilings:
here at most 88 query pages including retry budgets, 360 source seconds and
64 MiB captured across two successful shards. These are not observed calls,
memory/disk requirements or an end-to-end deadline. Worker isolation,
page validation, spacing, bounded recovery and source policy stops are
unchanged. No outer retries, substitute provider or parallel requests.

**Stop at preview unless separately permitted.** Only a verified, current,
private archival grant covering all upstream results, normalized versions
and evidence allows `board --execute --archive-reference "$grant"
--confirm-private-archive "$range_plan_id"`. Use the preview's **outer** plan
ID, not an individual shard ID or a collection ID. The operator attests the
grant; the tool cannot establish legal rights. No such grant is supplied.
For a zero-retention check use **acquire-daily**, not this publishing path.

* Execution emits the estimate, then per-shard progress to stderr. Inspect
  JSON `packs.daily` for source, coverage, gap counts, request/plan IDs and
  each immutable `version_id`. Check `version --version <id>` and
  `diagnose --version <id> --symbols <code> --fields close` in that workspace.
  A pause or failed transfer stops the sequence. A rejected input or archive
  exits 2; fix the cause, never replace evidence. With the same current grant,
  `--offline` instead of `--execute` rechecks exact cached versions without
  contacting a source; a missing shard exits 3. An authorized rerun reuses
  verified successes and can acquire missing shards. Reuse is not a refresh.
* `collection_id` names a content-addressed pack receipt binding ordered
  licensed versions, not a Build. First/last observations are report dates,
  not a reliable PIT interval. Exit 0 on publication covers only the reported
  directory. No historical membership certification or decision readiness.
  Closed dates in a shard keep calendar evidence without bars. A shard
  entirely without publishable bars, a directory conflict, or unaccounted
  missing observations blocks the range (exit 3, no set). A verified
  status-only suspension (unknown or zero volume) remains **partial** (exit 3):
  its version set is for explicit inspection only, not complete bars.
  Compare each original all-security capture over the **entire requested
  interval**. The common Mainboard identity digest is
  `range_directory_sha256`; inconsistent lifecycle facts block the set even
  when a record was filtered out of an individual shard. Check suspension
  placeholders against actual trades across consecutive open sessions. Closed
  dates do not break continuity, an open session with missing evidence does,
  and a reported zero-volume session cannot establish a new trade price.
  `range_unverified_halt_reference_rows` counts unresolved references across
  the range without changing per-shard results.
* Trusted consumers call `prajna_core.data.sourced_packs.read_daily_range(roots,
  collection_id)` with authorized workspace roots and the pinned ID. It
  replays all bindings, bytes, clocks, coverage and directory checks read-only;
  partial sets are rejected unless explicitly requested with
  `allow_partial=True`. Never treat the result as PIT, Build or Validation
  approval. No strategy or Discovery access. This slice adds no Standard
  or Full field coverage.
* Offline exercise: `scripts/test.sh tests/test_v2_sourced_packs.py
  tests/test_v2_init_packs.py -q`. The invented May example selects
  `--source synthetic-baostock-sdk` with `--synthetic-sha256 <sha1> <sha2>`
  in date order (both SHA-256), then adds `--synthetic-sdk <file1> <file2>`
  on execution and confirms with `fixture-v1`. A changed order is a new
  plan. Neither the synthetic path nor a real-source preview is live evidence.

## Local share evidence

Two independent, operator-only **local** inputs. Neither needs a handwritten
catalog, a provider connection, a Build or a strategy. Use independently
pinned, owner-approved source bytes, **not** an arbitrary file blessed by
hashing it. Confirm license scope outside the tool for original and normalized
evidence, source, dates, rights period and immutable private storage. Preview
validates an existing local file without publishing; do not execute if the
rights are absent or uncertain. No provider or issuer is authenticated.
The following exercise uses invented evidence only:

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
prajna-data import-daily --workspace "$ws" --file examples/directory-synthetic.json \
  --sha256 90a6592c22f805be9bced93868e95403dbe7820b28fb5365e9a1f06c9ac9e1fe
# Set v to the resulting version_id.
events() {
  prajna-data init-packs --workspace "$ws" --pack universe \
    --local-share-events examples/capital-synthetic.json --directory-version "$v" \
    --sha256 b1acc959afabcd0375c2cdeaaf0d95dea3857750988ae869d4fd50785069f633 \
    --expect-data-kind synthetic --input-source prajna-invented-events \
    --archive-reference fixture-v1 "$@"
}
events --preview
# Set p to the checked plan_id.
events --execute --confirm-private-archive "$p"
# Set e to event_version.
prajna-data init-packs --workspace "$ws" --pack universe --event-version "$e" --offline
prajna-data diagnose --workspace "$ws" --event-version "$e" \
  --symbols 600083 --fields total_shares --purpose review
```

* `cn-share-events-v1` keeps exact [local packet bytes](capital.md#input-and-clocks),
  distinct document references, listing identity, units, absolute counts,
  publication, economic effect, receipt and ordered corrections. A packet
  reference is not proof of an original issuer document. Retrospective-only
  data cannot mint an event version. First and last **effective** dates and
  identities without a versioned total-share record are inventory, not a
  reliable daily start or complete coverage. No PIT or forward claim.
* For the alternative, substitute `--local-share-report <file>` with its
  own SHA-256, license, source, kind and confirmation for the same directory.
  Use [cn-fields-v1](#reported-field-wire-format), universe /
  reported-total-v1. The producer checks identities and calendar against
  the pinned version, then publishes via the existing field importer.
  Use `version --version <version_id>`
  and `diagnose --version <version_id>` on the **reported** version. This
  is not a chain of announcements. Do not relabel the example's unrelated
  dates or identities to fit another directory.
* An approved execution writes its `approval_id` (also `receipt_id` for
  reports) **before** the payload under the market writer lock. This receipt
  is only a prepared input plan, **not** proof of publication. The event
  receipt (`event_version`) or field manifest (`version_id`) binds the
  approval and is the single final atomic commit. Reopening verifies the
  approval too. A failure before approval leaves no new payload. After an
  interruption check `storage space` for `pending_share_plans`: repair the
  storage issue and retry the identical approved plan while still licensed.
  Do not delete shared objects or use prepared plans as accepted versions.
  Restore missing or damaged committed dependencies from the exact backup.
* At publication and replay, directory and optional report versions must
  independently meet the same source, private archive, clock and kind
  checks as direct files. For example, relabeling a reserved fixture or
  fixture grant as replay does not qualify it. Old versions remain
  individually readable; readability does not qualify a new binding.
  Reading, diagnosing or pairing a locally published report rechecks its
  own approved directory manifest, sources, partitions and clocks. A
  matching calendar and identities on another version cannot replace it.
  Never patch this binding with [generic range updates](update-packs.md).
  A revision needs a complete new `--local-share-report` preview and approval;
  the previous version is not rewritten.
* To pair a verified, compatible reference on read, add
  `--reported-version <version_id>` to the event `--offline` command.
  Pairing neither authenticates independent provenance nor fills missing
  event values. A damaged or unrelated reference fails; omit it to inspect
  the original alone. `share_publication.read_share_publication` rechecks
  original bytes, permissions metadata, directory and revision structure
  before returning private evidence to an authorized operator. Reconfirm
  current rights before reuse. Never expose originals to Discovery.
* Both local inputs are regular, unlinked files outside managed roots,
  at most 32 MiB. Wrong scope, digest, units, type, license or confirmation
  stops publication. Correct the input, preview again and retain previous
  version IDs. No new dependencies: reuse local packet guards, checked
  identity and version readers, original-event validation, immutable
  universe archives and reported-field storage. `scripts/test.sh
  tests/test_v2_capital.py -q` includes both standalone inputs, diagnostic
  restrictions, corruption and migration. No real local or network claim.

## Standard Mainboard reference inventory

Reuse a privately licensed daily `collection_id` and **independently approved**
local share publications. No new source, data copy, catalog or automatic
selection of the latest version. First verify current rights for **every**
input. This operation makes no provider requests. Run as an operator:

```bash
inventory() {
  prajna-data init-packs --workspace "$ws" --profile standard \
    --daily-collection "$collection_id" \
    --share-event-versions "$event_a" "$event_b" \
    --share-report-versions "$report_b" "$@"
}
inventory --preview
# Inspect both ordered shards, data kind, sources, grants, gaps and plan_id.
inventory --execute --confirm-private-archive "$inventory_plan_id"
# Publication is partial (exit 3). Retain standard_version for review.
prajna-data init-packs --workspace "$ws" --standard-version "$standard_version" --offline
```

* The example has events for both shards and a reference report only for
  the second. Omit either list if absent. Each ID must pin the exact daily
  directory version of its shard, not a similar directory or an unbound
  catalog report. One version per type per shard, reordered into daily order.
  Duplicate, incompatible or damaged references fail (exit 2). The **outer**
  approval applies to that full set only and confers no new data rights.
* Only a content-addressed reference receipt is published. Check the
  estimate and result on stderr, and JSON `plan.shards` for individual
  gaps, declared licenses, event dates and reported field cutoffs. Counts
  describe inventory, not effective, published or available shares at a
  decision time. Daily first/last observations and status-only halts do not
  establish historical coverage. Reported totals do not fill missing events.
* Both publication and offline replay return **partial** (exit 3) even
  with every share input present. No ETF component, automatic long-history
  acquisition, reliable start, issuer verification, PIT, Build, Discovery or
  Formal authority. This inventory is not the complete Standard profile.
  Recheck all underlying versions and approvals with `--offline` or the
  trusted `standard_references.read_standard_references(roots, standard_version,
  allow_partial=True)` reader. It rejects implicit use, never repairs files
  and never selects a new version. Restore exact missing evidence from backup.
  For a new input, publish that input independently and approve a new set.
* Reuses the daily range reader, share publication checks and immutable
  pack receipt store; no new dependencies. Offline synthetic positive and
  negative checks: `scripts/test.sh tests/test_v2_sourced_packs.py -q`. No
  claim of live acquisition, licensed real local coverage or human acceptance.

## Review approved Standard windows offline

This operator-only inventory joins **existing** Mainboard Standard references.
It cannot acquire a missing window, expand a grant, or select a newer version.
Check current rights to each input. Use the exact approved `standard_version`
IDs, **not** daily collections, files, dates or hand-written catalogs.

```bash
history_set() { prajna-data init-packs --workspace "$ws" --profile standard "$@"; }
history_set --standard-windows "$a" "$c" --preview
# Check the ordered windows, gaps, license and displayed plan_id ($p).
history_set --standard-windows "$a" "$c" --execute --confirm-private-archive "$p"
# Capture history_version as $h. Exit 3 is an incomplete inventory, not a completed history.
history_set --history-version "$h" --offline
# Only after independently publishing $b: preview the expanded set, then
# repeat with --execute --confirm-private-archive and its new plan_id.
history_set --resume-history "$h" --standard-windows "$b" --preview
```

* The final selection must contain 2–32 distinct, non-overlapping windows
  with the same daily source, data kind and declared archive grant. Each
  retains the original cap of eight five-calendar-day shards per request.
  This is a bounded local review, not default 2010 history or a larger
  collection request. There are no provider calls. Only a reference
  receipt is written after exact confirmation. Resume rechecks the old
  inventory first and verifies the combined set again. Input order does
  not matter; resuming A+C with B and selecting A+B+C give the same
  flattened identity. Old receipts do not change. No recursive chains.
* Read `plan.first_observation` and `available_through` as the first and
  last reported bar dates, **not** tradeability, reliable start or latest
  complete date. `open_sessions` and `closed_dates` cover only verified
  windows. `uncovered_intervals` are intervening natural dates with no
  selected window, not assumed closures. `missing_sessions` counts absent
  security/session bars within the selected windows (verified status-only
  halts, counted in `status_only_by_date`), not the unknown intervals.
  Zero-volume bars are not missing. Inspect each window’s gaps and its
  original `--standard-version` for share inputs, source and grant details.
* The reader replays the original directories over the combined span
  and checks halt reference prices across adjacent windows. Known
  closures preserve continuity. An unknown interval breaks that chain;
  unresolved references remain counted. Conflicting lifetimes or prices,
  missing dependencies, wrong pins or overlapping windows exit 2.
  Restore exact evidence rather than replacing a previous version.
* Publication and reopen always return **partial** (exit 3). The trusted
  `standard_history.read_standard_history(roots, history_version,
  allow_partial=True)` reader requires explicit opt-in. No Build, research
  grant, warmup, Development split, PIT, decision or Validation eligibility.
  Uses the same range verifier, serial calendar/status projection and
  receipt store. No new dependencies. Offline fixtures:
  `scripts/test.sh tests/test_v2_sourced_packs.py -q`. No real local
  archive, live source or manual acceptance claim.

## Review selected Standard stock and ETF inputs

Use approved versions in one private data root, without a strategy or input
catalog. The Mainboard input is the exact `standard_version` above or
`history_version` from the approved windows. ETF prices must be the exact
published versions of
[Minimal ETF acquisition](minimal-etf.md), not a local file import, NAV,
zero-retention report or lookalike version. First verify current rights to
keep and use **each** input. This command cannot authenticate or extend
them, choose new sources, or acquire missing data.

```bash
selection() {
  prajna-data init-packs --workspace "$ws" --profile standard \
    --stock-reference "$stock_reference" --etf-symbols 511260 513300 518880 \
    --etf-price-versions "$licensed_price" "$@"
}
selection --preview
# Inspect exact references, source, rights, dates and gaps; p = plan_id.
selection --execute --confirm-private-archive "$p"
# s = selected_standard_version; this is a partial inventory (exit 3).
prajna-data init-packs --workspace "$ws" --selected-standard-version "$s" --offline
```

* Select 1–16 distinct ETF codes. Supply 0–8 approved price versions; one
  version can cover several selected codes, but any extra code or second
  version for the same code is rejected. All inputs must have the same
  data kind. Each price interval must lie within the Mainboard inventory
  span; the price scope never expands or fills that inventory. Verify
  longer histories separately. The outer approval only pins references.
* The report keeps Mainboard unknown windows, absent sessions and share
  gaps distinct from selected ETFs without a version and uncovered ETF
  natural dates. Within a price version the existing per-fund report
  distinguishes actual settled quotes, missing sessions, suspension and
  zero volume. Outside that price interval no no-trade or holiday claim
  is made. Component clocks, grant and observed cutoffs remain separate.
  There is no verification of a common cross-asset calendar, historical
  coverage, reliable start or first availability at a decision clock.
* Preview makes no provider request or write. Execution checks the same
  exact plan and writes one immutable reference receipt, no duplicate
  histories. Offline review checks every original and authorization
  dependency, then recomputes the expected version; there is no fallback
  to a newer or similar version. Restore exact missing evidence from backup.
  Use `version --version` and `diagnose --version` for individual market
  inputs; use the matching typed diagnostics for the share publications.
* Publication and offline replay always report `partial` (exit 3); there
  is no Build, research grant, Discovery, decisions or Validation authority.
  The trusted internal reader requires explicit partial opt-in. This is
  a selected reference set, **not** automatic source or Full initialization.
  Offline fixture coverage:
  `scripts/test.sh tests/test_v2_standard_selection.py -q`.

## Prepare a governed Standard source plan

Use a market span and ETF codes, not an internal input catalog. This plans
the exact existing Mainboard daily slices and Minimal ETF request. It
does not give market access or discover a replacement provider. By default
a real plan is preview or exact offline verification only. Real execution
without an explicit transport selection remains disabled and makes no
provider requests. Standalone acquisition commands are unchanged.

```bash
prepare() {
  prajna-data init-packs --workspace "$ws" --standard-source baostock-public-daily \
    --start 2024-04-29 --end 2024-05-08 --etf-symbols 511260 513300 518880 "$@"
}
prepare --preview
# Adding either grant changes the plan. First check that each grant really
# covers that source's original and normalized data and the dates/products.
prepare --stock-archive-reference "$sg" --etf-archive-reference "$eg" --preview
# If there are already exact approved standalone publications, replay either
# or both, pinning the second preview's plan ID (p), collection and/or ETF version.
prepare --stock-archive-reference "$sg" --etf-archive-reference "$eg" \
  --confirm-private-archive "$p" --stock-collection "$c" --etf-price-version "$e" --offline
```

For a separately authorized live run, use
`--standard-transport isolated-baostock` on both preview and execute,
with `--execute --confirm-private-archive <new-plan-id>` only after checking
each selected grant and the actual acquisition limits. The transport is
part of the plan identity; an older preview does not authorize this mode.
Omit an unlicensed package's grant to leave it blocked. To verify outputs
offline, use the same plan and transport selector with `--offline` and
the exact collection and/or ETF version IDs; the selector does not enable
network access in offline mode. Unknown archive rights or a zero-retention
agreement prohibit this publication path.

* The real preview shows bounded common date span (up to eight five-day
  Mainboard shards), prices and units, actual source scope (the full source
  directory and all-A responses on the stock side versus exact ETF codes),
  in-scope ETF selection, each independent grant, and native worst-case
  estimates. These estimates are **not** observed requests.
  `--query-budget` (1–256, default 64 SDK data queries) and
  `--source-time-budget` (1–180, default 180 seconds) bind the exact plan.
  Synthetic execution and explicit governed real execution each create one
  serial budget for the existing isolated producers. The transport uses the
  native source policy: rate limits and terminal stops prevent further
  requests to that source, while a package that exceeds the remaining
  allowance does not run. A sibling can still reuse verified evidence or
  run within its own grant and the remaining budget. No implicit broad
  collection from the 2010 or listing-date historical goals or fallback
  to an unverified alternative.
* A grant from one package cannot authorize the other, and a report cannot
  verify legal rights or expiry. Only use an independently verified,
  current permission for every published input. Offline verification
  reopens the exact stock collection/ETF acquisition with the original
  scope, source clock, package grant and bytes. Check typed metadata
  and the requested grant and scope before reading any market payload
  for that package. Missing, damaged,
  lookalike or differently authorized references stay partial. Nothing
  contacts a provider, changes historical objects, looks up a newer
  version, or attributes a healthy sibling's evidence to an invalid input.
* For offline engineering, use `--standard-source synthetic-baostock-sdk`,
  passthrough `--synthetic-sha256 <ordered stock digests> <ETF digest>`, and
  separately select `fixture-v1` for each permitted package. Synthetic
  execution requires `--synthetic-sdk <ordered stock files> <ETF file>`
  and exact confirmation. Missing grant does not even read that package's
  original. Fix malformed input and retry the same authorized plan; the
  native exact cache preserves a verified sibling. A package-specific
  object-store path or I/O refusal reports `package_archive_unavailable`;
  confirmed immutable byte disagreement reports
  `package_archive_integrity_conflict`. Neither reveals local paths or
  fabricates a version. Inspect the object boundary and restore exact
  evidence if needed. The tool never rewrites corrupt originals, and
  an uncompleted durable witness stays pending. If another writer has
  committed the same acquisition, `package_acquisition_conflict` affects
  only that package. Verify the committed version explicitly with the
  original exact inputs; the tool does not adopt or retry it. These are invented
  data only; no live execution, evidence upgrade, network retry or
  fallback. File normalization and exact cache reuse do not incur source
  queries or reservations, even if the native estimate is larger than
  the selected source budget. A source timeout or stop observed in
  the bounded transport cannot grant another query; the offline test
  driver verifies this over local inherited streams, not a real source.
* `execution.mode` is `preview`, `fixture_only`, `offline_exact`,
  `external_disabled` or `governed_transport`. `execution.data_queries_reserved` is a
  worst-case reserved allowance, not actual queries. The package and
  aggregate `requests` report observed SDK data-query starts; an unknown
  count stays null, not zero, and session login/logout are excluded. The
  operation and its transient accounting do not change the confirmed
  plan ID; selecting a transport or changing a scope, grant or limit does.
* Inspect each package's observed first and last dates, progress emitted
  on stderr, exact output versions and explicit reasons. If an approved
  package has no evidence, leave it partial. The absence of independent
  capital-event and report inputs has its own blocked reasons. Use the
  [typed share commands](#local-share-evidence) with independently checked
  inputs for each exact stock shard. Compose the stock collection and
  share versions with `--daily-collection`, then use `--stock-reference`
  and the exact ETF price version to build a selected reference. Finish
  at [the Standard handoff publisher](#publish-verified-standard-input-references)
  and verify that exact ID offline. Acquisition alone never signs a
  Standard handoff, grants a Build or decides an as-of cutoff. For
  individual #223 field review use the pinned version.
  Unavailable alternate sources are not used to override any missing right.

## Publish verified Standard input references

A Selected Standard inventory is intentionally partial. Publish a separate
Standard handoff only for the explicitly selected span and ETFs, when the
native version evidence meets the checks below. This is a stable **input
reference** for the Build and incremental consumers, not a Build, a query
grant, Validation eligibility, a source authenticity statement or a decision
time. It copies no market rows. The historical and research guarantees of
each underlying version remain unchanged.

A fresh authorized operator flow uses `init-packs --source
baostock-public-daily --market cn_main_board --pack daily` and `minimal-etf`
to preview real source requests, acquire and privately archive each scope
only after separate permission and exact confirmation. Use the original
`init-packs --local-share-events` and independent `--local-share-report`
ingress for each stock shard (each requires its own source, digest and
grant). Create the stock and Selected Standard references above. These are
product-owned plans and receipts, not a hand-written catalog. If retention
is not allowed, a zero-retention request remains a diagnostic and creates
no usable input version. No real source grant or historical package is
bundled. A source pause or invalid shard is not evidence for that part;
resume only the same authorized scope and reuse verified committed versions.

```bash
handoff() {
  prajna-data init-packs --workspace "$ws" --publish-standard "$s" \
    --expect-data-kind "$expected_kind" "$@"
}
handoff --preview
# Review provenance, required fields and gaps. Only a qualifying plan has plan_id.
handoff --execute --confirm-private-archive "$p"
# h = standard_handoff_version. Explicit kind must match on every read.
prajna-data init-packs --workspace "$ws" --standard-handoff-version "$h" \
  --expect-data-kind "$expected_kind" --offline
```

* Both Mainboard and each price version must account for every date in the
  specified span, and their exchange calendars must agree. Market clock
  evidence is the pinned source receipt, not a manufactured past cutoff.
  Check eligible identities by listing and declared delisting intervals,
  with the verified cross-shard directory fingerprint. This does not
  establish when a delisting announcement was known. An explicit whole-day
  suspension may supply status without an OHLC bar. Unexpected absent
  quotes or flags, or missing observed stock OHLCV, amount, previous close
  or turnover (ETF has no turnover), block. Zero is not missing. There is
  no interpolation, supply switching or silent reuse of a different version.
  Check each ETF separately: no in-scope sessions or no settled observed
  quotes for even one selected ETF blocks publication, even if another
  fund has full observations. Whole-window status-only halt evidence stays
  status-only, never a quote supplied by a peer.
* Per stock shard independently verify original total-share events effective
  no later than each eligible security's first in-scope session, and
  separate reported total-share reference observations for the eligible
  identities in the pinned calendar. A declared unit or later-only event
  is insufficient. Identical declared event and report sources (including
  case variations) block publication. Separate declarations do not prove
  independent providers or entitlement; shared declared grants remain
  disclosed. This checks that the two input types are present and correctly
  bound; it does not construct historical share counts, validate
  actual issuer publication time or warrant revision completeness. The
  reference does not substitute for events or become a market-cap input.
* An incomplete input returns `partial` (exit 3), with reasons and **no**
  approval plan or new handoff receipt. The Selected Standard inventory
  remains usable for review, not authority. Wrong evidence kind, broken
  hashes, invalid inputs and incorrect exact approval exit 2. Restore
  original evidence or obtain independently approved replacements and
  publish a new version. Exit 0 with `recorded` means only this verified
  reference handoff was published. Its first/last structurally verified
  sessions and each version's observed dates and field clocks are distinct
  from a reliable historical/decision start.
* `standard_handoff.read_standard_handoff(roots, id,
  expected_data_kind=...)` re-verifies every dependency without writing
  or requesting data. The `standard_input_handoff_v1` plan fixes exact
  scope, data kind, directory and calendar fingerprints, ordered stock
  collections and shards, original events and separate reported references,
  and exact ETF price versions. #226 must still independently constrain the
  authorized field/symbol/date projection, and #229 must independently
  validate refresh and repair scope; they do not read the approval as a
  research grant. For underlying #223 diagnostics use `diagnose --version`
  for each price or reported field version and `diagnose --event-version
  ... --purpose review` for original events. A synthetic handoff is only
  a fixture rehearsal; expecting real inputs rejects the same version.
  This path has no automatic alternate source; the catalog-mode behavior
  below remains separate and does not certify a lawful equivalent source.

## Full components: whole index and industry snapshots

Publish a selected **reference**, not a new roster, from an existing
[whole-snapshot import](membership.md). Before import or reuse check
current source entitlement for the entire original (including other series
in a mixed file), private research, archival and intended reuse. Stop if
unclear. The digest and recorded license are declarations, not proof.
Example with the [invented input](../../examples/membership-synthetic.json):

```bash
prajna-data import-membership --workspace "$ws" \
  --file examples/membership-synthetic.json \
  --sha256 19ef2077b297bbf003c34ff95fc68f880f5dcc453b42a2277b281397dc469b95
# h = snapshot_id
rosters() {
  prajna-data init-packs --workspace "$ws" --pack index \
    --membership-snapshot "$h" --expect-data-kind synthetic \
    --input-source invented-index-and-industry --archive-reference fixture-v1 "$@"
}
rosters --preview
# Review the selected family, scope and gaps; p = plan_id
rosters --execute --confirm-private-archive "$p"
# m = membership_version
prajna-data init-packs --workspace "$ws" --pack index --membership-version "$m" --offline
prajna-data diagnose --workspace "$ws" --membership-version "$m" \
  --fields index_members --purpose review
```

* Repeat separately with `--pack industry`, a new approval, and `--fields
  industry`. The same bytes can support both; neither version authorizes the
  other. A plan covers only that family, source, kind, license and snapshot.
  Missing family, wrong pins or damaged evidence fail (exit 2). Restore
  exact evidence or import and approve a new snapshot. Existing catalog
  field versions remain distinct and cannot substitute for whole snapshots.
* Publication (exit 0, `recorded`) adds a single immutable receipt; no new
  raw bytes or network requests. Inspect stderr for estimate and result.
  Offline reads revalidate source bytes, declarations and dates. Trusted
  operators use `membership_publication.read_membership_publication(root,
  membership_version, pack="index")` with the **data root**, not a Build.
  Only that pack's rows are returned. Never expose raw snapshots to research.
* Review reports first/last **query** and **reported update** dates separately,
  unknown effective dates, unknown/date-only availability, absent series
  and short rosters or missing taxonomy versions. The example includes an
  SZ50 observation with both clocks unknown. Even 50 names do not prove a
  complete index. No inferred publication time, weights or reliable start.
  This is inventory only: no per-stock diagnosis without verified directory
  and calendar, no as-of selection, decision, complete Full profile or
  Formal authority.
* Reuses the native snapshot validator, content-addressed store and source
  checks. No new dependencies. Offline synthetic tests:
  `scripts/test.sh tests/test_v2_membership_publication.py tests/test_v2_membership.py -q`.
  Real local authorization, live sources and human acceptance remain separate.

## Full component: original ordinary filings

Publish one approved [ordinary-filings-v1 history](financials.md), not a
reported `consolidated-ytd-v1` snapshot. Verify current source permission
for private research, reuse **and storage of the complete original** before
import. Use a separately pinned SHA-256 and a regular, unlinked local file
outside managed assets (≤32 MiB). No provider requests or paid credentials.
The [example](../../examples/financials-synthetic.json) is a controlled
synthetic model. “Original” here means the supplied JSON packet and its
declared version-1 records, not the supplier feed or a verified issuer PDF.
Use only this dedicated digest-bound path, not generic `--catalog`:

```bash
filings() {
  prajna-data init-packs --workspace "$ws" --pack financial \
    --local-filings examples/financials-synthetic.json \
    --sha256 2c554407a5015a34425025ae4e0cb0e92201a9ce39a06d5213c2640ca9dd4544 \
    --input-source synthetic-financial --archive-reference fixture-v1 \
    --expect-data-kind synthetic "$@"
}
filings --preview
# Verify file identity, source, license and kind. p = plan_id
filings --execute --confirm-private-archive "$p"
# f = filing_version (not approval_id or a market version)
prajna-data init-packs --workspace "$ws" --pack financial --filing-version "$f" --offline
prajna-data diagnose --workspace "$ws" --filing-version "$f" --purpose review
```

* Reuse the ordinary-filing validator for company scope, period, statement
  basis, exact amounts, receipts and ordered corrections. Reject the whole
  packet if **any** original is unknown. Current-only values remain separately
  reviewable with `financials`. Do not splice original values into corrections.
  See the estimate and publication progress on stderr. Both offline commands
  verify original bytes, approval, source declarations and the entire version.
* `recorded` means archived, not known at a decision. Read `originals` and
  `revisions` separately. A statement count means that many versions have
  **at least one** item in that statement. Only fields with values contribute;
  basis lists summarize the packet, not any one issuer or period. The example
  has two original filings, no corrections, two date-only disclosures and
  no independent revision audit. An audit reference is not proof of coverage.
  Report periods are not disclosure cutoffs or a reliable historical start.
  No issuer authentication, per-stock as-of diagnosis, PIT eligibility,
  complete Full, Build, Discovery or Formal authority.
* The operator-only `filing_publication.read_filing_publication(data_root, f)`
  returns the verified inventory and unchanged private bytes. Never expose
  them to research. Storage reuses the original-evidence journal, digest
  store and writer lock. Only a final version commits. On interruption check
  `storage space` for `pending_filing_plans`, then retry the exact approved
  input. For damaged committed dependencies restore the exact backup. Input
  or approval mismatch exits 2. For new evidence preview and approve a new
  version. Never modify a previous version or use generic range updates.
* Managed originals cannot be used as [standalone samples](financials.md).
  Preparing the approval also prevents using identical external bytes in
  [indicators](indicators.md#independent-filing-input) in this data root.
  The standalone workspace-free command cannot identify detached copies.
  Copies alone never establish an independent source or grant.
* Offline synthetic checks: `scripts/test.sh tests/test_v2_filing_publication.py
  tests/test_v2_financials.py -q`. No new dependencies, real local evidence,
  network acceptance or human experience.

## Full component: one action response

This archives one approved `cn-action-day-v1` response, **not** an issuer
verification, adjustment, entitlement, payment or evidence that nothing
happened. A reported `reported-per-share-v1` snapshot or dividend page cannot
replace it. Confirm current research, archival and reuse rights for the
response and daily identity version before use. Pin independently checked
bytes from a direct unlinked local file (≤1 MiB) outside managed roots.
A path under `market_data/universe_sources` is not an independent input,
even in another workspace or a migrated data root. Reopen that archive's
typed version instead. No cross-root search for detached copies is made.
Use the [invented example](../../examples/actions-synthetic.json):

```bash
prajna-data import-daily --workspace "$ws" --file examples/actions-bars-synthetic.json \
  --sha256 d7be25a922beda633d92d6d21b99887b3ab3f9fbba8d0056a647e2dca262e17e
# v = daily version_id, not a Build
terms() {
  prajna-data init-packs --workspace "$ws" --pack actions \
    --local-actions examples/actions-synthetic.json --directory-version "$v" \
    --sha256 5b230bb55c068b89a75eaf8d253bd2a3aa5288898a3ed93a3a4f7b341b8f8b74 \
    --input-source fixture-board --archive-reference fixture-v1 \
    --expect-data-kind synthetic "$@"
}
terms --preview
# Check the plan, declared evidence and gaps. p = plan_id
terms --execute --confirm-private-archive "$p"
# a = action_version; review only
prajna-data init-packs --workspace "$ws" --pack actions --action-version "$a" --offline
prajna-data diagnose --workspace "$ws" --action-version "$a" --purpose review
```

* Reuse the [action audit](daily-actions.md) wire checks for terms, units,
  response shape, notice IDs and publication clocks. Bind that exact daily
  version, symbol, listed interval and open exchange session, not a Build
  or an equivalent directory. The evidence packet and directory each need
  valid source declarations. There are zero provider requests. Inspect
  the estimate and publication progress on stderr.
* One uncontradicted **declared** implementation gives `recorded` (exit 0).
  The example also has a separate proposal. Proposal, approval or cancellation
  alone gives `partial / no_implemented_terms`. An empty or failed response,
  including an empty ETF reply, gives `partial / source_empty` or
  `partial / source_failed`. These are review evidence only (exit 3 on
  publication and offline reopen); none prove no event. Diagnostics inspect
  the response, not its usability. No account, adjustment, decision, Full
  coverage, historical completeness, public-availability or Formal authority.
* The trusted `action_publication.read_action_publication(data_root, a)`
  reader verifies approval, original bytes and exact directory dependencies.
  It returns the private response unchanged and refuses partial observations
  unless explicitly opened with `allow_partial=True`. Never expose the
  original to Discovery. Only a final receipt commits. On interruption
  inspect `storage space` for `pending_action_plans` and resume only the
  exact approved input. Restore missing evidence from backup. Corrected
  evidence requires new approval. Invalid evidence or wrong pins exit 2.
* Before confirming, note that the prepared approval restricts the exact
  packet to typed review in this data root. The [legacy action audit](daily-actions.md#inputs-and-clocks)
  cannot independently authorize managed paths, links or matching bytes
  from an external file, even after a failed commit or loss of the original.
  Use a different, independently substantiated input for that audit.
* No new dependency. Offline synthetic checks:
  `scripts/test.sh tests/test_v2_action_publication.py tests/test_v2_daily_actions.py -q`.
  No real local, live or human evidence claimed.

## Full component: bound reported ETF unit NAV

Use an **already authorized, committed** Minimal ETF source version and a
separately authorized `cn-fields-v1/reported-nav-v1` input. A Minimal ETF
zero-retention output, an arbitrary local price import, and the legacy NAV
catalog version cannot substitute for the acquired version.

```bash
nav() {
  prajna-data init-packs --workspace "$ws" --pack nav --local-etf-nav "$file" \
    --directory-version "$price_version" --input-source "$source" \
    --expect-data-kind "$kind" --archive-reference "$grant" --sha256 "$sha" "$@"
}
nav --preview
nav --execute --confirm-private-archive "$plan_id"
# Capture nav_version even though incomplete evidence returns exit 3.
prajna-data init-packs --workspace "$ws" --pack nav --nav-version "$nav_version" --offline
prajna-data diagnose --workspace "$ws" --nav-version "$nav_version" --fields etf_nav --purpose review
```

The NAV input must contain **one ETF**, at most 366 explicit natural dates,
and match the pinned price version's identity, dates and corresponding
exchange calendar. Include closed dates explicitly. Match acquisition and
NAV data kinds; the sources and private rights are independently scoped.
Source names and digests are not proof of entitlement: verify rights
before archiving either input. Reported unit NAV is a positive decimal
string in CNY/unit, with a declared availability timestamp no earlier
than its observation session’s Shanghai close (15:00 local, comparing
actual timezone offsets). Such a timestamp does not prove when the market
actually received it.

Review shows first/last reported observations and distinguishes missing
NAV from missing price bars. The `price.gap_interval` is the selected
NAV span only; `price.acquisition_interval` separately identifies the
verified parent price version’s wider range. Neither gap list evaluates
any dates outside the NAV span. One can exist without the other. Prices,
trading/valuation signals and eligibility are not filled, revised,
or inferred from NAV. ETF shares, size, tracking-index, conversion and
dividend history remain unverified and unsupported. The output stays
partial even if there are no gaps within the small selected interval.
A prepared plan or a broken source, approval, acquisition or version
cannot be reopened as a committed reference; see storage then restore
exact evidence or approve a separately verified packet. No provider
requests. The independent `--catalog` interface is unchanged.

Offline synthetic regression:
`scripts/test.sh tests/test_v2_nav_publication.py tests/test_v2_minimal_etf.py -q`.
No actual provider, licensing proof, long-history, complete Full or
manual acceptance claim.

## Existing trusted catalog

Use an operator shell with the platform installed, outside Discovery. From
the checkout, exercise the [invented catalog](../../examples/init-packs/synthetic.json):

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
catalog=examples/init-packs/synthetic.json
prajna-data init-packs --workspace "$ws" --catalog "$catalog" --preview
prajna-data init-packs --workspace "$ws" --catalog "$catalog"
prajna-data init-packs --workspace "$ws" --catalog "$catalog" --profile full
prajna-data init-packs --workspace "$ws" --catalog "$catalog" --pack etf --pack universe
prajna-data version --workspace "$ws" --version <one_returned_version_id>
```

No strategy, live provider, API key, Build or Validation required. Standard
(default) selects three base snapshot types. Full adds five supported
extensions. Use repeated `--pack` instead for just the types you need. These
are separate import units within the [four field families](field-diagnostics.md).

| Profile | Type | Semantics |
|---|---|---|
| Standard | daily | stock-only [cn-daily-v1](daily-import.md), incl. main-board securities, exchange calendar and status |
| Standard | etf | ETF-only cn-daily-v1 including calendar and status |
| Standard | universe | reported-total-v1: total_shares, total_market_cap, circulating_a_shares |
| Full | financial | consolidated-ytd-v1: total_assets, net_profit, operating_cash_flow |
| Full | industry | reported-industry-v1: industry |
| Full | index | reported-membership-v1: index_members |
| Full | actions | reported-per-share-v1: dividend, bonus_ratio, split_ratio |
| Full | nav | reported-nav-v1: etf_nav |

Only the approved catalog is requested. Main-board daily history targets
2010, financials 2007, ETF, shares and identity as far as listing. **These
are goals, never inferred coverage.** The sample covers only a stock and
an ETF over four calendar days. Nov 27 settled without bars. Expect daily
through Nov 26, ETF through Nov 25; each enhanced snapshot is for Nov 25.
`available_through` means latest settled observation in that shard, not
continuity, common coverage, decision time or a certification. Inspect
`first_observation`, `field_cutoffs`, counts, actual declared units and
`missing_sessions` (absent listed daily bars, including halts, not zero
volume; null for sparse enhancements). No implicit forward-fill, verified
warmup, historical membership claim or eligibility.

## Trust boundary and recovery

* Use a **trusted, independently checked** UTF-8 catalog (≤4 MiB) with
  declared kind, matching source, exact file length and SHA-256 per candidate.
  Confirm archival rights first. Same license and clock rules as the
  [single import](daily-import.md). Keep credentials and real data out of Git.
  The catalog cannot execute a command or load a collector. Use regular
  files alongside it, not symlinks. Split large packages into ordered shards
  (≤32 MiB each). Each gets its **own** immutable version; no implicit union.
* For one shard, provide 1–8 whole-source alternatives in priority order.
  `scope_sha256` is the canonical `prajna_core.contracts.schema.digest`
  of the input subset `schema, data_kind, units, calendar, securities` with
  each date's exchange list sorted. Source identity and whole-response hash
  are checked separately. Fixed pack, basis, frequency, time zone, conventions,
  units, identities and requested calendar must agree. Never mix individual
  rows. Check upstream semantics (e.g. industry taxonomy) **before** allowing
  a backup. Hash checks do not independently authenticate vendor declarations.
* A collector (e.g. separately maintained CNEquity or BaoStock) may export
  normalized logical snapshots to these files. Alternatively set that
  entry's `file` to null and explicitly pass `--collector-port N` for
  `GET http://127.0.0.1:N/<source>/<sha256>`. Fixed Content-Length; no
  redirects, proxy, secrets or code exchange. No provider software runs
  inside PrajnaTrade. The port is operator-supplied, never read from data.
  Timeout default 5 s (0.1–30) per transfer. Up to three tries for disconnect,
  timeout, 408, 500, 502, 503 or 504 with 0.1/0.2 s backoff. HTTP 429
  pauses that source for the rest of the run. Retry manually after cooldown.
* Preview estimates serial input and largest source bytes across candidates,
  request limit if enabled, and missing configuration. Not a RAM or Parquet
  footprint prediction. On execution stderr streams the estimate then shard
  progress; stdout is JSON. Exit 0 means planned or all requested shards
  recorded, **not** all history covered. Exit 3 means partial/blocked:
  inspect each shard's attempts, hashes, reasons, fallback and version.
  Quarantine retains diagnostics, not rejected source data. Fix permissions
  or input and rerun. Reuse verified bytes by digest even offline. Exit 2
  includes invalid commands, root and published evidence corruption; stop
  and restore exact evidence. Never repair by substituting another version.
  `market_versions.read_pack_receipt(data_root, receipt_id)` verifies the
  private receipt; the version command rechecks the referenced evidence.

## Reported-field wire format

Follow the [universe example](../../examples/init-packs/universe.json).
`cn-fields-v1` reuses calendar, identity, license and timestamp checks, with
`reported_snapshot` basis, `pack`, exact `convention` above and a nonempty
subset of catalog fields and units. One observation per symbol, open date
and field. Use JSON integers for shares, exact decimal strings for monetary
amounts and ratios, strings for industry and unique string lists for index
membership. The date is the reported snapshot session, *not* publication,
receipt or fiscal period. Do not derive tradable values from these snapshots.
Total market cap is supplier reference only, not reconstructed PIT market
cap. Financials are retrospective consolidated balance and cumulative flows,
not a filing ledger or proof of original revisions. Optional source
`eastmoney-dividend` requires `evidence` (one captured vendor page for one
stock); reuse the a-stock-data decoder to check each ex-date and convert
per-ten cash to per-share. This establishes neither completeness nor payment.

Private `market_versions.read_field_version` verifies enhanced data;
daily Build readers accept only cn-daily-v1. This adds no dependencies.
The provider adapters alone lack independent license, calendar, exact
amount, shard and fallback guarantees. Reuse #224 Parquet, atomic writer
and version storage, #223 field checks and standard-library HTTP. Test
with `scripts/test.sh tests/test_v2_init_packs.py tests/test_v2_market_versions.py -q`.
Tests use invented files and a loopback stub, **not** real provider health,
actual market coverage or human acceptance.
