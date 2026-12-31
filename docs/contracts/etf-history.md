# Personal daily ETF history and Discovery preparation

> [Current source policy](../architecture/v2-overview.md#scope-and-transition)
> limits BaoStock to authorized offline archives. Any live BaoStock examples
> below describe legacy syntax only. Do not request data, calendars, retries
> or fallback from that source.

For a fresh [personal dataset](etf-personal-dataset.md), use named intake and
confirm the boundary once. Grant issuance and study commands below apply
only to the older study route.

<a id="member-files-430-local-candidate"></a>

## Incremental maintenance

For a single offline `update-packs --etf-handoff` operation, each ordinary
Minimal ETF shard undergoes one full static decode and quality assessment.
On subsequent uses of the same version within that update, Data rechecks
the native plan, source binding, raw capture, normalized package and each
physical partition in order. It reuses only the audited facts for identical
bytes. Changed or unavailable bytes block publication. The next command or
job starts with no such results. This does not relax the distinct checks
for member-only history, field handoffs or protected research reads.

## Member files and daily partitions

See [the shared reading boundary](../architecture/v2-overview.md#named-etf-data-reuse).
Reusing an existing layout does not change a frozen cut or grant permission
for Validation or forward tracking. The new personal writer has been exercised with isolated
synthetic inputs. Existing installations and historical receipts are unchanged.

Provider windows are acquisition units. At personal history publication Data
joins verified daily and status rows by member and session, preserves capture
clocks, and writes one sorted Parquet per distinct member content. One row
group per day permits column reads without crossing a session boundary.
An immutable index pins the footer and column byte ranges by digest. The
handoff receipt commits all member indexes last. Failed stages may leave
unreferenced objects for idempotent retry. Corrections with changed content
get new objects. Historical receipts without indexes retain their old reader.

For an unchanged member during basket expansion or an offline precision
correction, the ordinary writer considers a prior index only when the symbol,
logical dates, source versions and field-evidence receipts match exactly.
It checks the referenced bytes, index, schema, rows and clocks against the
newly authenticated input before reusing that index. Missing or damaged
references fail publication. Conflicting historical encodings, a different
window or no earlier pin use the normal
writer. No extra store or index scan is required. A changed member gets a
complete immutable file, not a patch to its predecessor.

An authorized `etf-history --execute --personal-research` hit on a complete
original publication reuses verified source rows. For named intake retain
`--dataset NAME` and its current owner and rights. A full hit makes no provider
request. Execute can fetch missing coverage on a miss. Pinned
`--offline --version` replay stays read-only. No study command converts data.

For old receipts Data stages the files and indexes, then commits one binding
from the original handoff to the content-addressed layout. The pinned receipt,
source, freeze and study history remain unchanged. Retry verifies completed
objects and reuses interrupted stages. Missing or damaged committed members
stop the operation. Backup and restore carry the binding and payloads.
A snapshot does not transfer permissions or move the freeze.

The trusted reader uses positional reads for the statistics-free footer and
only adjacent authorized column chunks. It verifies each chunk independently.
Darwin disables descriptor read-ahead and Linux requests random access.
Application byte traces cannot establish device-level reads.

### New personal ETF publications

The ordinary personal history writer uses member files without a switch.
On supported hosts it uses the pinned native writer for contiguous columns.
A missing or incompatible required component blocks publication. Other
hosts use standard Parquet day row groups and can require more reads.
The frozen reader accepts both arrangements. No existing file is removed.

A single-symbol personal acquisition marked `etf_storage=personal_etf_member_v1`
retains the original capture, normalized package, calendar and security metadata.
Its daily and status entries contain logical hashes of the table, date and rows.
They never identify a second price file. Untagged sources still require every
original partition. Unknown formats fail closed. An intake may resume from
verified source evidence before the final member receipt exists.

Owner-side pinned replay compares the member bytes, date and column index,
daily values and clocks with authenticated captures. Backup checks mixed
publications before copying. These full audits are separate from bounded
Development reads. The frozen member API reads authorized chunks only.
Consumers that only understand daily files must reject marked price sources.
For a strict offline subset of one frozen personal basket, each selected
source shard retains its own declared storage format. Daily sources must retain
the original daily objects. For member-only sources, registration resolves the
exact frozen parent indexes, verifies the admitted fields and clocks only in
the inherited warmup and Development window, and stores references only.
No file is recreated or copied. Missing files never signal a format change.
The general metadata-only date view remains unchanged. Full consumer acceptance
is pending before changing the writer policy. Twenty-day blocks remain historical evidence.

### Offline organization of the original archive

An operator maintaining one exact original personal history runs the Data
command below. This is a one-time storage operation. Researchers keep using
the existing dataset name and the original split.

```sh
prajna-data etf-history --offline --organize-source --personal-research --dataset NAME --version ORIGINAL --symbols CODE... --start START --end END
```

Use the complete registered archive selection. The original local archive
permission, source registration, current field receipts and independent
source custody remain required. A child selection cannot stand in for its
parent. No data is downloaded or returned. Data compares the signed inputs
and the retained normalized rows with each original partition. It reopens
each proposed member to compare all dates, prices, volume, amount, nulls,
suspensions and observation clocks before publishing the source link.
The writer first stages a hidden pending link and records the matching
commitment. It activates the link by renaming it under the owner lock.
An interruption before that rename leaves the old selection in place.
The member layout remains readable by the preceding release. A new
publication marks its commitment as required. Loss of either reference
blocks the current reader. Repeating maintenance can restore a missing
reference after verifying the original version and all retained member
data. A conflicting link or damaged file blocks the operation.
A retry after staging can reuse the immutable objects. Keep the original
evidence and pre-maintenance backup for recovery.

A matching version, interval and field receipt set can supply an existing
index only after comparison against the target's verified rows. Native
member releases are checked in place. Development and independent Validation
continue to select their own allowed fields and dates. An archived volume
value cannot confer volume access. The independent supply comes from the
original version, never a narrower Development publication.

An explicitly in-sample price series may also have registered appends
without a second freeze. Data checks the same name, original source, exact
members, start, purpose, preserved field receipts and calendar prefix.
An append names its sample origin separately. It grants no new scoring
authority. Corrections cannot be presented as a continuation.

The existing storage backup includes the numbered cycle records and personal
freeze pins, Build and source receipts. Restore verifies the expected snapshot
digest, references and member data in a new archive. This recovery copy
does not contain the workspace registration, grants, reports or account.
Do not swap the managed directory with a restored copy. The original
workspace checks the physical lake identity. Keep it intact during recovery.

### Offline organization of one existing named freeze

For an explicitly authorized upgrade, the operator can issue the following
once with the exact original source interval and symbols.

```sh
prajna-data etf-history --offline --personal-research --dataset NAME --symbols CODE... --start START --end END
```

This form without a version requires one existing named freeze. It does not
register a new dataset. With an explicit parent version and no maintenance flag the command still
derives a strict subset. Pinned history replay without a dataset stays read-only.

The [locked writer](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/native/layout430/README.md) groups column chunks
across the original warmup and Development days only. The operator checks
current rights and the original evidence for open, close, suspension and the
associated clocks. The derived files are keyed to the source, Build, dataset,
freeze and projection snapshot. A final reference publishes the verified
layout. A separate digest records that publication for loss detection.
It grants no data rights. A lost reference with a retained commitment
blocks research reads. The same offline intake may restore only that
reference after comparing the original authorized observations to the
committed files. Never replace conflicting or damaged objects.

Preview and run report `data_layout` as `daily_partitions`, `member_file`
or `frozen_columns`. Once the original archive or the verified direct parent
has an active migration commitment, its member indexes supply the entire
authorized window. The price preview binds the original version and indexes.
A narrower selection keeps that binding and its own cut. Missing or damaged
members cannot trigger a fallback to Development columns or daily partitions.
Explicit maintenance can still verify an earlier Development commitment.

For a migrated independent price view, the same locked command uses the
authenticated parent headers collected while deriving the child. Layout and
projection still check the current parent registration, freeze, Build, version
and evidence objects, acquisition links, rights and deadlines. No command
inherits an earlier permission decision.

For archives without that migration, when an independent price selection
starts earlier than the committed columns, the plan reports `daily_partitions+frozen_columns` or
`member_file+frozen_columns` in chronological order. A changed layout
invalidates the preview. Without
a binding or independent commitment, complete legacy archives retain their
original read path. Member-only sources always require their member files.
A subset may reuse the exact parent files under its inherited cut.
Identical encoded members share storage by digest. Different authorized
dates, clocks or values can produce different files.
 Retry the same request after interruption. Existing daily files,
receipts and cuts remain untouched. A bound reader rejects corruption.
When original pins already reference continuous columns, a new frozen
binding can reference those same files. Its visible window stays unchanged.
The frozen reader neither runs this encoder nor requires it to be installed.
Physical changes produce new index and receipt hashes. Keep prior receipts
and freezes intact.

## Independent history within one original frozen archive

For a new, independently named basket the operator may request an earlier
continuous window only within one original, currently authorized, frozen
archive. Ordinary offline subsets still inherit their parent's exact window.
Use the installed, managed workspace and the exact original archive interval,
parent source version, members and new name. These are two distinct operations:

```sh
prajna-data etf-history --preview --independent-history --personal-research \
  --dataset NAME --symbols CODE... --start START --end END --version PARENT \
  --effective-start WARMUP_FIRST_SESSION
prajna-data etf-history --offline --independent-history --personal-research \
  --dataset NAME --symbols CODE... --start START --end END --version PARENT \
  --effective-start WARMUP_FIRST_SESSION --confirm-independent-history PREVIEW_ID
```

Omit `--effective-start` in both requests to use the first eligible anchor.
If a later gap makes that window incomplete, the preview is partial; choose a
later explicit start if appropriate. An explicit day must be the exact usable
trading session; no gaps may be skipped. All 120 warmup sessions and all Development sessions
must have complete admitted evidence or a confirmed halt, with the original
Development end and Validation calendar unchanged. Incomplete coverage has no
confirmation identifier. A confirmation commits the original parent and owner,
current chain anchor, exact dates, members and visible evidence. Changed inputs
or rights must stop; an existing matching name is idempotent, while a conflicting
name is rejected. No requests are made to the market provider, and the preview
has no authority to read protected price data.

Confirmation records only a new source. Use the normal `etf-dataset --name NAME`
preview and its confirmation with the returned source version, original
`--warmup 120` and original `--discovery-end` to freeze that independent dataset.

For price-only Discovery a completed migration of the direct parent takes
precedence over Development columns for every scoring window. The locked
reader checks the sealed parent and child handoffs and their exact shard
references. It reads the child basket's version headers and field receipts
once for its frozen calendar, observation times and field permissions.
This does not read bars for the parent basket. The complete intake audit of
unselected historical copies belongs to publication, update and deep review.

The reader verifies installation ancestry around the metadata batch, while
checking the active owner, private roots, source controls and deadlines within
it. Layout, projection and publication recheck both freezes and Builds, current
acquisition links and physical bindings of the admitted evidence. A missing or
changed dependency stops the operation. Preflight and projection bind the
selected member files and indexes. Publication checks their identities again
without reading prices or decoding indexes. For precision corrections, this
includes the predecessor header, receipt and acquisition witnesses. A source
admitted with a single witness remains valid, but a pair losing a witness
during the run is rejected. Migrated direct baskets and subsets that inherit
their parent's cut retain their full admission checks. Publication also
rechecks their selected source links, freezes and Builds, including the
original cut for an inherited subset. The requested warmup and scoring range
still constrain every price read. No admission survives the command.

Only when the parent has no migration commitment can price-only Discovery
use committed columns of the original parent or
another basket derived directly from it. Data checks the existing freeze
index, owner, handoff versions, shard and field references. The chosen
layout must cover all requested members and fields for a continuous suffix
of the target warmup and scored sessions. Prefer the longest covered suffix,
with the direct parent first on ties. Before opening price data, assign any
earlier days to their original authorized partitions or member ranges.
When no suffix qualifies, use only the original path.
The target retains its own Build, calendar, coverage, observation hashes,
capture clocks and current permissions. A narrower selection checks its own
coverage including halts. A conflicting binding, missing selected range or
damaged committed object stops the read. Discovery never writes a
layout or prepares a new archive.

Preview and execution admit the target separately. Each storage read keeps
its live checks. During a detached in-memory price ledger, eligible installed
strategies without extra dependencies recheck the private origin, target
source and any independent parent control on every decision, including their
physical bindings, withdrawal state and expiry. Incomplete controls or prior
withdrawals retain full checks. Publication rechecks the installation and
strategy. Old receipts keep their own identities. Formal Validation and Shadow
remain unavailable through this operation. The engineering candidate has been
exercised with invented SDK archives; release installation and real archive
registration require their own verification and permission.

## Original operator workflow

From an empty outer workspace, install PrajnaData including the pinned
`source` extra. Use one owner-controlled local data root outside Git, shared
only with other authorized workspaces of the same owner. The ordinary
workspace setup must be complete before grant issuance. Run these commands
as operator with the same `--workspace` and, if configured, `--data-root`.
Do not pass store paths or grants to research code.

## Acquisition and custody

Current use is limited to offline reuse of the original approved version.
Report gaps and stop. Live transport details below describe historical
receipts and cannot authorize a request.

Omitting `--symbols` preserves the original 511260, 513300 and 518880
selection. Alternatively pass 1–16 distinct six-digit codes in the existing
Minimal ETF catalog (SSE 51xxxx/56xxxx/588xxx, SZSE 158xxx/159xxx). The
source directory must still verify each identity as an ETF. CASH is a
zero-interest account balance, not a requested security. Choose inclusive
Shanghai dates through yesterday. These dates illustrate the original basket;
select an end with completed trading sessions.

```sh
prajna-data etf-history --start 2013-07-29 --end 2026-12-14 --preview
prajna-data etf-history --start 2013-07-29 --end 2026-12-14 --personal-research --offline --version "$VERSION"
prajna-data etf-history --start 2013-07-29 --end 2026-12-15 --personal-research --preview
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
A stopped intake also reports the committed `completed_intervals`, the
remaining plan's `missing_intervals`, and whether the source requested a
`paused` stop. These are shard windows, not a claim of complete prices on
every session. Its `failure` separates the closed reason category from a
verified stage (or `unknown`), a recognized numeric SDK code (or null), and
the existing retry classification. A count not supported by the worker
envelope and progress frames is null, never inferred from the planned calls.
SDK messages, connection details and
rows do not appear in these diagnostics. A bounded transport policy is not
permission for an operator to retry. A new read-only preview recomputes
missing windows from retained receipts; it can differ from a failed plan's
unprocessed tail without redownloading accepted windows.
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

For authorized, privately archived, unadjusted native BaoStock ETF daily bars
in CNY and fund units, use exact decimal arithmetic: `D = max(0, low ×
volume − amount, amount − high × volume)`. A valid in-range fractional
amount passes normally. For positive volume and a positive, numerically
integral amount (including decimal spellings such as `2000.0000`),
`0 < D ≤ 0.50` CNY is retained with `baostock_etf_amount_precision_v2`.
This is an observed precision allowance, not a provider rounding guarantee.
It applies by source, instrument type and units, not an ETF code list.
A relative excess (D divided by the breached price × volume boundary)
may help describe scale when the denominator is positive; it is not an
admission criterion. It can be derived privately from the preserved inputs;
it is not a new receipt field. No value, clock or provenance is changed.
Zero-volume/zero-amount placeholders remain nontradeable. Different sources,
stocks, mixed stock/ETF envelopes, adjusted prices, invalid units and
other quality failures do not receive this allowance.
Other contradictions are
quarantined as `amount_volume_inconsistent`. Keep the original local source evidence and trading calendar,
but exclude both suspect prices from valuation, order simulation and research.
A reusable reference may be issued **with partial coverage** (CLI exit 3,
`status: partial`, `coverage_status: partial`, `quarantined` and a version).
This is distinct from a failed or incomplete transfer **without** a version.
Report affected dates, fields, reason and study impact privately. Do not
relabel an excluded date as a suspension, change a boundary to avoid it, or
call the record a complete sample. Publication is not user acceptance.

For an already retained ETF version, run
`prajna-data etf-history --start "$S" --end "$E" --personal-research --offline --replay-precision "$VERSION"`
with the original inclusive interval, symbol set (pass `--symbols …` for a custom basket)
and authorization. Historical `baostock_etf_whole_yuan_rounding` warnings
keep their original identity and cannot be reinterpreted outside the original
511260/513300/518880 envelope. That read-only v1 guard does not constrain new
v2 acquisitions. This uses only the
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

L3 means a daily-bar assumption for historical exploration at Shanghai
15:31, not verified publication. The opening observation is an economic
price, not proof of an executable trade. Neither same-day volume nor closing
status establishes opening availability. Unknown publication and revision
times stay unknown; actual receipt and observed readback are never moved
back. No system replay, formal Validation, Shadow or orders. Offline tests
using an SDK double prove engineering behavior only. The operator must verify
a reviewed installed candidate with real data before independent user acceptance.
