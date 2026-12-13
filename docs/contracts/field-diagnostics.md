# Offline daily field diagnostics (#223)

Run from the checkout with `prajna-data` installed. No workspace, strategy,
network, credentials or writes. This operator query is **not** a Discovery
command, provider probe, import, published version, Build, F9 assessment or
permission to use Validation data.

```bash
prajna-data diagnose
prajna-data diagnose --package universe --fields total_shares circulating_a_shares free_float_shares
prajna-data diagnose --sample examples/field-diagnostics-synthetic.json --symbols 600083 \
  --purpose decision --fields close volume total_shares net_profit free_float_shares
prajna-data diagnose --sample examples/field-diagnostics-synthetic.json --symbols 513300 \
  --start 2026-11-27 --end 2026-11-27 --package etf --fields etf_close
```

Without `--sample`, inspect the catalog only. Package IDs are `daily` (日频基础),
`universe` (市值与股票池), `financial` (财务与估值) and `etf` (ETF). They are
not initialization profiles. Inspect each field's unit, raw/derived kind,
allowed uses and reservation reason. A definition is not a coverage claim.
No calculation of derived fields here. Unqualified OHLC are unadjusted stock
prices; the ETF equivalents use `etf_` and fund units. Do not substitute
circulating A shares for free float.

With the [synthetic input](../../examples/field-diagnostics-synthetic.json),
the first stock query gives:

| Field | Availability | Quality | Latest usable | Diagnosis |
| --- | --- | --- | --- | --- |
| close | READY | PASS | Nov 27 | all three settled sessions |
| volume | PARTIAL | WARNING | Nov 27 | zero on Nov 25 is an observation; Nov 26 is missing |
| total_shares | STALE | WARNING | Nov 26 | prefix only; no automatic carry to Nov 27 |
| net_profit | UNAVAILABLE | BLOCKED | none | simulated source timeout |
| free_float_shares | RESERVED | BLOCKED | none | definition not verified; do not fetch |

The ETF query still passes for its one synthetic close. Exit 0 means the
diagnostic ran, **not** that every field is usable. Exit 2 rejects unknown
selectors, dates outside the sample, bad calendar/identity or invalid scope.
Keep results separate by symbol, field, requested interval and purpose.

- `assessed_sessions` includes only listed, settled, open sessions within the
  inclusive range (default: sample calendar). A pre-listing, closed or
  unsettled day is not a gap. No applicable sessions means no usable evidence.
  `latest_settled_by_exchange` is for the entire sample at `as_of`.
- Availability counts physical dates: full, incomplete with an internal or
  leading gap, prefix only, none, or reserved. Quality separately checks
  structure, scalar plausibility, completeness, timestamps and optional
  cross-source agreement. Null check = not evaluated. `READY` can be
  `BLOCKED` for a late input, conflict or unsupported use. `WARNING` describes
  the observed subset only; it does **not** authorize a complete series.
  `available_through` is the latest usable observation, not continuity.
  Read `missing_dates`, `rejected_dates`, `affected_dates`, `reason`,
  `impact` and `recovery` before proceeding.
- `decision` (default) checks the synthetic Shanghai 15:31 signal on **each**
  session. `review`, `valuation` and `label` compare to the sample's explicit
  `as_of`; retrospective use never grants actual valuation or label access.
  Also enforce the synthetic session's earliest observation: 09:30 for
  opens, 15:00 for final daily high/low/close, volume, amount, turnover,
  adjusted close, close-based market cap and ETF NAV. These bounds do not
  apply to previous closes, identities, flags, shares or announcements.
  A timing check does not establish revision history, receipt or source health.

## Local evidence format

Use the small synthetic JSON above. Follow the [calendar
contract](../adr/0006-v2-calendar-migration.md#offline-preview-p0) for
exchange sessions and listings. These define expected dates; they do not
certify a provider's `calendar` or `security` fields. Instead of halts/volume
maps provide per-symbol `fields`. Each entry has `source`, catalog `unit`
and sparse `observations` by session with `value` and timezone-aware
`available_at`. This is a daily diagnostic projection, not a raw event
ledger. Optional `reference: {"source":"other","value":12}` is an exact
same-unit comparator, not replacement data. Omit a field for no observations,
or supply only `failure` (`source_timeout`, `rate_limit`, `not_authorized`).
A reserved field ignores even supplied observations. This command never
fetches them. Missing timestamps cannot prove timeliness.

Reuse the platform date, number, calendar, security and settlement checks.
The existing history planner grades a strategy/Build, not isolated field
evidence; the small catalog and per-use checks fill that gap without a new
dependency. Reproduce with
`scripts/test.sh tests/test_v2_field_diagnostics.py tests/test_v2_calendar_cli.py -q`.
