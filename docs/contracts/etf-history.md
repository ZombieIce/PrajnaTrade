# Personal daily ETF history and Discovery preparation

From an empty outer workspace, install PrajnaData including the pinned
`source` extra. Use one owner-controlled local data root outside Git, shared
only with other authorized workspaces of the same owner. The ordinary
workspace setup must be complete before grant issuance. Run these commands
as operator with the same `--workspace` and, if configured, `--data-root`.
Do not pass store paths or grants to research code.

## Acquisition and custody

Omitting `--symbols` preserves the original 511260, 513300 and 518880
selection. Alternatively pass 1–16 distinct six-digit codes in the existing
Minimal ETF catalog (SSE 51xxxx/56xxxx/588xxx, SZSE 158xxx/159xxx). The
source directory must still verify each identity as an ETF. CASH is a
zero-interest account balance, not a requested security. Choose inclusive
Shanghai dates through yesterday. These dates illustrate the original basket;
select an end with completed trading sessions.

```sh
prajna-data etf-history --start 2013-07-29 --end 2026-12-14 --preview
prajna-data etf-history --start 2013-07-29 --end 2026-12-14 --personal-research --execute
prajna-data etf-history --start 2013-07-29 --end 2026-12-14 --personal-research --offline --version "$VERSION"
prajna-data etf-history --start 2013-07-29 --end 2026-12-15 --personal-research --preview
prajna-data etf-history --start 2013-07-29 --end 2026-12-15 --personal-research --execute
```

For an authorized expansion, keep the full desired basket on each call. For
example, this *plan only* names two further codes and grants no access:

```sh
prajna-data etf-history --symbols 511260 513300 518880 159612 515080 --start 2013-07-29 --end 2026-12-14 --preview
```

Use `--personal-research` only with current permission to keep and reuse
BaoStock daily result tables privately for this request. It is an operator
attestation, not a license inferred from the SDK. Recheck the provider's
terms; the [SDK example](https://pypi.org/project/baostock/0.9.4/) and
[ETF example](https://baostock.com/mainContent?file=DailyUpdates.md) show
local result storage, not permission to redistribute. The native archive
keeps the selected SDK result tables, normalized unadjusted daily data,
calendar, identities, status, receipts and references. No wire dump.
No public upload, shared service, paid fallback or unapproved symbol.

The plan without consent never inspects private history. With consent it
uses existing native receipts. Select only authorized assets. A published
version is an exact basket and date pin; another basket can reuse verified
single-symbol shards, not the old grant or the old basket identity. Inspect
the authorized preview before executing only the missing coverage. Without
a matching publication, `--offline` reports missing history or pending
publication, never fetches. New history uses serial Minimal ETF queries,
one symbol and at most 366 calendar days per balanced window, newest first to learn
listings. Pre-listing years are omitted after the directory confirms the
listing. Each request applies the pinned worker's isolation, rate, retry and
origin controls. Do not change networking or weaken those controls to
force success. Inspect `status`, `reason`, `missing_intervals` and `gaps`.
On interruption, repeat the same command: verified complete shards remain
reusable. A durable acquisition witness can repair an interrupted receipt
offline before computing the next difference. A missing receipt referenced
by a published version must be restored exactly. A concurrent writer waits
and recomputes the difference. When the worker verifies every requested day
closed, it returns the original SDK calendar only. Pin that evidence once,
not invented symbol bars. The diagnostic string alone, a weekend,
an incomplete response or an empty quote set is not proof of closure.

On success take VERSION directly from `etf_handoff_version`, not a daily
shard. Inspect `securities`, `exchange_sessions`, `units`, `price_basis`
and the receipt clocks. Missing daily rows, suspensions and zero-volume
rows are distinct; no synthetic fills. Top-level `requests` and
`transfers` describe this call; `receipts` describe the pinned inputs.
A hit or offline read must have zero requests. Do not claim a fresh fetch
from a hit. Keep exact version, grants, private dates and all rows local.
For migration use `prajna-data storage backup --to <private-destination>`
and `storage restore --from <backup> --sha256 <snapshot_sha256>` into a new
private data root; repeat the pinned offline read there. A backup is not
a grant. Re-authorize a new workspace separately.

A logical interval can intersect a longer physical shard. Keep its immutable
reference and verify the complete physical header; only licensed session
objects within the selected logical interval reach Discovery. Never trim or
replace the original shard. A conflicting listing, revision or damaged reference must
be investigated and the original evidence restored, never silently replaced.
An absent status and bar on an open day is an actual gap, not a holiday.
Repeat the original request to fill just those sessions with complementary,
non-duplicated native observations. An unverified calendar before all listings
is not inferred from quotes. Updates are not an automatic scan for vendor
restatements. A shard with no publishable observations remains incomplete.

When not even the data operator may open a longer archive, use a bounded
Discovery view. Select exact earlier fully verified personal handoffs
(PARENT), the approved ETF basket and inclusive Shanghai dates:

```sh
prajna-data init-packs --derive-etf-date-view "$PARENT_A" "$PARENT_B" \
  --etf-symbols ... --start "$S" --end "$E" --expect-data-kind real \
  --archive-reference baostock-personal-daily-v1 --preview
```

Repeat with `--execute --confirm-private-archive "$PLAN_ID"`. Reopen the
result using `init-packs --etf-handoff-version "$VIEW" --offline` with the
same basket, dates, data kind and archive reference. All three operations
check existing parent receipts, bindings and dated indices, open no market
payload and issue zero requests. They neither reverify the complete archive
bytes today nor rewrite or copy the original archive. Loss or disagreement
in parent evidence is an error, not a new download or a legacy replay.

A formal upgrade in the same workspace can reopen the exact old view when
the predecessor chain proves its owner. Missing or altered lineage and other
workspaces cannot reopen it. New views are always published by the current
owner; a pre-upgrade preview is not approval for a new publication.
Legacy full-history and review readers do not accept date-view IDs.

For portfolio continuity, an older setup record without a predecessor digest
may nominate the same physical workspace's earlier owner. The original
still-live exact grant, Build, cycle and source references must independently
verify before its Discovery cut can be inherited. A recorded but damaged
digest does not qualify. The earlier grant supplies only the cut, never
market-data authority for the new basket. Incomplete upgrade history leaves
the Validation overlap count unknown; it does not make the count zero.

This owner-bound view is not a grant. Authorize only its permitted
`etf_open`, `etf_close` and `suspended` fields for historical Discovery;
use a reference-only Build and explicitly inherit the original freeze
(`prajna-discovery etf … --inherit-cycle` for explicit study and grant).
The consumer verifies the hash and individual field commitments of each
allowed date object when opening it. Validation and days outside the view are
not opened. A damaged selected object rejects the read; the view cannot
fall back to another version, full-shard replay, a new split or a transfer.
Use the unchanged history workflow when complete present-day archive
verification is required and all affected dates may be read.

Only the original 511260, 513300 and 518880 have a rounding exception,
and only under the native BaoStock daily contract.
For a positive volume and positive whole-yuan amount, an absolute excess
below low × volume or above high × volume of at most 0.50 CNY is admitted
with a `baostock_etf_whole_yuan_rounding` precision warning. No value, unit,
clock or reported provenance is changed; a warning is not a missing row.
The exception does not apply to other products, sources, adjusted bars,
invalid units or any other validation failure. Other contradictions are
quarantined as `amount_volume_inconsistent`. Keep the original local source evidence and trading calendar,
but exclude both suspect prices from valuation, order simulation and research.
A reusable reference may be issued **with partial coverage** (CLI exit 3,
`status: partial`, `coverage_status: partial`, `quarantined` and a version).
This is distinct from a failed or incomplete transfer **without** a version.
Report affected dates, fields, reason and study impact privately. Do not
relabel an excluded date as a suspension, change a boundary to avoid it, or
call the record a complete sample. Publication is not user acceptance.

For an already retained three-ETF version, run
`prajna-data etf-history --start "$S" --end "$E" --personal-research --offline --replay-precision "$VERSION"`
with the original inclusive interval and authorization. This uses only the
original SDK result tables, reports zero requests and creates a distinct
version only if a quarantined row can be admitted under the rule above.
Warnings, the exact original acquisition receipt and unchanged source receipt
times are bound to the new version. Normal queries prefer the verified
successor and exact old pins still replay unchanged. If the original custody
link or receipt is lost, restore it exactly before reading or backing up the
precision result. Replaying a different receipt for the same shard cannot
reuse or replace the first successor; use its original publication or an
explicit existing pin. A committed precision shard without its exact
receipt requires custody reconciliation; replay never stamps a replacement,
even if the original write was interrupted before publishing the receipt.
The whole replay checks its receipt lineage and committed manifests before
any shard is written; a missing lookup index cannot turn an existing
manifest into a fresh acquisition.
No user grants, Builds or research cycles are replaced.
A new reference Build needs its own explicitly authorized research grant.
Do not use this exploratory precision evidence in broader Standard/NAV
admission, formal Validation, Shadow or trading.

## Reference Build and fixed cycle

For the ETF research preview the operator orchestration uses an existing
`historical_discovery` grant for the full basket with `etf_close`, `etf_open`
and `suspended`. A personal daily-price grant requires L3 exploration consent.
No grant is issued by preparation. `preview_etf_discovery` checks metadata
without publishing or reading prices. `prepare_etf_discovery` pins the
read list and freezes one calendar. Neither requires the researcher to
assemble a Build or split. Use the returned name and IDs, not a guessed alias.
The per-symbol `coverage` counts admitted open/close/status fields on the
visible calendar (including warmup) only. The first/last complete sessions
and missing counts express evidence coverage, not opening tradability.
`session_issues` flags affected sessions without reading price payloads.
The portfolio preview binds the visible `share_events` and `valuation_policy`
to its ID. These are reviewed advance terms, not an exhaustive event feed;
no action is inferred from a price jump. Only the run can check price levels.
Confirmed full-day halts can carry a reliable prior mark on the original
calendar, adjusted for a documented share change. This is never a raw quote
or a fill. Inspect each account’s `valuation_issues` and `share_changes`.
An N-session risk window uses N+1 consecutive marks, not N+1 backfilled
quotes. Check `risk_windows` for actual quotes, halt coverage and skipped
rebalances. Long halts can make estimates misleading. Missing inputs or
unusable risk estimates keep the existing holdings instead of inventing a
new weight. The existing >7% move warning is diagnostic only and compares
like units after known share changes. Raw bars retain their original units
and holes. Current strategy templates consume `same_session_valuations`
and `valuation_history` from `observed_inputs`: these are as-of decision
units with a source date and basis, not opening quotes. Existing external
Python is not rewritten; review any custom raw-close risk estimator before
reusing it across share events. Resume
reopens the original trial; compare never mixes pre-event-policy receipts
with new ones or substitutes a complete return for an affected account.

For a new study, reserve the common warmup (default 120 trading sessions)
before taking floor(70% of remaining sessions) for Discovery. A legacy cut
can supply additional computation-only warmup from its Discovery prefix;
never trade or score before `score_start`. Freeze the longest common warmup
before comparing 20/60/120-day runs. The calendar is immutable; later evidence
gaps remain gaps, not a reason to drop calendar days or move the cut.
To continue offline, use `prajna-discovery etf preview` with the strategy
options. The operator resolves a unique current grant, fixed version and
frozen study; narrow ambiguous studies by symbols or name. A naturally
expired grant may identify the historical cut only. Reading requires a
current grant matching the exact original scope and active source permission.
Verify the exact grant, Build and frozen cycle for the same physical private
workspace. An older upgrade's private predecessor paths may help match the
owner reference in the independently stored grant but never convey permission
by themselves. A missing old upgrade digest does not require reauthorization
when the original grant and projection can still be verified. A recorded but
invalid upgrade digest is not treated as an old omission. Never adopt a revoked,
missing or inconsistent record or infer the cut from matching dates. Historical
portfolio grants cannot create a new cut. A new reference under current authority
preserves the cut without rebinding the old grant, Build, cycle or reports.
Complete history is required only for a numeric total of previous overlap;
unknown has no count. Stored trial reports retain their original evidence.
The operator never exposes protected dates or other IDs.

To expand, reduce or recompose a basket, prefer `etf preview --symbols ...`
and optionally `--from-study STUDY` to select a prior study by name. Where a
current grant covers the selection and the lineage is unambiguous, the
operator resolves the binding; preview is read-only and run may pin the
new selection. Authorized sync can register a new release under a previously
recorded, compatible local Discovery preference. If the operator already has
the exact identifiers, the explicit name, current grant and
`--inherit-cycle` are a manual alternative, not the default. A boundary
reference never transfers authority to read.

Each ancestor must have verifiable ownership, the original physical
references, an active grant and a compatible calendar in the relevant
overlap. Ending dates may differ. Warmup and scoring use only the original
opened sessions that also fit the current licensed scope and evidence for the
selected members. All protected dates stay closed. A later listing affects
only a basket that selects it, and comparisons use compatible shared scored
dates. Conflicting calendars, missing lineage, insufficient common warmup or
protection blocking Discovery means **stop**. Do not fall back to a fresh cut.
A coincidentally matching cut in an older expanded-basket record is not
proof of declared inheritance; it cannot be adopted by the portfolio entry.
An upgrade does not erase protection or transfer grants to a different
workspace. Independently verified original portfolio grants remain usable
for their frozen study and revocable. Uncertain attribution never justifies
a fresh overlapping expanded basket.
No raw prices or protected dates belong in the preview.

The following are the underlying operator commands for the original three-
fund path, not additional manual steps for preview users. Set S and E to the
chosen interval, EXPIRY to the authorized future timestamp including offset,
and pass identifiers from the preceding private reports (VERSION, GRANT,
BUILD, CYCLE). No source files or manually constructed digests are needed.

```sh
set -- --symbols 511260 513300 518880 --fields etf_close etf_open suspended \
  --start "$S" --end "$E" --as-of "${E}T15:31:00+08:00"
prajna-data authorize-etf-research --etf-handoff-version "$VERSION" \
  --research-purpose historical_discovery --allow-l3 --expires-at "$EXPIRY" "$@"
prajna-data build-daily --research-grant "$GRANT" --cycle-reference "$@"
prajna-data cycle-daily --research-grant "$GRANT" --build "$BUILD" --name etfs --warmup 0
prajna-data project-daily --research-grant "$GRANT" --cycle "$CYCLE" --name etfs
```

Only for a new personal BaoStock historical Discovery grant with explicit L3
consent and confirmed ongoing local research rights, replace `--expires-at
"$EXPIRY"` with `--confirm-source-until-revoked`. The archived source must
support that scope without a fixed earlier deadline. This is not a default,
an extension of existing permissions, or a substitute for current source
checks. Revoke when rights end.

The cycle freezes the first joint eligible anchor after the requested warmup
and the 70/30 boundaries once. Review boundaries only; the operator projection
contains private Development data, not a public report. Use the same IDs to
repeat it. Do not re-cut a previous study when extending history. Revoke via
`revoke-etf-research --research-grant "$GRANT"` when the permission ends.

### Prepared portfolio Discovery inputs

Within a private physical workspace, the portfolio `etf run` can reuse a sealed
preparation of an exact verified input. No manual cache name or new grant is
required. Only native synthetic fixtures or the recognized BaoStock personal
archive with verified private research and archive rights qualify; the ordinary
read path does not persist this preparation for other sources.

A first run verifies each selected native partition before retaining only its
approved warmup and Development price/status values (no protected dates or
additional fields). The authenticated workspace, source/Build/frozen scope,
clock, qualification and corporate event evidence must still agree on reuse.
An exact reuse authenticates its current license, proofs, grant/ancestor scope,
expiry and actual prepared bytes, without routinely rereading original market
payloads. It does not attest current archival disk health. A committed but
missing/damaged or non-matching packet is not a raw fallback. The direct
owner-bound packet and its no-replace readiness marker must both exist and
agree. A crash between their publications leaves an incomplete preparation;
existing evidence is kept, not silently overwritten. If both are absent,
there is no local evidence of a completed preparation and a currently
authorized run may prepare from scratch. This is not a separate rollback
journal. Revocation retains the existing grant-lock ordering: a cooperating
revocation command may wait for an active operation, but an expired or
effectively revoked grant cannot authorize a new operation. A distinct
workspace, frozen selection or evidence has a distinct preparation identity;
historical reports are never rewritten. The worker still receives only
session-scoped inputs, not access to the prepared file or the source archive.
Neither the preparation nor a new run changes the cut or grants Validation,
Shadow or trading permission. The first preparation inherits the cost of the
authorized raw reads; warm replays are a separate timing mode.

L3 means a daily-bar assumption for historical exploration at Shanghai
15:31, not verified publication. The opening observation is an economic
price, not proof of an executable trade. Neither same-day volume nor closing
status establishes opening availability. Unknown publication and revision
times stay unknown; actual receipt and observed readback are never moved
back. No system replay, formal Validation, Shadow or orders. Offline tests
using an SDK double prove engineering behavior only. The operator must verify
a reviewed installed candidate with real data before independent user acceptance.
