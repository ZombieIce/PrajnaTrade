# Historical main-board directory (#234)

Run as the trusted operator, without a strategy. From the checkout with the
platform installed, use the [invented example](../../examples/directory-synthetic.json):

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
prajna-data import-daily --workspace "$ws" --file examples/directory-synthetic.json \
  --sha256 90a6592c22f805be9bced93868e95403dbe7820b28fb5365e9a1f06c9ac9e1fe
# Set v to the version_id printed above.
for d in 2024-04-29 2024-04-30 2024-05-06 2024-05-07; do
  prajna-data directory --workspace "$ws" --version "$v" --date "$d" --as-of "${d}T16:00:00+08:00"
done
```

Expect **synthetic** counts 2, 2, 3, 2. Security identifiers are familiar
but the dates, prices and series are invented, not market records.
000004 is still a member after its last trade. Its April 30 suspension
placeholder is a quote, not a trade. Its date-only notice is first visible
May 6. It leaves on May 7. On May 6 every quote is missing, 600083 has
an ST flag, 002001 has unknown status and 000540 is already retired.
May 1 or a clock before settlement must fail (exit 2).

## Reading the result

* Pin one licensed snapshot by version ID. Supply a same-session offset
  timestamp at or after the [Shanghai settlement bound](../adr/0006-v2-calendar-migration.md).
  Out-of-range, closed or unsettled dates fail. Only open exchanges count.
  The package must itself have been collected after that settlement.
* `effective_count` is the declared historical interval count on those
  exchanges: listing inclusive, formal delisting exclusive. It does not
  require quotes, ST, halt or liquidation-board evidence. `members` and
  `member_count` additionally require a visible listing notice.
  `retired` is a separate audit list, not a surviving-stock filter.
  Missing or late listing notices on active intervals and unconfirmed
  exits go to `unresolved` with reasons. Never use this private retrospective
  audit as a Discovery projection, grant or trading signal.
* `first_quote` / `last_quote` are visible close observations in this shard
  through the requested session. Zero volume counts as a reported close,
  not as evidence of a trade. `first_trade` / `last_trade` are **declared**
  historical endpoints, review only. In-window dates also require visible
  positive volume; earlier ones rely on the declared directory. Do not
  infer either endpoint from the shard's edges. No final trade date is
  shown before a confirmed exit. A visible announcement can identify an
  upcoming formal exit but never removes a member early.
* `st` covers ST or *ST, `suspended` a whole-session halt, and
  `delisting_period` confirmed 退市整理 status. Each is independently
  true, false or **null**. Null includes missing, unreported and late
  evidence. Inspect `status_available_at` and per-flag `unknown_count`
  among members. No forward fill or inference from missing prices, zero
  volume, current names, a future exit or another status. No flag proves
  order execution. A late correction is withheld until both its release
  and recorded correction receipt. Earlier immutable versions remain separate.
* Completion means the query ran, not that the directory is complete.
  Restore corrupt pinned bytes; never switch to the latest version.
  This is not forward data or a full-market, PIT or Validation certificate.

## Licensed input

Use [cn-daily-v1](daily-import.md) with these opt-in additions together:

1. Set `directory_basis` to `historical_intervals` **only** for a historical
   main-board shard (沪深主板 including former SME), never today's roster
   backfilled or a roster inferred from bars. Include retired identities
   and listings without reports. As with license declarations, the importer
   checks the contract but cannot authenticate completeness. One identity
   interval per symbol per version; split reused codes into separate
   versions. Never silently merge intervals or extrapolate coverage.
2. Add nullable `listing_announced_at`, `first_trade` and `last_trade` to
   every security. Keep `listing`, `delisting` and `delisting_announced_at`
   distinct. Trade dates are ISO session dates. Notices accept an exact
   offset timestamp or ISO date (usable only from the next open day).
   Preserve unknowns as null, not invented midnight timestamps. A null
   delisting supplies no exit within this shard, not proof of continuing
   listing elsewhere. Do not map a vendor's last bar to an official exit.
3. Add `delisting_period: "flag"` to units and a nullable Boolean with
   that name on every status row. As for ST and suspension, use the
   effective date for `date` and an independently supported `available_at`.
   Use a conservative shared availability when the flags have different
   source times. A daily Build can select the new flag only in this format.
   No directory or lifecycle dates are added to the research projection.

No new dependencies. Reuse the licensed import, checked Parquet partitions,
field clocks, calendar and listing validators. The ordinary fixed Build
intentionally hides lifecycle evidence and cannot explain historical
exits. The new operator query streams earlier quote partitions one at a
time. Reproduce with `scripts/test.sh tests/test_v2_historical_directory.py -q`.

## Separate source checks, not full acceptance

* [600083 notice](https://static.cninfo.com.cn/finalpage/2024-04-30/1219926371.PDF):
  April 30, 2024 halt and May 6 risk warning. Do not move it to April 29.
  [The subsequent halt](https://static.cninfo.com.cn/finalpage/2025-01-17/1222353952.PDF)
  preceded the [March 5, 2025 removal](https://vip.stock.finance.sina.com.cn/corp/view/vCB_AllBulletinDetail.php?id=10760381&stockid=600083).
* 000004: the [June 2026 notice](https://static.cninfo.com.cn/finalpage/2026-06-13/1225369784.PDF)
  projected July 13 as the final trading session; [July 14 removal](https://static.cninfo.com.cn/finalpage/2026-07-14/1225421817.PDF)
  is a separate event. Retain this later-retired name on both 2024 dates.
* 000540: [May 2023 suspension](https://static.cninfo.com.cn/finalpage/2023-05-19/1216852113.PDF)
  and [June 30 removal](https://static.cninfo.com.cn/finalpage/2023-07-07/1217260200.PDF).
  It is not a member on either 2024 date.
* For the two 3,199-name checks in [#218 group B](https://github.com/ZombieIce/PrajnaTrade/issues/218),
  independently compare effective historical identity sets (not current
  status) to the date-specific main-board captures before considering
  any ST or suspension exclusions. A local reference comparison is not
  licensed ingestion, independent vendor validation or authenticated
  publication timing. A permitted frozen full bundle, its per-field
  availability evidence and public-entry acceptance remain outstanding.
  Do not commit vendor records, private paths or credentials.
