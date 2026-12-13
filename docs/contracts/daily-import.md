# Local daily Market Data Version (#224)

From the checkout with the platform installed, use a **private outer
workspace outside Git**, not a strategy or its Discovery process:

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
prajna-data import-daily --workspace "$ws" --file examples/daily-synthetic.json \
  --sha256 fee06138695e48bffa9fbd18170973ecbc4e73991a669d406e9f3f2b575e5e36
prajna-data version --workspace "$ws" --version <version_id>
```

Replace `<version_id>` with the returned digest. The [fixture](../../examples/daily-synthetic.json)
is invented, including dates and price series. Expect **synthetic**, four calendar
dates (both markets open on Nov 27 even though neither symbol reports), two
securities, three raw bars and four status rows. No network or strategy required.
`recorded` means published and readable, **not** verified provider coverage,
a Build, point-in-time eligibility, authorization or Validation. The operator
can verify the version without the original file. Neither command is a
`prajna-discovery` route.

For a historical main-board shard, see the opt-in [directory extension](historical-directory.md).
An ordinary security list alone does not qualify.

## Input contract

- One licensed source per UTF-8 JSON file, up to 32 MiB for this local adapter.
  Pin its **exact bytes** with a trusted, independently supplied lowercase
  SHA-256. Changing even whitespace changes the package. Check the source and
  right to keep the data offline before importing. `source` and
  `license.reference` are non-secret ASCII identifiers, not keys or paths.
  `license.scope` must explicitly permit private research **and** archival
  (`private_research_and_archive`). This checks declarations; it cannot
  authenticate the supplier, certify legal rights or authorize redistribution.
  Keep the original license separately. Do not relabel synthetic/replay as real.
- Use the exact keys in the example, `cn-daily-v1`, `1d`, `Asia/Shanghai`,
  `unadjusted`, and `data_kind` = `synthetic`, `replay` or `real`. The
  [calendar](../adr/0006-v2-calendar-migration.md#offline-preview-p0) is
  contiguous, including closed dates. Security keys are six-digit strings;
  `main` =沪深主板 (including former SME), `etf` =沪深 ETF. Listing is
  inclusive, formal delisting exclusive, independent of first/last quotes.
  Keep unknown delisting and announcement time null. An effective date alone
  is not evidence of what was public. No inference of historical membership.
- Supply [catalog units](field-diagnostics.md) for exactly the included kinds.
  Always declare calendar, security, st and suspended. Stocks use unprefixed
  price/volume/amount/turnover names; ETFs use the corresponding `etf_`
  names, without turnover. Rows have the same keys for both kinds. Use plain
  nonnegative decimal **strings** (up to 18 integer and 12 fractional digits)
  for prices, amount and turnover; prices must be positive. Volume is an
  integer in shares or fund units, **never lots**. Amount is exact CNY for the
  same trades as OHLCV: low × volume ≤ amount ≤ high × volume, no silent
  rescaling, rounding tolerance or mixing of sessions. Turnover is a ratio,
  not percent. Previous close and turnover may be null. ETF turnover and ST
  must be null.
- Supply nonempty daily and status lists, independently sparse, unique per
  symbol/open session. ST and whole-day suspension are nullable booleans;
  suspension forbids positive volume. A missing row, null flag and reported
  zero remain distinct. No gap filling, alignment to the quote union or
  tradeability claim. `available_at` uses an explicit offset, not just the
  session date. Bars cannot precede 15:00 Shanghai. No evidence after the
  source snapshot's `collected_at`. These are declared source clocks, not
  actual receipt by a forward account. Late corrections need their own
  availability, not the original publication time.

## Recovery and trusted integration

On invalid input exit 2, inspect `error` and `rejection_id`; correct the
source or permission and retry with a newly verified digest. Retain the
failure reason and actual digest (when available), not unlicensed bytes.
On interruption rerun the identical command. Only the final manifest
publishes a version. Staged content is not a version. On missing or damaged
published evidence stop and restore the exact bytes; no silent repair or
fallback to latest. An amended package creates a separate version.

Trusted operator APIs in `prajna_core.data.market_versions` take the external
**PrajnaData** root, not its market subdirectory:

- `import_daily(data_root, path, expected_sha256)` returns the operator report.
  `read_import_rejection(data_root, rejection_id)` verifies a rejection.
- `read_market_version(data_root, version_id)` returns `(manifest, rows)` after
  verifying the manifest, source and all partition bytes. The manifest binds
  the report metadata plus `partitions` (table, date, count, SHA-256). Rows are
  ordered lists: `calendar` has date/open_exchanges; `securities` adds symbol
  to the input identity; `daily` and `status` retain their exact wire values,
  sorted by date and symbol. Keep these **private**. Future Build readers
  must apply authorization before exposing projections, not forward this API.
  `prajna_core.data.daily_package.daily_units({"etf"})` gives the single-kind
  unit map. Do not promote this format to a live feed.

Use a direct owner-private root outside Git. Existing data and market
directories must be owned by the operator with mode 0700; import does not
repair them. Path-only APIs reject parent traversal and reserved directory
names (`.prajna`, `PrajnaStrategies`, `PrajnaTrade`, `.venv`) but cannot infer
custom roots. For a configured workspace, use the CLI or first call
`prajna_core.data.market_storage.validate_market_roots(roots)` and pass
`roots.data`. CLI and storage checks compare actual ancestor identity and
reserve ambiguous case or Unicode variants of not-yet-created paths.

No dependency added. Reuse V2 catalog and listing checks, the legacy adapter's
private storage, writer lock, fsynced atomic archive and hash verification,
and locked PyArrow Parquet. Existing Build writers bind a strategy snapshot
or observed policy and cannot represent this independent licensed package.
Here the version ID hashes the canonical manifest including physical digests.
With the pinned writer, identical imports reuse the same version and unchanged
daily/status partitions. Different encoders can produce different physical
IDs. No mutable current pointer. Exercise success, crash/retry, rejection and
tamper handling with `scripts/test.sh tests/test_v2_market_versions.py -q`.
