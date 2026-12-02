# Main-board market evidence replay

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
| `tencent-day-v1` | `price_archive`. Raw Tencent `data` maps the expected exchange-prefixed code to its unadjusted `day` array. Rows are `[date, open, close, high, low, volume, ...]`. Lot volume is multiplied by 100 and retained at the reported precision. |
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
