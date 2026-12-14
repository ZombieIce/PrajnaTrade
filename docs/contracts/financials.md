# Annual and interim filing history (#236, C)

Private operator check, **not** a research command. No strategy, workspace,
network, writes, paid service, Validation, or Shadow run. Use an authorized
sample only. This command neither opens a sealed store nor grants access to
one. Never hand its report (which includes archive metadata) to Discovery.

## Reproduce offline

```sh
for day in 04-03 04-08 04-29 04-30 05-06; do
  prajna-data financials --sample examples/financials-synthetic.json \
    --period 2023-12-31 --as-of "2024-${day}T15:31:00+08:00"
done
prajna-data financials --sample examples/financials-synthetic.json \
  --period 2023-12-31 --as-of 2024-05-06T09:30:00+08:00 \
  --symbols 600083 --fields total_assets revenue operating_cash_flow --purpose forward
```

The [fixture](../../examples/financials-synthetic.json) has **invented**
amounts, references, listings and receipts. In the first loop 600519 starts
on Apr 8, 600083 on May 6, never Apr 29 or Apr 30. Neither proves complete
revision history. The forward check blocks even on May 6 at 09:30: the
synthetic receipt is 10:00. Try `--flow quarter` (missing flows, not annual
flows), `--company parent` (no matching report), or `--delay-sessions 1`.
Exit 0 means inspected, not ready. Read `reason`, `missing_fields` and
`fields` for each security. Exit 2 rejects malformed or ambiguous evidence.

## Contract

Use the example structure and [snapshot header](init-packs.md), including
a contiguous Shanghai-time calendar, listed main-board stock identities,
source, collection time and private research/archive permission. Confirm
licensing and evidence out of band. Pass `--sha256 <independently-pinned-digest>`
for every non-synthetic file. As with share-event packets, use a direct
regular file (no links) of at most 32 MiB. Keep real data outside Git. The digest pins
bytes, not truth, authorization or filing completeness.

Supply an independently authorized external sample. Do **not** use a
[Full filing inventory](init-packs.md#full-component-original-ordinary-filings)
as a decision input. Direct archive paths under `market_data/universe_sources`
(including custom roots), symlinks and hard links are rejected for every
purpose. Review a committed inventory with `diagnose --filing-version <id>
--purpose review`. The standalone sample command has no workspace. It cannot
link detached copies to receipts or verify their independent authority;
copying or renaming a file never confers permission. The workspace-bound
[indicator command](indicators.md) also checks the selected data root.

- `pack: financial`, `convention: ordinary-filings-v1`. One row per symbol,
  calendar quarter end (`period`) and company scope (`consolidated` by
  default or `parent`). No implicit search for an older period. Report types
  are Q1, half-year, Q3 and annual. Each version names a distinct original
  or correction evidence reference and includes all three maps. Omit
  unavailable fields. No splicing: a missing revised item stays missing.
- `instant.total_assets` is the period-end balance sheet total. Optional
  `instant.attributable_equity` is 归属于母公司所有者权益合计 (consolidated
  only, not total equity or total assets); see [indicators](indicators.md).
  In `ytd`
  (default, Jan 1 through period end) or `quarter` (standalone quarter),
  `revenue` is 营业收入, **not** 营业总收入. `net_profit` is 净利润, not
  `attributable_net_profit` (归母净利润, consolidated only).
  `operating_cash_flow` is 经营活动产生的现金流量净额. Preserve signed
  CNY decimal strings including zero, up to two decimal places. No
  automatic conversion, subtraction, parent fallback or industry template.
- `announcement` is publication of version 1, not signing date, filing
  period or vendor update. Start at 1 with `revision: null`. Increment by
  one per correction; use the correction publication in `revision`. Known
  gaps, ambiguous ordering and incoherent clocks are errors. Supply
  date-only releases or precise timestamps with offsets **after** the
  period. An exact time is inclusive. A date alone waits until the next
  open exchange session at 09:30. Optional nonnegative delay adds that
  many subsequent session opens. The calendar must cover the publications
  and query date. Never approximate holidays with weekdays.
- `decision` replays public history; later archival collection is separate.
  `forward` additionally requires the selected version's actual
  `received_at` by cutoff; null, later receipt or no receipt blocks,
  without falling back to an obsolete version. `review` also checks receipt.
  Input references are non-secret identifiers, not URLs or local paths.
- The three **declared evidence** tiers apply only to returned fields.
  `verified_pit` needs a contiguous document chain and independent
  `audit: {"reference":"coverage-1","through":"2024-05-09T15:31:00+08:00"}`
  attesting completeness and checked values through the query. Unverified
  coverage (`audit: null` or expired) with original documents is
  `reconstructed_pit`, not a strict pass. For a supplier's current values
  with unknown original, use a **single** version with `version: null`,
  `revision: null`, `updated_on` (date or null), no audit, and null
  announcement if unknown. These are `retrospective`, visible only in
  review after receipt. An update is not proof of a correction. Do not
  relabel a later value as an original or approximate decision input.
  No label or valuation authority is conferred.
- A tier and `decision_input` describe the requested clock check, not an
  authenticated source, a full-universe finding, an F9 grade, or permission
  to validate, admit or trade. F9 still needs independent per-use evidence
  of facts, impact, coverage and uncertainty. Known leakage is invalid.

Reuse existing snapshot checks, field units, clock helpers and standard
library. No new dependency. A separate report selector is necessary because
the old `consolidated-ytd-v1` observations lack report and revision identity.
Their diagnostic eligibility is unchanged. The general revision feed remains
reserved. Do not submit `ordinary-filings-v1` through generic
`init-packs --catalog` or upgrade a stored `consolidated-ytd-v1` snapshot
in place. For a separately authorized archive use only the dedicated
[`init-packs --pack financial --local-filings` path](init-packs.md#full-component-original-ordinary-filings)
with an independently pinned digest and exact plan confirmation. The
example exercises a controlled **synthetic** JSON model with versioned
originals, not a supplier feed or issuer PDF. That path archives the exact
input packet; it does not authenticate its document references, establish
archive rights or prove public availability. A current-only sample with
an unknown original remains review-only via `financials`, not publishable.

## C: independent small-sample check

Use the consolidated statements for the year ended 2023-12-31. Pages
below are PDF pages. For a private replay transcribe only the five items
above from the current-year columns into the example shape, replace
fixture metadata, identities, license, documents and values, use
`data_kind: replay`, `audit: null`, `received_at: null` unless proven, and
supply a pinned digest. Use the [SSE calendar](https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20231226_5733941.shtml)
and repeat the first loop with that file. Check the values against the
statements, not the synthetic amounts.

| Issuer source | Balance, profit, cash flow | Date-only notice → first open |
| --- | --- | --- |
| [600519 annual report](https://static.cninfo.com.cn/finalpage/2024-04-03/1219506510.PDF) | 59, 63–64, 67; compare p. 5 | Apr 3 → Apr 8 |
| [600083 annual report, mirrored issuer PDF](https://stockn.xueqiu.com/SH600083/20240429298674.pdf) | 76, 79–80, 83; compare [issuer summary p. 6](https://static.cninfo.com.cn/finalpage/2024-04-30/1219926356.PDF#page=6) and [disclosure date](https://static.cninfo.com.cn/finalpage/2024-06-18/1220375151.PDF) | Apr 30 → May 6 |

- Offline synthetic: `scripts/test.sh tests/test_v2_financials.py -q`,
  including revisions, scope, exact timestamps, delayed receipts and gaps.
- Local public-facts replay: two issuers, five fields each, those dates
  verified via the installed operator command. Only reconstructed evidence;
  no exact publication time, actual historical receipt or full correction
  audit. No claim of parent/quarter real coverage or reliability since 2007.
- Online: manually cross-checked the public issuer documents and exchange
  calendar, not an automated provider, F10 history or license test.
- User experience: not run. No market data files or credentials included.
