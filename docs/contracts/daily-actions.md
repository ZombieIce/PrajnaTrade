# Explain one corporate-action day (#237)

Use `prajna-data actions-daily` **as an operator**, not from Discovery.
This is a read-only audit of a single close-to-close interval. It does not
issue orders, post spendable cash, write a research projection, infer
coverage outside the interval or grant Validation eligibility.

## Reproduce offline

From the installed checkout, start with the [invented bars](../../examples/actions-bars-synthetic.json)
and [invented terms](../../examples/actions-synthetic.json) in a clean private
workspace. Use the returned IDs in the next commands:

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
prajna-data import-daily --workspace "$ws" --file examples/actions-bars-synthetic.json \
  --sha256 d7be25a922beda633d92d6d21b99887b3ab3f9fbba8d0056a647e2dca262e17e
prajna-data build-daily --workspace "$ws" --version <version_id> \
  --symbols 000066 --fields close previous_close \
  --start 2026-11-25 --end 2026-11-26 --as-of 2026-11-28T16:00:00+08:00
prajna-data actions-daily --workspace "$ws" --build <build_id> \
  --file examples/actions-synthetic.json \
  --sha256 5b230bb55c068b89a75eaf8d253bd2a3aa5288898a3ed93a3a4f7b341b8f8b74 \
  --purpose decision --basis total_return
```

Expect synthetic evidence: the 2.00 proposal is excluded. The implemented
0.50 offsets a raw drop from 11.99 to 11.49, a zero gross return. Repeat
with `--basis raw --separate-cash`: price return is about −4.17% and 0.50 is
a separate leg. `--basis pit_adjusted` makes the prior comparable price
11.49. `--basis retrospective` is rejected for decisions; use
`--purpose review` to inspect it. Adding `--separate-cash` to **any**
non-raw basis also fails. No second cash entry is allowed.

## Inputs and clocks

* Pin a [daily Build](daily-build.md) including the effective day and
  preceding exchange session. Use `etf_close etf_previous_close` for funds.
  The comparator is the **preceding session's raw close**, never the
  ex-date row's `previous_close` (which must be the reported ex reference
  for this audit). Missing sessions cannot be skipped. Raw alone needs
  only close. For raw bars without an action file use `read-build`.
* Supply one trusted, independently hashed UTF-8 `cn-action-day-v1` file
  (≤1 MiB) and retain it privately for replay. It is not published by this
  command. Match the example keys exactly. Use the [daily package](daily-import.md)
  source identifier, license, decimal-string and timezone rules. Data kind
  must match the Build. The action file identifies one symbol, economic
  ex/conversion `date`, and a single source. The operator must verify the
  issuer terms, original source, coverage, units and revision before use;
  hashes identify evidence, not its authenticity.
* Use only a direct, unlinked external file outside managed assets.
  Paths inside a `market_data/universe_sources` archive are not external
  inputs, including archives in another workspace or a migrated data root.
  Once a [Full action response](init-packs.md#full-component-one-action-response)
  is prepared or published in the selected data root, its exact bytes **cannot**
  be used in this audit, even from a copy or the original external path.
  The legacy digest proves no separate use grant. A previous file audit
  of those bytes therefore cannot be rerun here. Preview alone does not
  change this boundary. Distinct, independently verified external inputs
  retain the legacy audit; files are not traced by digest across roots or after transformation.
  A missing original does not remove its receipt. The check scans this
  root’s immutable pack receipts once if needed (linear in receipt bytes,
  ≤32 MiB per receipt). An unreadable or invalid inventory blocks the
  audit: inspect storage and restore exact evidence. Resume interrupted
  approvals in the pack entry; review a committed response with
  `diagnose --action-version <id> --purpose review`, not with `--file`.
* `response` is `records` with nonempty `notices`, or `empty` / `failed` with
  an empty list. Neither missing nor failed responses establish **no event**.
  Each notice has a distinct source reference `id`, publication time
  `published` (ISO date or instant), status and terms. `proposal`, `approved`
  and `cancelled` are not effective. Require exactly one `implemented`
  notice for an action-based result. Multiple implementations or a conflicting
  cancellation require reconciliation, not summation.
* `available_at` covers the whole packet including revisions;
  `collected_at` is actual receipt of that version. Only use an event on
  its effective date. A date-only notice must precede the decision session.
  For `decision` or `pit_adjusted`, enforce the earlier of Build as-of and
  15:31 Shanghai, including packet receipt. Each close passes the existing
  daily Build signal and correction gates on its own session. Never backdate
  corrections. Other reads respect Build as-of; retrospective values are for
  review, labels or operator-authorized valuation only. These diagnostics do
  not authorize worker access. Keep IDs, dates and evidence operator-side.
* Optional `--reported-version <version_id>` in a **stock review** of action
  terms independently checks a different-source [actions snapshot](init-packs.md)
  for a matching active listing (symbol, listing date, exchange, type and
  board), ex date and exact per-share `dividend`. A missing,
  late or conflicting comparison blocks that result. Reported values alone
  cannot establish implementation, payment, PIT or history.

## Arithmetic and limits

Let P and C be prior and current raw closes. D is gross `cash` per old
share or unit, not per ten. R is independently declared `reference_cash`
for the ex-reference adjustment; differential distributions may make R
different from D. Both are in `CNY/share` or `CNY/unit`. For stocks the
unit multiplier M = 1 + `bonus` + `transfer` (ratios per original share;
`conversion` = 1). For funds M = `conversion` (positive new units per old
unit; bonus and transfer zero). Use all terms explicitly; no implied zeros.

* Raw: C/P − 1. `--separate-cash` discloses D, not a payment or entitlement.
* PIT and retrospective: C/A − 1 where A = (P − R)/M rounded half up to
  0.01 for stocks or 0.001 for funds. These are local ex-reference
  adjustments at the stated cutoff, not vendor qfq/hfq chains.
* Gross total return: (C × M + D)/P − 1. The rounded reference does **not**
  replace D. Cash shown in `terms` is explanatory, not another credit.
* All event-based results require agreement with the reported reference at
  the declared tick. Exit 0 means this query completed. Exit 3 returns a
  gap reason with null return, not zero. Check the prior session, effective
  notice, publication, quote convention and receipt before retrying. Exit 2
  includes bad evidence, selection or purpose. No silent basis switch.

This reuses daily selection, immutable storage, signal clocks, package
checks and Decimal. No new dependency. A reported snapshot lacks notice
status and verified terms. Existing account engines do not answer this
per-day operator comparison. No account engine or global factor series is
added. Inspect unverified fields with:

```bash
prajna-data diagnose --fields pit_adjusted_close bonus_transfer_history \
  etf_dividend_history etf_conversion_history total_return_history rights_issue
```

No assertion of uninterrupted adjustment, distribution or conversion
history, payment timing, tax lots, rights settlement or fractional shares.

## Separate source checks (not fixture data)

* [Kweichow Moutai, 2025-053](https://static.cninfo.com.cn/finalpage/2025-12-11/1224867074.PDF#page=1):
  after the [proposal](https://static.cninfo.com.cn/finalpage/2025-11-06/1224789659.PDF#page=1),
  implementation specifies 23.957 CNY gross per share, record Dec 18,
  ex/payment Dec 19, 2025. A local cross-check of the single event matched
  the normalized Sina and Eastmoney cash amounts and BaoStock factor date.
  This is not evidence of factor completeness, price availability or receipt.
* Separate local Sina fund-distribution probes for 513300 and 518880
  returned zero records. [Hua An’s conversion notice](https://www.huaan.com.cn/news/2013-07-25/175115_1.shtml)
  nevertheless confirms 0.37761358 new units per old unit on July 24, 2013
  for 518880. That pre-listing event must not be inserted in a later trading
  interval. 513300 event history remains unverified. No vendor re-fetch or
  real account test is implied.
