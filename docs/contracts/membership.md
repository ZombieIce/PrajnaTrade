# Historical index and industry snapshots (#238)

Use a private operator workspace. No strategy, provider login or Validation.
Run this [invented shard](../../examples/membership-synthetic.json) from
the checkout with the platform installed:

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
prajna-data import-daily --workspace "$ws" --file examples/directory-synthetic.json \
  --sha256 90a6592c22f805be9bced93868e95403dbe7820b28fb5365e9a1f06c9ac9e1fe
prajna-data import-membership --workspace "$ws" --file examples/membership-synthetic.json \
  --sha256 19ef2077b297bbf003c34ff95fc68f880f5dcc453b42a2277b281397dc469b95
# Set v to the first version_id, h to the second snapshot_id.
lookup() {
  prajna-data membership --workspace "$ws" --version "$v" --snapshots "$h" \
    --series "$1" --date "$2" --as-of "${2}T${3}+08:00" "${@:4}"
}
lookup hs300 2024-04-29 16:00:00
lookup zz500 2024-05-06 16:00:00 --max-age-days 6
lookup sz50 2024-05-06 16:00:00 --purpose review
lookup industry 2024-04-29 16:01:00
lookup industry 2024-05-06 16:01:00
```

* HS300: 5 reported, 2 matched, 3 excluded (2 outside the main board,
  1 unmatched main-board name). Never call the intersection a full index.
* ZZ500: 1 matched, stale by 6 calendar days. Without the explicit
  lookback the result is blocked. SZ50: 1 for review only; the Apr 30
  update does not make the May 6 query visible in April.
* Industry: blocked before the first period. On May 6, 1 match, 2 missing,
  taxonomy version reserved. A single period supplies all classifications;
  no per-stock fallback to a previous period or future backfill.

## What to pin

Reuse the [historical directory](historical-directory.md) for the settled
open session, visible then-listed identities and unresolved notice count.
ST or halted names remain. No quote, execution or survival filter.
Match the directory's data kind. The [Full](init-packs.md) observations
describe per-stock fields in a shard; they cannot attest to an entire
index including off-board names, query/update pairs or a taxonomy vintage.
An imported whole-snapshot history therefore uses the existing private
[membership archive](universe.md), its writer lock, digest checks and
backup path. No new dependencies. Do not infer an index from the union
of positive per-stock observations.

Supply one directly accessible UTF-8 JSON file (≤32 MiB), one independently
checked SHA-256, one source and one confirmed private research/archive
license. See the exact keys in the example. No credentials. The operator
is responsible for rights, clocks and version provenance. The digest pins
the complete history, metadata and clocks. Reimports are idempotent;
corrections require a new snapshot ID and the correction's actual public
availability, never the replaced value's release. Retain earlier versions
for replay. Do not splice revisions. A damaged pin must be restored.

* For each series supply at most one whole snapshot per provider
  `query_date` (historical date requested, not the actual download).
  `update_date` is the source's reported update, nondecreasing and no
  later than the query. `collected_at` is the separate offset timestamp
  for this archive. Neither date proves a public release.
* `effective_date` is a supported first economic date. `available_at` is
  the first public availability of the entire returned version. Offset
  timestamps include equality; date-only disclosure waits until the next
  open session. Use null for unknowns, never midnight or the update date
  by assumption. Default `decision` requires both facts. Explicit
  `--purpose review` allows unknowns only for retrospective inspection.
  Neither mode uses a future query, known future change or late release.
* Select the latest eligible whole period. Default age zero means same
  provider query date. `--max-age-days N` allows a prior query within N
  calendar days, reported STALE. Update age is shown separately because a
  provider may return the same unchanged snapshot on consecutive dates.
* Index members are distinct six-digit stock codes. Include ChiNext and
  STAR in source counts only. Short rosters are incomplete. Unmatched
  main-board names may reflect directory coverage, lifetime or notices,
  not necessarily non-main stocks. Industry uses a symbol-to-label map
  plus taxonomy and nullable version. Omit missing labels; do not infer
  cross-version equivalence. Missing industries affect dependent uses only.
* Exit 0 means the operator query completed. Check `quality`: BLOCKED if
  no usable period, otherwise WARNING, at best L3 exploration. Check
  `coverage`, counts and `issues` before use. READY describes the selected
  snapshot only. No proof of historical completeness, exact timing, weights,
  current receipt, Validation or automatic admission. Unknown timing stays
  out of decisions. Keep all private reports, paths and source bytes out
  of Discovery. Only trusted binding may use `load_snapshots` then
  `select_membership` on the grant's visible main-board identities.

## Independent checks and limits

* Offline: `scripts/test.sh tests/test_v2_membership.py -q` exercises all
  nine cells below with **generated identities** and synthetic availability,
  and separate smaller negative cases. These are not provider records.
* Local reference only: prior BaoStock 0.9.4 probe summary, distinct counts
  from each response and updateDate **on its sampled row**. Not a fresh
  vendor call, a check of every row's update, or licensed ingestion.
  For an authorized independent check, query each of query_hs300_stocks,
  query_sz50_stocks and query_zz500_stocks for each date, compare distinct
  codes with row count, check every updateDate before normalizing and
  separately establish archival permission, effect and publication.
  Do not commit responses or assume uniform dates if they disagree.

| Requested | HS300 | SZ50 | ZZ500 | Sampled update date for all three |
| --- | ---: | ---: | ---: | --- |
| 2010-01-04 | 300 | 50 | 500 | 2010-01-04 |
| 2024-04-29 | 300 | 50 | 500 | 2024-04-29 |
| 2024-12-31 | 300 | 50 | 500 | 2024-12-30 |

* Independently, a prior industry snapshot summary began Jan 29, 2010.
  No Jan 4 period. Its Mar 29, 2024 period covered 3,197 of 3,199 on
  Apr 29; Dec 31 covered 3,175 of 3,175. These denominators were derived
  from available bars, **not** the historical directory. The summary
  checks nonempty values, not disclosure times or taxonomy compatibility.
* Licensed real end-to-end, live provider health and human experience:
  not run. No external data or credentials included.
