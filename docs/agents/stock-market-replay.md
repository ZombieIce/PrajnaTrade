# Main-board market evidence replay

> Historical replay on the previous installation. For the current stock workspace use [named research](../workspace-setup.md#named-research). The single-package CLI does not provide `prajnatrade data sync`.

Use `prajnatrade data sync --data-root <private-root> --input <request.json>` to
acquire or replay a response set. `data verify --build-id <id>` reports the
frozen market conclusions and links each security date to archived inputs.
`data export-snapshot --build-id <id> --output <path>` produces the existing
JSON Snapshot format. `snapshot seal` still determines the authorized interval.
Existing synthetic fixtures use the original descriptor without `provider` or
`request`.

## Evidence descriptors

The request has `schema_version: 1`, a fixed stock pool, `evidence`, and
`data_kind`. For an operator dataset use `data_kind: "real"`. Every
provider market descriptor supplies a `kind`, `source`, `available_at`,
`collected_at`, `provider` and `request`. `source` identifies the vendor endpoint
or dated exchange record, with timezone-bearing timestamps for market
availability and local collection. `request` specifies `exchange` (`SSE` or
`SZSE`), inclusive `start` and `end`, and `symbol` for every kind other than
`exchange_calendar`. An optional `path` is resolved relative to the request
file and replays its original bytes without networking. Without `path`, only
the Tencent and SZSE adapters acquire a credential-free endpoint response.
Split Tencent requests into chunks of at most 700 calendar days and use one
complete natural month per SZSE request. `base_build_id` can pin a prior set
when extending coverage.

| Provider | Evidence kind and response |
| --- | --- |
| `tencent-day-v1` | `price_archive`. Raw Tencent `data` maps the expected exchange-prefixed code to its unadjusted `day` array. Rows are `[date, open, close, high, low, volume, ...]`. Lot volume is multiplied by 100. Matching share reports supply the selected volume. Tencent lot and share reports can differ by up to 100 shares after normalization. A larger difference is an execution gap. |
| `szse-calendar-month-v1` | `exchange_calendar`. Raw SZSE monthly `data` has one `jyrq` and `jybz` row per civil date. Each `1`-flag day is a trading session. The response applies to SZSE. |
| `baostock-day-v1` | `price_archive`. Local response from the daily SDK query serialized unchanged as `error_code`, `fields` and `rows`. Select `date,code,open,high,low,close,volume,preclose,adjustflag,tradestatus,isST` and use `adjustflag="3"`. Volume is shares. `preclose` supplies the exchange reference. |
| `exchange-records-v1` | Operator-archived exchange observations described below. Cite the originating record and publication evidence in the descriptor. |

The exchange record adapter accepts these JSON shapes.

- `exchange_calendar` has `sessions`, the complete list of exchange trading
  dates in the requested interval. Request coverage claims the rest of that
  interval as closed. Supply separate evidence for each exchange in the pool.
- `security_profile` has `board: "main_board"`, `listing_date` and
  `listing_type` (`ipo` or `relisting`). The request bounds the period these
  assertions cover. If an IPO predates the available calendar, an evidenced
  `ordinary_from` marks when its special listing sessions ended.
- `trading_status` has `records` keyed by `date`. Rows can provide `status`
  (`trading`, `partial_halt` or `suspended`), `risk_warning` as a boolean,
  `price_reference`, and `previous_close`. A partial halt requires a `halt`
  object with timezone-bearing `start` and `end`. The replay supports halts
  in effect at the opening. A halt starting later leaves a gap because the
  daily response cannot establish when the first trade occurred. Include the notice's
  timestamp as the row's `available_at` if it differs from the whole archive.
- `price_archive` has `price_basis: "unadjusted"`, `volume_unit` (`shares` or
  `lots`) and `records` with `date`, `open`, `high`, `low`, `close` and `volume`.
  Rows can carry `close_available_at` and other evidenced session fields.

For daily prices, the default availability is the archive's `available_at`.
Use `request.availability_policy: "session_close"` only when the source
publication evidence supports 15:00 Asia/Shanghai availability for every
returned session. Use `close_available_at` for dates with a different
verified time. The retrospective actual open also depends on the price
source, including when opening trading resumes after a halt.

## Personal historical stock research

For an already authorized, locally archived stock build, the same read-only
verification entry may additionally report the personal research view:

```bash
prajnatrade data verify --data-root "$data_root" --build-id "$build_id" --personal-history
```

`stock_research_coverage` is unchanged: it uses the original availability
and receipt evidence. `personal_stock_research_coverage` is a separate
retrospective use of verified daily prices. It can treat a known dated daily
close from a native date-only response collected on a later date as usable
after that session closes when no original publication time is supplied.
The original receipt and availability fields are not changed. Explicitly
late releases, conflicts, missing prices, unsupported trading rules and
later corrections retain their original restrictions. This is an assumption
about historical research, not proof of availability at the time or of
an executable opening quote. ETF research retains its existing clock and path.

A verified, date-only whole-session suspension collected later can bridge
the personal derived series from its last prior valid close. No price or
trade is inferred on the suspended day, no actual status timestamp is
changed, and a known late notice or conflict remains a gap. Corporate-action
and dividend event evidence still uses its original timing and existing
accounting. The report counts price assumptions and suspension bridges
separately. A common range is the intersection for the selected fixed list,
not historical membership or independent proof of an index's composition.

`personal_stock_research_coverage.daily_stock_scope` reports each original
calendar date independently: proven candidate members, exclusion reasons,
retrospective open-price evidence, close-mark evidence and confirmed no-trade
sessions. These counts are not orders or tested portfolio NAVs. The original
all-member common ranges remain a separate diagnostic, not a limit on a
variable-membership strategy. A known risk-warning trading row with reconciled
positive-volume unadjusted prices may have separate mark-only evidence even
when the ordinary trading rules are unsupported; it still cannot be selected
or matched using those unsupported rules.

For local Python research, `prajnatrade.stock_personal_history.replay_personal_stock_history`
accepts the same pinned Data root/build, selected symbols, session start/end,
warmup and existing strategy callable. It uses the existing after-close
observation selection, stock lot matching and valuation loop; only the
selected interval and symbols are passed to the strategy and account loop.
Default `selection="daily"` exposes eligible members and per-symbol history
windows to the strategy, with the full held book retained. Strategies that
require all names on common observation dates explicitly use `selection="common"`.
Targets omitted due to a daily restriction are not liquidation instructions.
Each order is validated again at the next open, retaining restricted positions
and cash; independent cash-amount orders may continue when the total equity
basis is unknown. A held confirmed suspension can carry an evidenced previous
close only with reconciled actions, not invent a trading price. At 09:30 only
an original no-trade notice already available by that cutoff can qualify a
prior close as a frozen opening valuation; a historical after-close bridge,
late status or risk-warning daily quote cannot size an opening weight order.
A risk-warning close mark never restores trading eligibility. A personal
research decision receives a separate valuation of the same book at the
strategy cutoff, not the end-of-day valuation. A later issuer dispute or
newly known unexplained right has a gap at its own evidence clock, not an
earlier decision. A clearly timestamped price-reference release later than
09:30 cannot qualify that day's opening price band in either personal selection; that member's matching
is unfilled, without assigning a substitute band or changing other independent
cash orders. The separate end-of-day gap cutoff is 23:59:59, not the
after-close strategy decision cutoff.
For mixed orders, unknown-equity weight targets are explicitly unfilled while
valid independent cash amounts may complete; that subset cannot certify the
full basket. Unknown held valuations remain NAV gaps. There is no next-session trade constructed for the final date.
An engineering replay is not a formal strategy experiment. The returned
result is marked personal history, does not provide a sealed Snapshot or
formal Discovery receipt, and cannot qualify Validation or Shadow. The
legacy build reader still verifies all original archive/table hashes on
opening; narrowing the research window reduces consumption, not the
physical reads required for this legacy integrity check. No source download,
re-cleaning, registration or data copy is performed by this read path.

## Reading the report

`quality.price_band_decisions` records the dated exchange rule, price tick,
rounding, conclusion, status and archived evidence IDs. Ordinary main-board
bands are 10% of the exchange reference, rounded half up to CNY 0.01 with the
exchange's one-tick convention. The prior actual raw close comes from a
verified earlier bar or a separately sourced `previous_close`. It remains
separate when the exchange adjusts today's price reference for an ex-rights
session.

From April 10, 2023, the first five evidenced exchange trading sessions of a
main-board registration IPO have no daily band. The sixth session uses the
ordinary band. Earlier IPO first days can have phase-specific restrictions
and are recorded as unknown in this replay. The historical ordinary rule
window starts on January 8, 2016. The 2026 rule version starts on
July 6 and ordinary main-board bands remain 10%. Risk-warning sessions and
unproved listing histories can produce an execution blocker. [First registered
IPO listings](https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20230404_5719112.shtml),
[2023 SSE rules](https://www.sse.com.cn/lawandrules/sselawsrules2025/repeal/rules/c/c_20250612_10824490.shtml),
[2023 SZSE guidance](https://www.szse.cn/www/investor/knowledge/t20230306_599093.html),
[2026 SSE rules](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml),
[2026 SZSE rules](https://www.szse.cn/lawrules/rule/trade/current/t20260424_620190.html),
[earlier SSE IPO session restrictions](https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20180806_4607055.shtml).

`quality.market_coverage` gives the observed date endpoints and contiguous
verified ranges for each security. `quality.common_verified_ranges` shows the
jointly verified ranges and their session counts for sizing warmup. A reported
`common_range` covers the full claimed interval, which can contain gaps.
`quality.gaps` gives the affected date, symbol, reason, and evidence IDs.
A confirmed suspension is retained as a no-trade session. An unresolved
price or rule gap exports an unknown row with no executable quote. A
source-backed schema-3 Snapshot seals the execution precheck so affected
stock Validation intervals are rejected before an allowance is used. An
uncovered calendar interval or market record outside the claimed sessions
blocks export because it cannot be represented as a reliable trading date.

The offline market test uses invented observations, including the existing
schema-3 shape for halt and formal-gate coverage. It does not download or
validate the actual ten-stock pool.

```bash
scripts/test.sh tests/test_issue128_market_cli.py -q
```

## Qualify the operator's ten-stock pool

Keep the ordered list of ten approved symbols, exchanges and lot sizes in a
single versioned `stock_pool`. Use the same pool for each sync and the
Campaign. Acquire both exchange calendars, plus each security's listing
record, daily unadjusted prices and volume, trading status, and exchange
references over the intended study dates and leading warmup. Archive
issuer implementation and correction notices, including record, ex and
payment terms, and any share adjustments. Reconcile vendor payment terms
against the implementation evidence. Retain the original responses,
provenance and publication times in the owner-private acquisition directory.
See the [dividend replay input format](stock-dividend-replay.md).

Run these commands with paths outside the checkout. Set `build_id` to the ID
returned by sync, and use the intended Campaign's warmup and Shanghai cutoff.

```bash
prajnatrade data sync --data-root "$data_root" --input "$request"
prajnatrade data verify --data-root "$data_root" --build-id "$build_id" \
  --warmup-sessions "$warmup" --signal-cutoff "$cutoff" > "$private_report"
```

`stock_research_coverage.symbols` lists contiguous qualifying intervals for
each security. Compare their dates and session counts with the
`common_research_ranges` intersection. Each `common_scoring_ranges` entry
reserves the requested sessions at the start of its `research` range, then
shows the remaining `scoring` dates and count. `available_prior_history`
counts the preceding contiguous eligible sessions for the pool and for each
stock at that scoring start. An empty scoring list means the common intervals
were too short for that warmup. The cutoff defaults to 15:30 and the report
warmup defaults to zero.

Review `gaps` by stock and session. Each entry gives the reason, impacted
uses, and surviving evidence IDs and source names. A late derived observation
can affect only the feature when the raw close is timely. Missing or conflicting
execution evidence can prevent a defensible fill. Missing payment evidence
affects cash and evaluation. A verified price band based on an ex-right
reference can still leave feature, cash and valuation coverage unresolved if
the source set supplies no corresponding economic action. Confirmed
suspensions have execution evidence for no trade and break these
strict-close scoring ranges. Check price-band decisions separately for a
verified restriction or no-trade result on any specific day.

This report conservatively requires timely evidence on each session. Its
available history counts contiguous observations that qualified at their
own cutoffs. A strategy may have different lookbacks or consume only
certain features. Reconcile uncovered dates with archived sources, and rerun
verification on the newly published build ID after supplementing the evidence.
If `calendar_export_blocked` is true, resolve the reported calendar or off-calendar
records first. Keep this report and the build ID as the operator's coverage
record.

Select a single `research` interval with enough sessions to seal and split.
Sealing needs at least five common sessions. The Campaign's leading 70%
development slice must contain the requested warmup plus at least one
scoring session. The report's `scoring` interval describes pool-wide coverage
after warmup across the selected range. The Campaign freezes its separate
development and trailing Validation intervals. Authorize the selected
`research` endpoints so the seal includes the warmup dates.

```bash
prajnatrade data export-snapshot --data-root "$data_root" --build-id "$build_id" \
  --output "$snapshot_input"
prajnatrade snapshot seal --store "$snapshot_store" --input "$snapshot_input" \
  --full-history --authorization-id "$authorization_id" \
  --authorized-start "$research_start" --authorized-end "$research_end"
```

Record the export SHA-256, authorization ID, dates and sealed Snapshot ID
alongside the report. Use the same pinned build and seal arguments for an
identical replay after a later sync. Create the Campaign with the same warmup
and signal cutoff, an approved local plugin registry, and the explicit
Dividend Baseline. The report and export use no Validation allowance. The
research CLI receives the Campaign-authorized development data and published
research receipts. Run any untrusted research code under a separate OS
identity or in a sandbox without the data root, build report or sealed store
mounted.

The offline acceptance fixture has two staggered synthetic listings, a late
feature, a missing market archive record, an unexplained ex-right reference
and unverified payment terms. It verifies the reported ranges, byte-for-byte
pinned export and sealed identity, and a formal research run over the
qualified subrange using both supported stock Snapshot shapes.

```bash
scripts/test.sh tests/test_issue131_stock_coverage_cli.py -q
```

Actual ten-stock qualification is a separate operator-local activity. Record
the selected pool, source gaps and confirmed intervals only after checking the
real archive.
