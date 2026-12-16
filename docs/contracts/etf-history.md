# Personal daily ETF history and Discovery preparation

From an empty outer workspace, install PrajnaData including the pinned
`source` extra. Use one owner-controlled local data root outside Git, shared
only with other authorized workspaces of the same owner. The ordinary
workspace setup must be complete before grant issuance. Run these commands
as operator with the same `--workspace` and, if configured, `--data-root`.
Do not pass store paths or grants to research code.

## Acquisition and custody

Only 511260, 513300 and 518880 are requested. Choose inclusive Shanghai dates
through yesterday. The following starts at the first of the three listings;
the end is illustrative. Select an end with completed trading sessions.

```sh
prajna-data etf-history --start 2013-07-29 --end 2026-12-14 --preview
prajna-data etf-history --start 2013-07-29 --end 2026-12-14 --personal-research --execute
prajna-data etf-history --start 2013-07-29 --end 2026-12-14 --personal-research --offline --version "$VERSION"
prajna-data etf-history --start 2013-07-29 --end 2026-12-15 --personal-research --preview
prajna-data etf-history --start 2013-07-29 --end 2026-12-15 --personal-research --execute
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
uses existing native receipts. New history uses serial Minimal ETF queries,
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
not three invented symbol bars. The diagnostic string alone, a weekend,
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

Extend the exact interval outwards; do not shorten it across an existing
physical shard. A conflicting listing, revision or damaged reference must
be investigated and the original evidence restored, never silently replaced.
An absent status and bar on an open day is an actual gap, not a holiday.
Repeat the original request to fill just those sessions with complementary,
non-duplicated native observations. An unverified calendar before all listings
is not inferred from quotes. Updates are not an automatic scan for vendor
restatements. A shard with no publishable observations remains incomplete.

The three authorized funds use the native BaoStock daily contract only.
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

Use the installed operator in a registered workspace. Set S and E to the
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
