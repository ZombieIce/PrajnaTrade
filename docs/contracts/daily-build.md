# Daily reference Build (#226)

Use [the synthetic import](daily-import.md) first. As the **trusted operator**,
keep the same `$ws` and replace the placeholders with the returned digests:

```bash
prajna-data build-daily --workspace "$ws" --version <version_id> \
  --symbols 000066 513300 --fields volume etf_close st suspended \
  --start 2026-11-25 --end 2026-11-27 --as-of 2026-11-27T16:00:00+08:00

prajna-data read-build --workspace "$ws" --build <build_id> \
  --symbols 000066 --fields volume st
```

The second command returns the stock's 100 shares and then zero shares.
Nov 27 remains an open date without a report. With the same Build, request
`--symbols 513300 --fields etf_close suspended`: expect 1.001 CNY/unit on
Nov 25 and a suspension flag, **not** a manufactured bar, on Nov 26.
Request `--fields open` instead: expect exit 2, no rows. Keep operator
reports private. These commands do not run strategies or contact providers.

## Read contract

- `build-daily` pins one `cn-daily-v1` Market Data Version by its SHA-256.
  That digest already binds the immutable source and Parquet object digests.
  The Build adds the fixed symbol definition, membership, identity and
  calendar digests, inclusive date bounds, offset-aware availability cutoff,
  field list, units, unadjusted prices and **unassessed** quality. It writes
  only a canonical read list. Equal selections reuse the same Build regardless
  of symbol/field order or equivalent time offsets. A revised version gets
  another Build; unchanged partitions remain shared. No strategy-specific copy.
- `read-build` defaults to that selection. Narrow any of `--symbols`, `--fields`,
  `--start`, `--end` or `--as-of`; widening any dimension fails before opening
  the version. Both IDs are lowercase SHA-256, never paths. There is no query
  language. Calendar and selected static identity (symbol, exchange, board,
  security type) are implicit. Listing and delisting details are not returned.
  Select raw [package fields](daily-import.md#input-contract) by catalog name:
  stock `close` and ETF `etf_close` are distinct; `st` is stock-only and
  `suspended` covers both. Every observation carries date, symbol and its
  declared `available_at`. After a partial correction, apply the cutoff
  per field, not to the vendor's replacement row. The row timestamp is
  the latest visible selected field clock; when clocks differ the row also
  reports `field_available_at` for those fields only. A field revised after
  the cutoff is omitted, not replaced by a different version. A late close
  never hides a previously available unchanged volume. The cutoff filters
  availability, **not** the
  calendar. This is an operator snapshot, not proof of what was known at each
  historical decision. No forward receipt or Validation eligibility is implied.
- Each read verifies the Build, version, source and referenced partitions
  for the requested dates and tables. On missing or damaged evidence, restore
  the exact bytes. Never fall back to a new version. For a full version audit
  use `prajna-data version`.
- In `prajna_core.data.daily_builds`, trusted callers pass the **PrajnaData**
  root to `build_daily(data_root, version_id, *, symbols, fields, start, end, as_of)`
  and `read_daily_build(data_root, build_id, ...)` with optional narrowing
  keywords. `read_build_manifest(data_root, build_id)` verifies **only** the
  private list. None of these are interfaces for untrusted code. A Build ID
  is not a grant. Research requires separate cycle authorization and a
  [restricted projection](daily-cycle.md); neither operator command is available through
  `prajna-discovery`.

Reuses the V2 workspace boundary, date and package checks, canonical digest,
immutable archive and pinned PyArrow column selection. No new dependency.
The prior strategy-bound materialized snapshot cannot represent a fixed
read list independent of strategy or cycle. Reproduce offline with
`scripts/test.sh tests/test_v2_daily_builds.py tests/test_v2_market_versions.py -q`.

## Cross-shard ETF review (#355 → #226)

Use the [ETF-only handoff](minimal-etf.md#etf-only-consumer-handoff-355) in
the same private workspace. The following is **offline synthetic only**.
Use its returned `etf_handoff_version`, not a shard, plan ID or path. For this
exercise set `cutoff` to the latest actual `shards[].collected_at` from the
verified receipt. Never substitute a historical market close for the receipt.

Before creation **and each read**, the trusted operator independently checks
caller, workspace, private retention and reuse rights for the entire pinned
archive, plus permitted purpose, fields and times. Stop if missing or revoked.
A hash, a matching reference or `recorded` is not authority. The CLI checks an
operator assertion against the frozen evidence; it cannot authenticate rights.
The exact fund set, interval, evidence kind and archive reference authorize
verification of all input shards. The field grant limits the review projection;
the grant cutoff must cover the archive. Select a subset only with the ordinary
Build selectors. A narrower grant must still cover the actual read.

```bash
review_etfs() {
    prajna-data "$@" --workspace "$ws" --etf-handoff-version "$etf_handoff_version" \
        --archive-reference fixture-v1 --expect-data-kind synthetic --purpose review \
        --grant-symbols 511260 513300 518880 --grant-start 2024-04-29 --grant-end 2024-04-30 \
        --grant-as-of "$cutoff" --grant-fields etf_close suspended
}
review_etfs build-daily --symbols 511260 513300 --fields etf_close suspended \
    --start 2024-04-29 --end 2024-04-30 --as-of "$cutoff"
# Use the returned build_id. Expect only 513300's two invented closes, no status.
review_etfs read-build --build "$build_id" --symbols 513300 --fields etf_close
# Expect exit 2, no rows: within archive scope, but outside this Build.
review_etfs read-build --build "$build_id" --symbols 518880
```

A `cn-etf-handoff-build-v1` list pins the handoff in `version_id`. This
transitively fixes the native versions, source and partition hashes, joint
calendar, identity and quality evidence. No copied prices or new collector.
Every use revalidates the exact #355 receipt. Holes, overlaps, conflicting
identities, lost bindings, altered evidence and cutoffs preceding a selected
shard's receipt fail closed. Restore exact evidence or publish a new handoff
and Build. A status-only suspension stays distinct from a zero or a bar.
Only the operator sees rows. Not a historical decision claim, cycle grant,
Discovery entry or Validation admission. Joint Standard consumption remains
separate.

The original `--version` single-version route is not a handoff. Existing
authorized native pins (including non-Minimal) keep their original IDs and
selection rules. The reader rebuilds the native preview and checks the
plan, source, asset and grant before following any acquisition payload.
These pins require an intact acquisition binding, including the historical exact
receipt fallback; a copied, unbound version is insufficient. Manually
imported versions remain declarations only. Exercise both contracts with
`scripts/test.sh tests/test_v2_etf_builds.py tests/test_v2_daily_builds.py -q`.
