# Independent daily intake (#471)

This first slice is an offline library contract for the trusted orchestrator. Use
a new external root, a dedicated Python 3.12 environment with the daily extra and
the matching DuckLake and SQLite extensions provisioned offline. Never attach a
live research or account root. A dedicated workspace with a private price window uses the ordinary ETF Discovery command.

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
* A synthetic test is not evidence of real A-share, ETF or index coverage.
  Broker, Validation and Shadow operations are outside this candidate.

## Local verification

The base install exercises discovery and pure observation logic. It cannot
certify persistence. For that, install `.[test,daily]` in isolation, verify
both extensions load offline, and require zero skips in the daily suite.
CI installs the daily extra for collection. Both Linux test jobs provision
signed extensions during setup. Tests and product reads never install them.

```bash
python -c 'import duckdb; c = duckdb.connect(config={"autoinstall_known_extensions": False}); c.execute("load sqlite; load ducklake")' &&
python -m pytest -q -rs tests/test_{daily_lake,development_prices,event_visibility,market_daily,minute_intake,named_prices,named_stock_discovery,pool_minutes,stock_cash,stock_year,tdx_daily}.py
```

Use DuckDB 2.0.1 with locally available matching
extensions and PyArrow 26.0.1 on the measured arm64 Mac. No extension download
is requested by the library. Upstream code and provider data rights are separate.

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
4. `backup(new_path)` and `DailyLake.restore(backup_path, new_path, scope)`
   audit retained snapshots and use SQLite backup plus private file copies.
   Run exclusively under maintenance authority. External source controls are
   not copied or restored as grants. Uncommitted shards are never queried.

Current exclusions include production rollout, unverified status,
settlement, calendar acquisition, arbitrary in-place file changes,
remote mounts and automatic compaction. No raw SQL access for consumers.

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
Use the named research command for a subwindow, pool subset or pinned version.

`ingest_etf` uses the existing raw Tencent window decoder on a pinned,
offline response. Its first provable availability is receipt. Reported
lots become shares. Turnover amount is absent and any request for it fails.
The repository's archived 510300 example is a five-day format check only.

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
Minute intake now separates days within a single mixed original, allowing
a subsequent request to admit another day for the same symbol.

`event_visibility.quark_revision` maps already authorized disclosure metadata
to identifiers. It uses 09:30 Shanghai time on the upstream available date
as an explicit date-only convention. Verify that date against the relevant
trading calendar upstream. Dividend progress is part of its identity. Neither
a proposal nor an implementation notice proves cash receipt. Given a complete
chain for a single key, `visible` selects the latest effective public revision
and then requires actual receipt and approval in forward mode. Missing or
ambiguous evidence blocks the affected value. This metadata check supplies
neither an event store nor a live source entitlement.

In independent price Discovery, a named package can select a smaller
authorized basket with `--symbols`. Coverage and first marks are computed
from the requested scoring calendar plus its exact prefix. Preview reads
that same projection. Run opens it once and uses it for all three ledgers.

`stock_year.archive_year` registers a sealed Quark year without re-encoding
in the same catalog. Only the intake operator can scan a mixed annual
file. The permit must bind the manifest including calendar and membership.
Receipt clocks describe the delivery, never historical public visibility.
Missing listed keys remain unknown absent an admissible source.
`select_stock` materializes only a separately authorized, checked set
of complete symbol histories for restricted reads. The original is not a
fallback. Direct archive replacement fails closed. Explicit revisions use
`refresh_year` with the prior manifest and the current permits. Archive backup
and restore require the whole-file permission as well as ordinary scope.


### Named Development price-only portfolios

The trusted intake operator calls `ensure_prices` with a live authorization
check and an acquisition callback for the approved parent. It reuses an
existing private binding without fetching. A first-time release admits the
complete authorized selection before publishing the name. It never changes
an existing or revoked binding. No historical source is opened by Discovery.
The 0600 control is local to this isolated workspace. Revocations and
expiry must be reflected there by its owner. There is no sync to a former
installation. Only an approved archive is eligible for this intake.

The normal command is `prajna-discovery etf --workspace ROOT run --dataset
NAME --strategy PACKAGE --run NEW_NAME`. Preview is optional. Use both
score bounds for a smaller scoring window. Use a matching package and
`--symbols` for a smaller basket. Resume and compare read sealed reports.
Explicit input verification also reads the bounded facts. Calendar changes
require separate comparisons. Historical price exploration cannot establish
point-in-time availability, dividend coverage or Shadow eligibility.

Annual intake reports both binary turnover flags and decimal checks. The
stock projection rounds decimal turnover half up to cents, stored in
ten-thousandths. The source remains unchanged. Unexplained gaps, delisting dates, and estimated
first bars are not proof of trading status or eligibility.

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

On first use the trusted source can stage an active 0600 control at
`.prajna/price-windows/NAME.json` with an approved origin and no snapshot,
and its canonical observation array as `NAME.observations` (private,
bounded by the existing 32 MiB packet limit). The first direct run binds
that authorized parent, using the same ensure_prices function. The source
owns staging and may take it offline after binding. No strategy can issue
rights. Larger deliveries must be prepared through the trusted callback.
Preview requires a prepared name. Subsequent repricing does not access
staging. The source owner must serialize control changes with the lake
writer and update expiry/revocation. Ordinary renewals preserve identity.
Anonymous workspaces cannot select an independent root by environment
override. Non-editable wheel setup still requires matching offline DuckDB
extensions provisioned by the environment owner.

Original publication time is unknown for these archive sources. New
admissions use NULL for this value. Delivery build time is recorded
separately. Approval never establishes point-in-time eligibility.

The independent launch environment pins `PRAJNA_DATA_BACKEND=ducklake`.
This prevents legacy dispatch even if the control directory, saved reports
and catalog are all missing. The binding and direct root checks still
apply. First initialization accepts only a new or empty owner-private
directory. A missing offline extension before attach leaves it retryable.
Do not use an existing research workspace for the independent environment.

### Tracked observations and year close

The trusted observer can pass a synchronous `retain(feed, day, cutoff, packet)`
callback to `pool_minutes.poll`. Call `tracked_minutes.admit` there with the
approved pool and current permission check. Persist before advancing the cursor.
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

Use stock_terms.read with the live window, authorized symbols and dates,
an explicit cutoff and the current access check. The reader restricts
Parquet reads to the selected groups, filters notices by their time of
publication and checks actual receipt and admission in forward mode.
Terms are observations, including any later corrections. The research
caller chooses decision times. Accounting and order rules belong to the
existing research executor. The named price-only CLI remains unchanged.


The DuckLake stock_terms index is append-only and belongs to the Data
snapshot. The workspace binding carries its digest and snapshot number.
Backup and relocation recheck the source permissions and all retained objects.
Reopen a restored snapshot under an independently verified current scope.
The correction interval is open at the previous decision and closed at
the current cutoff. For varying decision times pass the previous cutoff
as since, also for a multi-session request. The default assumes an unchanged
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

Install the daily extra and provision matching offline DuckDB extensions
for the independent database environment. Base commands do not require
DuckDB. A request needing it in a base-only installation fails explicitly.
V1 specification fingerprints and default ETF selection remain unchanged.
The new candidate's strategies.py content changes the V1 runtime identity.
Keep historic receipts with their original installation.


### Daily TDX observations in the independent catalog

Use the trusted intake only. The existing acquisition adapter archives one
g4day response by date. Its legacy single-instrument selection does not grant
market-wide rights. The common binary decoder accepts the Beijing file only
for explicit inventory. Exchange-qualified codes distinguish Shenzhen
000001 from the Shanghai composite. Shanghai 999999 and Shenzhen 399300
must match their selected index observations, not add duplicate instruments.
Index volumes retain provider counts and do not represent tradable shares.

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

Use `bind_stocks` with an explicit mapping of dates to packet digests
for a contiguous TDX suffix or a TDX-only series. The system prepares
missing exact stocks once under separate whole-packet permission before
granting a name. A price-only observation with no approved terms uses
`terms=None` and only admits `prices` for a named Development day.
Trading research needs verified status, price bands and sufficient
warmup. Publication and approval clocks stay distinct from the personal
dated-after-close assumption. Old names remain pinned to their original
version and require current permission. No runtime scan of the raw ZIP
or an automatic switch of source when a requested row is absent.
