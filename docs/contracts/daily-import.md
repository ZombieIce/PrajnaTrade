# Local daily Market Data Version (#224)

This import contract describes the general daily archive and its partitions.
Personal ETF publication and its separate member-file candidate are documented
in [ETF history](etf-history.md). Provider windows do not set research cuts.

From the checkout with the platform installed, use a **private outer
workspace outside Git**, not a strategy or its Discovery process:

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
receipt=$(prajna-data import-daily --workspace "$ws" --file examples/daily-synthetic.json \
  --sha256 fee06138695e48bffa9fbd18170973ecbc4e73991a669d406e9f3f2b575e5e36)
version=$(printf '%s' "$receipt" | python -c 'import json, sys; print(json.load(sys.stdin)["version_id"])')
prajna-data version --workspace "$ws" --version "$version"
prajna-data diagnose --workspace "$ws" --version "$version" \
  --symbols 000066 513300 --fields close etf_close previous_close --purpose decision
```

The [fixture](../../examples/daily-synthetic.json)
is invented, including dates and price series. Expect **synthetic**, four calendar
dates (both markets open on Nov 27 even though neither symbol reports), two
securities, three raw bars and four status rows. No network or strategy required.
`recorded` means published and readable, **not** verified provider coverage,
a Build, point-in-time eligibility, authorization or Validation. The operator
can verify the version without the original file. The [#223 diagnostic](field-diagnostics.md)
uses that same ID and reports the package hash, source, license, units and
collection time. Expect 000066 close STALE through Nov 26 and 513300 ETF close
through Nov 25. These are operator commands, not `prajna-discovery` routes.

For a historical main-board shard, see the opt-in [directory extension](historical-directory.md).
An ordinary security list alone does not qualify.

## Manual import and migration

For a **real or replay file**, obtain the expected source ID, private archive
license reference, data kind and exact file digest separately from the
untrusted file.
Confirm that the license covers this package, purpose and retention. If any
are unknown, stop. Do not copy these values from a response, hash arbitrary
bytes as approval or supply secret tokens. The manual operator command is:

```bash
prajna-data import-daily --workspace "$ws" --file "$package" --sha256 "$expected_sha256" \
  --source "$expected_source" --license-reference "$archive_license_id" --expect-data-kind "$expected_kind"
```

Older manual file commands for real/replay must add the three explicit
expectations. A matching hash does not check the operator's intended source,
license or data kind. None is required for an invented synthetic fixture;
if supplied, the kind must match, and source and license must be supplied and
match together, even on reuse. The checked-in daily fixture sources and
the `fixture-v1` license reference are reserved for `synthetic`: changing the
package label and restating it on the command line cannot promote a fixture. Use each option once, without
abbreviation. A non-synthetic collection cannot postdate the operator clock.
An unknown placeholder such as `unknown` or `unverified` is not a reference.
The same rules apply to [minimal-etf file imports](minimal-etf.md).
A source or license ID marked `quarantined` (case-insensitive) rejects the
import before publication, even with matching pins. A rejection does not
replace an existing version.

The pins are checks, **not** proof of authenticity, independence or rights.
The version binds the original package, not the invocation. No change to v1
bytes, version identity or reads of previous versions; `version` and `diagnose`
do not ask for new pins or assert they were provided historically.
`source_assurance: declaration_only` is a display field, not an archived
claim or a change to existing pack receipts and IDs. It distinguishes what the version proves
from any additional acquisition evidence. The local route neither fetches
data nor replaces #319's separately trusted producer and acquisition receipts.
A reported `real` label is not a trust upgrade.

## Input contract

- One licensed source per UTF-8 JSON file, up to 32 MiB for this local adapter.
  Use a regular single-link file via a direct path without traversal or
  symlinks, outside managed data, strategies, environment, PrajnaUniverse
  and workspace metadata. The reader pins the directory chain and reads
  the file once. Keep managed roots private and stable during operations.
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

On invalid package exit 2, inspect `error` and `rejection_id`; correct the
source or permission and retry with a newly verified digest. Retain the
failure reason and actual digest (when available), not unlicensed bytes.
CLI syntax errors, unsafe workspace selections and store failures may stop
before an import receipt. To check refusal without a real file, rerun the
synthetic example with `--source other --license-reference fixture-v1` or
replace the expected digest with 64 zeros: neither yields a version ID.
On interruption rerun the identical command. Only the final manifest
publishes a version. Staged content is not a version. On missing or damaged
published evidence stop and restore the exact bytes; no silent repair or
fallback to latest. An amended package creates a separate version.

Trusted operator APIs in `prajna_core.data.market_versions` take the external
**PrajnaData** root, not its market subdirectory:

- `import_daily(data_root, path, expected_sha256, source=..., license_reference=..., expected_data_kind=...)`
  returns the operator report. The same manual origin rules apply.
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
and locked PyArrow Parquet. Reuse the workspace directory descriptor guard
and local packet reader to close the gap between a path check and opening
the source. Apply storage's owner and single-link checks on version reads
and reimports, not just backup. Existing Build writers bind a strategy snapshot
or observed policy and cannot represent this independent licensed package.
Here the version ID hashes the canonical manifest including physical digests.
With the pinned writer, identical imports reuse the same version and unchanged
daily/status partitions. Different encoders can produce different physical
IDs. No mutable current pointer. Exercise success, crash/retry, rejection and
tamper handling with `scripts/test.sh tests/test_v2_market_versions.py -q`.
