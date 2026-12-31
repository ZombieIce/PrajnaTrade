# Daily and minute data

The [Data package](../../src/prajna/data/) maintains versioned facts in a
private catalog. These are library contracts for the trusted caller.
For normal use see [named research](../workspace-setup.md#named-research).
Check the [test setup](../../tests/README.md) for offline extensions.
Keep existing research and account roots separate.

## Boundary

* Data owns intake, coverage, versioned reads and maintenance. An upstream
  adapter supplies a checked source manifest, exchange-qualified symbol, ordered
  expected sessions, byte length, SHA-256 and observation clocks. A trusted
  caller supplies the live scope check (including expiry, revocation, retained
  rights and stage boundaries). Strategies never receive a connection.
* Treat timestamps as timezone-aware instants. Exact projections use one original-price symbol per shard. Stock market
  files use one row group per session, ordered by symbol. CNY prices and
  amounts are integers in ten-thousandths, volume in shares or fund units.
  A daily bar must have positive turnover and valid OHLC bounds. Unsupported
  status or incomplete days cannot support order simulation. Retain verified
  status evidence separately from bars. Reject mixed units.
* The reader must check the exact requested sessions, including any warm-up,
  before accessing market bytes. A strategy cannot use a future price from
  its own snapshot. The caller owns the research cut and binds the snapshot
  to the run.

## Snapshots and recovery

1. `DailyLake.create(new_path, scope)` initializes a private directory once.
   Reopen with `DailyLake(path, scope)`. The live predicate must explicitly
   approve source, symbol, session and fields. Pass it again on recovery.
2. `publish(shard, file)` accepts canonical daily Parquet with one row per
   group, no custom schema metadata and no footer statistics. Even a min/max
   pair could disclose another day's value. Intake makes a private byte copy
   without transcoding an independently supplied file. Retrying the same
   manifest returns the current snapshot. Corrections pass the preceding
   digest as `replaces` and replace the same ordered session set in one commit.
   Additional dates use disjoint parts. The writer lock is local and advisory.
3. `read(symbol, sessions, fields, as_of=instant, version=snapshot)` returns an
   Arrow table with session, source and snapshot metadata. Omitting the version
   selects the current head once. This slice conservatively requires the whole
   part to be approved by the cutoff. The caller must supply ordered expected
   sessions and an independently checked cutoff. No historical publication
   model for mixed per-day clocks is implied.
4. Use `backup` and `DailyLake.restore` for new destinations. Both audit
   retained snapshots and use SQLite backup plus private file copies.
   For annual originals, pass `annual_permit=permit` to **both** methods
   to recheck the whole annual input and its supporting evidence in
   addition to ordinary scope, including after relocation.
   Run exclusively under maintenance authority. External source controls are
   not copied or restored as grants. Uncommitted shards are never queried.

The lake backup excludes account and owner state. Follow the
[backup scope](../workspace-setup.md#backup-scope) for active databases.

## Whole deliveries and pool reads

Use `market_daily.trading_days` only with an already verified open calendar,
inclusive historical listing spans and explicit halt keys. A missing price
never establishes a halt. Pass that exact map to `market_daily.ingest_bars`.
It checks the original-file permit and digest, then converts the mixed original
once, preserving the original digest in coverage. A verified retry skips
decoding. A corrected delivery with the same keys passes the original digest
as `replaces`. Unchanged symbols reuse their immutable bytes. The entire
delivery shares one commit. Canonical direct inputs still use `publish`.
All additional dates must arrive in disjoint deliveries.

The supported raw layouts are Quark stock UTC midnight milliseconds and
unadjusted OHLC, Quark single-index date32 and points with a caller-bound
`INDEX:` symbol, and an explicit normalized raw ETF layout matching stock
units. The last is an adapter contract, not a verified ETF feed. A permit must
bind provider, logical partition including instrument where needed, and
digest. The whole original must fit memory and be permitted for intake.
Mixed rights, changed coverage or ambiguous clocks require separate delivery
or rejection. No all-market throughput claim follows from this path.

`read_pool(plan, fields, as_of=..., version=...)` takes ordered expected
sessions per symbol and returns symbol and original digest alongside the
selected fields. It binds one version, checks all keys and permissions before
opening the first fact file and checks scope again before return. No automatic
fallback to an older snapshot. Source clocks apply to the whole delivery.
An index amount is CNY turnover, independent of quoted index points.

## Historical and tracked minutes

Open `MinuteLake(root, scope)` on the same new catalog. Its predicate receives
an aware end timestamp. The same backup covers both tables, so maintenance
must be authorized for both dates and timestamps. Provide `ingest_minutes`
with the manifest, receipt time, actual whole-file permission and explicit
symbol-to-trading-day map. Admit a complete 241-row stock day, including a
separate auction. This adapter deliberately delays availability until local
receipt. It cannot establish what was received historically. The original
is scanned at intake. Only selected symbols and sessions persist. Requests
for narrower windows use verified row groups. Corrections bind the prior
digest. Symbols may be added one complete day at a time.

`pool_minutes.observe` takes a fixed feed set, approved full trading day,
as-of clock, and caller-supplied packet reader and permission check. Bind
period, market, unit, symbol, receipt and digest in the trusted adapter.
QQ and THS here are observation formats, not default network sources. QQ
lacks amount. Never infer the QQ volume multiplier from the numeric price.
Native five-minute bars stay separate from derived bars. The first derived
bar covers 09:31 through 09:35. The 09:30 auction stays separate.
Only positive volume contributes to OHLC.
`timely` compares actual receipt against the caller's tolerance. Delayed
bars cannot be treated as timely fills. Observation never settles or trades.
A full-day replay cannot certify live operation or historical arrival.

## Named projections and missing coverage

`inspect(plan, fields, as_of=...)` returns the bound version, missing keys,
and origin, publication, receipt and approval clocks by covered key. It
does not read the price columns. When using `read_pool` with an update
callback, the trusted adapter must check provenance and intake rights before
acquisition. A gap triggers exactly one update of missing keys. Retry reads
the returned version. An explicit version, missing permission, future
approval or a damaged object never triggers acquisition.

The stock and ETF research commands resolve their own named scopes.
Stock intake prepares missing shared slices once, under current permission.
A blocked research window never produces a binding. A valid stock price
or suspension can remain in Data even when the execution policy rejects it.
Use the named research command for an admitted subwindow or pool subset.

The offline Tencent ETF adapter accepts a pinned response. Convert reported
lots to shares. Missing turnover remains unavailable.

## Polling and point-in-time checks

`pool_minutes.poll` is a synchronous call with a trusted full-session calendar
and a contiguous, per-feed cursor supplied by the consumer. It returns only
the due suffix of the earliest unfinished session. Pass the actual clock to
a live transport. The request cutoff stays fixed even if the response crosses
the next minute. Caller-owned paused sources suppress requests, including
after a 429. The existing collector retry policy also handles timeouts.
No background worker runs. The caller must bind the cursor to the same feed
and period, keep its committed progress and recheck authority on restart.
A missing earlier day blocks later days. Late events stay observational.

## Annual stocks and exact stock projections

Use [stock_year.archive_year](../../src/prajna/data/stock_year.py) to
register a sealed Quark year without re-encoding. Bind the permit to the
manifest, calendar, membership and any exception evidence. Use
[stock_month.refresh_year](../../src/prajna/data/stock_month.py) with
`replaces` set to the previous manifest digest and the current `permit`
for a revision. Supply the verified `through` date for an open year.
Retain the original and prior snapshots. Receipt time alone cannot
establish when the market knew a value.

A stable month has one file with daily row groups. The trusted caller can
use `stock_year.select_stock` for an approved subset of an archived year.
Research never falls back to scanning the mixed original.
Prepare missing exact projections under the intake permit before a smaller
pool reads them. Reuse unchanged slices. Keep the original and round
decimal turnover half up to cents, stored in ten-thousandths. Missing
prices and estimated listing dates cannot establish trading eligibility.

Quark stock projections round positive share counts to the nearest hundred
(half up). A rounded zero does not imply suspension. Standalone shards
require turnover consistent with the rounding interval. When odd lots are
supplied, check the actual shares before rounding. TDX keeps actual shares.

For an annual source already in positive round lots, retain reported volume
and cent-rounded turnover if the boundary discrepancy is strictly less than
100 shares. Larger discrepancies, including exactly 100 shares, need one of
two separately approved checks bound to the original bar.

* For a block trade, verify the residual volume and turnover against the
  intraday price range after removing the evidenced trade.
* For a one-price day, require matching TDX OHLC and 1–99 more actual shares
  than the reported volume. TDX cent-denominated turnover must agree with
  price times actual shares within CNY 0.05. The two turnover amounts must
  differ by at most CNY 50 **and** at most one ten-millionth of TDX turnover.

Quarantine unresolved annual keys. Preserve originals. The TDX cross-check
never substitutes a price or volume into the Quark series.

### Tracked observations and year close

Use `pool_minutes.poll(..., lake=lake)` for durable observation.
It calls `tracked_minutes.admit_prefix` with the approved pool and current
permission check before returning. Advance the cursor only after persistence.
Without a lake the call decodes the packet without storing it.
Only the new tail is returned for observation. Changes to previously received
bars stay in the same DuckLake as sparse, timestamped projections. An exact
retry adds no rows. Feed identity includes provider, market, native period,
unit and symbol. Read scope uses `tracked/{provider}/{market}/{minutes}/{volume_unit}`
and the requested symbol, end and fields. Tencent amount is unavailable.

`tracked_minutes.read` checks the latest observed change through the decision.
The feed supplies bar end, not a certified publication clock. Local receipt
and local approval are distinct. Before approval, the affected revision
blocks reading, including during archival reconstruction. Neither a correction
nor an interrupted receipt authorizes retroactive orders. Keep the original
packet digest and the collector's actual receipt time. Use archived receipts
in original order. An older conflicting observation cannot extend the stream.

A closing annual release must reach the calendar's final session. Before the
year has ended the calendar must cover December 31. An open year after the
final trading day remains open until the provider seals it. Subsequent
corrections require an explicit sealed successor and the previous manifest.

### Reviewed stock terms

At trusted intake, stock windows can include reviewed issuer notices and
exchange price limits. The intake operator checks the source originals,
event coverage, status, share changes and cancellations before admission.
An explicit coverage review is required even when there are no events.
The exact sessions and disclosure set are part of the review identity.
Each distinct notice is stored once. All requested daily price bands are
preserved with their evidence independently of trading assumptions.

Use `stock_terms.read` with the live window, authorized symbols and dates,
an explicit cutoff and the current access check. The reader restricts
Parquet reads to the selected groups, filters notices by their time of
publication and checks actual receipt and admission in forward mode.
Terms are observations, including any later corrections. The research
caller chooses decision times. Engine applies the economic rules.

The DuckLake stock_terms index is append-only and belongs to the Data
snapshot. The workspace binding carries its digest and snapshot number.
Backup and relocation recheck the source permissions and all retained objects.
Reopen a restored snapshot under an independently verified current scope.
The correction interval is open at the previous decision and closed at
the current cutoff. For varying decision times pass the previous cutoff
as `since`, also for a multi-session request. The default assumes an unchanged
decision time on the previous session.

### Stock status and changed partitions

Under the annual intake permit, `inspect_status` resolves a pinned symbol
and day from the calendar, listing intervals, gaps and explicitly approved
full-day halts and resumptions in the same stock_intake revision. The
manifest binds master and calendar. Observed means a bar exists. No gap
or zero print proves a halt. No first print proves an exchange resumption.
The operator supplies separate evidence for each additional event.
New receipts on the same manifest require explicit replacement for evidence
changes. Old snapshots retain their own evidence and remain subject to
current rights. An older archive without this assessment cannot certify status.

Compare normalized price tables before encoding. Keep unchanged monthly
and exact objects, update their source metadata in the same transaction
as changed objects. Revalidate physical identity and permissions. Bounded
projections never expand to new dates during a source update.

### Daily TDX observations

The trusted caller supplies a verified g4day packet. Access to a subset
does not confer whole-packet rights. Exchange-qualified codes distinguish
Shenzhen 000001 from the Shanghai composite. Resolve index aliases before
selecting instruments. Index volumes retain provider counts.

`tdx_daily.publish_day` takes a verified trading date, its previous open
session, a dated active A-share universe, optional funds and indices, and
the authorized exact subset. The operator must authorize the whole ZIP
by its SHA-256 and the date's calendar and universe evidence by its digest
under the same provider using the date and the date suffixed by
`/universe`. The lake checks each entity independently. The packet,
reference price, status, stock B day, projections and source clocks share
a snapshot. Reported volume is in shares for A shares and fund units for
ETFs. The common adapter rounds prices to four decimals and CNY amounts
to cents. No inferred publication time, forward filling or lot rounding.
Zero blocks, incomplete bars and inconsistent amounts stay out of the
price projection. The status alone does not prove suspension.

Use [maintenance](../../src/prajna/data/maintenance.py) to prepare local
coverage. Keep sources distinct. Do not fill a missing row from another
provider. A quote does not establish trading status or permission to trade.
