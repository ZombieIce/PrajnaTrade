# Historical share events and total market cap (#235)

Private operator query. Use [the directory example](historical-directory.md)
to create an isolated workspace and set `ws` and its daily version ID `v`.
From the same checkout:

```bash
for day in 2024-04-29 2024-04-30 2024-05-06; do
  prajna-data capital --workspace "$ws" --version "$v" \
    --file examples/capital-synthetic.json \
    --sha256 b1acc959afabcd0375c2cdeaaf0d95dea3857750988ae869d4fd50785069f633 \
    --date "$day" --as-of "${day}T16:00:00+08:00"
done
```

**Invented dates, notices and values.** On April 29 expect two caps:
600083 = 20 × 10,001 = 200,020 CNY, not 20 × 8,000 circulating A
shares. 000004 uses 5,000 shares, still 5,000 on April 30. The April 30
date-only notice first supports 5,100 on May 6. All three May 6 members
lack closes, hence **zero reconstructed caps**, not three zero caps.
A reported zero-volume close on a halt is not evidence of trading.

## Input and clocks

Use the exact [event JSON](../../examples/capital-synthetic.json) shape,
one licensed source per file, UTF-8 up to 32 MiB. Keep a private copy
outside managed assets, not a link. Pin exact bytes independently. This
query does not import or retain the file. Follow the [daily license and
identity rules](daily-import.md), including matching data kind. Check
the rights and the history out of band. Declarations are not proof.

- Use the settled same-session Shanghai clock and historical main-board
  version from `directory`. Stock identity is symbol plus listing date,
  independent of quotes. Each row describes one absolute stock count,
  not a delta, ratio, lot, number in ten-thousands or a CNY balance.
  Dates and notice times are separate. Use non-secret document references.
- `change`: confirmed post-event quantity from `effective` inclusive.
  Announcement may precede or follow effectiveness. `filing`: explicit
  number of shares as of period end, **not** paid-in capital in yuan.
  Publication must follow period end. `retrospective`: unknown original,
  backfill or estimate; set version null and publication null if unknown.
  Excluded regardless of numerical agreement. Never relabel these as
  historical changes. For unknown counts omit the event.
- Per symbol, field and effective date supply exactly one original (version
  1), then contiguous corrections with their own document and publication.
  Ambiguous order fails. Select the latest effective event with a visible
  version, using its latest public correction at cutoff. Exact release
  time with offset is inclusive. A date alone waits until a later open
  session. No moving revisions or future events back to earlier dates.
- `received_at` is a separately evidenced actual receipt or null.
  `collected_at` dates the archive. An event file collected before the
  cutoff cannot cover that cutoff. Later collection does not establish
  historical receipt or authenticate event completeness. This is public
  history reconstruction, **not forward**. The close uses daily field
  availability and any correction receipt, never a prior day's close.

## Reading and reuse

`symbols` covers visible directory members. Reconcile `effective_count`
against those members and `unresolved_listings`. Missing caps stay null,
with per-field `reasons`. Inspect selected source rows in `events`:
`total_shares` includes all share classes, `circulating_a_shares` only
tradable A shares. Neither is free float. A vendor free-float number is
audit evidence only; the [catalog reservation](field-diagnostics.md)
keeps the usable field null. Zero total and circulating A above total
are retained for diagnosis but not used for that field. A float conflict
does not prevent a total-cap calculation.

Use only the same-day unadjusted A-share close (CNY/share) times
`total_shares` (shares), exact decimal CNY without float or rounding.
No adjusted, reference, open or execution price substitution. Use
`prajna_core.data.capital.read_capital(data_root, version_id, path,
expected_sha256, day=..., as_of=..., reported_version=None)` on the
trusted host with validated private market roots. Read
`symbols[symbol]["total_market_cap"]` as a decimal string or null.
Keep this operator report, source IDs, unresolved identities and event
file out of Discovery. It grants neither research nor Validation access.

Optional `--reported-version <id>` compares a licensed
[universe pack](init-packs.md) (`reported-total-v1`) with matching kind,
date and identities. The separate `review_only` section may contain
later observations. It never backfills decisions. Difference =
reconstructed minus reported, zero tolerance for exact equality, null
if incomparable. Even an exact match need not be independent evidence.

## Reproduction and limits

- Offline: `scripts/test.sh tests/test_v2_capital.py -q` includes a
  synthetic 35-gap / 10-control cross-check, a changed annual count and
  later corrections. Exit 0 indicates inspection, not full coverage.
  On exit 2 correct invalid inputs or restore the exact pinned bytes.
- Local reference, separately recomputed read-only, **not imported**:
  on April 29, 2024, compare only the 35 direct-cap gaps and the ten
  smallest direct-cap controls after excluding ST and halted names.
  Filter events by effectiveness ≤ session and date-only announcement
  < session. The 35 all have reconstructions; all ten controls agree
  exactly on total shares and cap. Independent arithmetic is not
  independent sourcing: the two event feeds may share upstream data.
  They agree exactly on total shares for 21/45, maximum difference
  five shares. This is not a recommended tolerance. Generic float and
  A-only float differ for three. Do not map vendor labels by similarity.
  The #218 group B reference combines direct caps with reconstructed
  gaps, **not** a verified uniform all-stock PIT panel. Complete
  licensed intake, original notices, revisions, full ranking and user
  experience remain separate checks.
- Issuer cross-check for 600083: the [2017 notice, p. 4](https://static.cninfo.com.cn/finalpage/2017-02-25/1203107670.PDF#page=4)
  shows 230,000,000 shares. The [2017 annual report, §6 (mirror)](https://money.finance.sina.com.cn/corp/view/vCB_AllBulletinDetail.php?id=4328359&stockid=600083)
  describes November 15 unlocking, **not** an increase in total shares.
  [The 2023 annual report was published April 30, 2024](https://static.cninfo.com.cn/finalpage/2024-06-18/1220375151.PDF).
  It cannot support April 29 even if the count agrees. [Risk warning
  notice](https://static.cninfo.com.cn/finalpage/2024-04-30/1219926371.PDF):
  suspended April 30, *ST effective May 6. These documents do not
  certify all intervening events or the original provider timestamps.

No new dependency. Reuse the catalog, #234 historical directory and
checked daily Parquet reads, release clocks and Decimal. A reported
daily snapshot lacks the event and publication chain. A join on
effective date or report year alone would look ahead.
