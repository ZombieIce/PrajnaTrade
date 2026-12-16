# Public indicator formulas (#239)

Run `prajna-data indicators` as the private **operator**. “Public” means a
shared derived definition, not permission to publish a dataset or to send
prices, archive IDs, filenames or reports to Discovery. No strategy, network,
research cycle, Validation use or account is required.

## Offline check

From the checkout use [directory](historical-directory.md) to initialize
an isolated workspace and set `ws` and `v`. These are **invented** fixtures,
including the listings, notices and prices. In particular this synthetic
600083 example does **not** describe the real 2024-04-30 announcement.

```sh
for d in 2024-04-29 2024-04-30; do
  prajna-data indicators --workspace "$ws" --version "$v" \
    --file examples/capital-synthetic.json \
    --sha256 b1acc959afabcd0375c2cdeaaf0d95dea3857750988ae869d4fd50785069f633 \
    --filings examples/indicators-filings-synthetic.json \
    --filings-sha256 ed9533bfa426dd58831bd09f6d14ac72dfcd676468176fad173a9105fcff04e1 \
    --period 2023-12-31 --date "$d" --as-of "${d}T16:00:00+08:00"
done
```

- On April 29, 600083 has total cap 200,020 CNY, circulating A cap
  160,000, PE −20 (loss), PB 2, PS 4, margin 0.1. Its exact 15:45
  announcement would not be available at 15:31. On April 30 its missing
  close blocks the multiples but not the margin.
- 000004 has no visible annual filing on April 29. On April 30 the reported
  close yields PS 2.5. PE is null (zero earnings), PB is null (missing
  equity). The suspension placeholder does not imply tradability.
- Append `--fields total_market_cap pe_annual` to narrow the formulas, not
  the input audit trail. Omit all filing options to inspect caps alone.
  Try `--delay-sessions 1` to defer the filing by one more exchange session.

## Independent filing input

`--filings` is for an independently authorized external packet only. It
cannot reuse an archived original as a decision source. In this data
root, an exact digest matching an original, a prepared filing approval
or a published filing receipt is restricted to typed review. This also
blocks an earlier external file with those bytes, even after loss of
the original; a preview alone does not. Distinct independent files retain
the existing formulas. No cross-root or modified-copy tracking is implied.

The fallback check streams this root’s pack receipts (linear in receipt
bytes, ≤32 MiB each). Corrupt or unreadable inventory blocks the check.
Inspect storage, resume pending plans or restore exact evidence, then
review with `diagnose --filing-version <id> --purpose review`.

## Trace a value

Start at `symbols[code].indicators[name]`. Read `value`, `status`, `reason`,
and for divisions `denominator_value` and `flags`. Look up `definitions[name]`
for units and dependencies. `cn-indicators-v1` uses exact CNY/share × shares,
then Decimal division at 50 significant digits, ties to even. Ratios are
fractions, not percentages. Keep the signed raw items, including zero.
A negative denominator produces a signed quotient and a warning, not a
statement of cheapness. A zero denominator produces null.

| Formula | Definition |
| --- | --- |
| total_market_cap | Unadjusted A close × known effective **total** shares |
| circulating_a_market_cap | Same close × circulating A shares only |
| pe_annual | Total cap / consolidated annual earnings attributable to parent shareholders |
| ps_annual | Total cap / consolidated annual operating revenue |
| pb_period | Total cap / equity attributable to parent shareholders at the exact period end |
| net_margin_ytd | Consolidated YTD net profit (including minority interests) / YTD operating revenue |
| free_float_market_cap, pe_ttm | RESERVED: unverified free float and trailing periods, respectively |

- [Capital](capital.md) supplies price version, basis, source and clocks,
  event digest, collection, effective dates, selected notices and revisions.
  Inspect raw `events` and `reasons` separately. A circulating count above
  total is excluded from that formula only. Free float is not circulating A.
  Optional `--reported-version` stays in `review_only`, never a fallback.
- Supply [ordinary filings](financials.md) using the new
  [matching example](../../examples/indicators-filings-synthetic.json)
  and independently pinned bytes. `filings` names the source, digest,
  collection, requested period, company and flow. `symbols[code].filing`
  records the applicable version history, availability, evidence tier and
  statement items. Only consolidated, exact-period, public versions qualify.
  No parent substitution, older item splicing, quarter annualization or
  implied TTM. A later archive does not prove historical receipt. The
  separate `diagnose` names `pe`, `ps`, `pb` are raw retrospective ratios,
  not aliases. No research factors are computed.
- Match stock code, exchange and listing. Conflicting exchange calendars
  on overlapping dates through cutoff block that exchange's filing join.
  A stale packet, missing field, unknown original or incomplete coverage
  never silently selects an alternative. Only a declared reconstruction,
  flagged `revision_coverage_unverified`, is possible without an audit.
  READY means arithmetic inputs exist, not F9, market or revision coverage.
  No full-history, forward or formal eligibility is claimed.
- Exit 0 means inspected. Invalid file, license declaration, units, schema,
  digest, data-kind mismatch or incompatible options fail the request
  (exit 2). Use licensed private copies outside managed assets, up to 32 MiB
  per event/filing file; verify rights separately.

## Independent reference and limits

[600519 issuer FY2023 report](https://static.cninfo.com.cn/finalpage/2024-04-03/1219506510.PDF),
PDF pp. 61, 63–64: check equity less minority interest, net profit less
minority profit and total revenue less interest against the three denominator
rows. The direct statement ratio of net profit to operating revenue is
approximately 0.5248803852. These issuer checks cover field meaning, **not**
a real price/share join, vendor or revision audit. No private dataset or
manual acceptance included.

Offline regression: `scripts/test.sh tests/test_v2_indicators.py tests/test_v2_capital.py tests/test_v2_financials.py -q`.
No dependency added. Existing capital and filing readers own timing, units,
pinning and version selection. The small join is necessary because neither
raw source alone binds an issuer, period, share class and price cutoff to a
specific derived formula.
