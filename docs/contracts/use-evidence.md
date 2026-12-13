# F9: grade one use, not an entire source (#245)

These are **operator diagnostics**, not access credentials or Validation.
Use a private workspace. Run only on evidence you are authorized to inspect.
The commands verify their usual inputs; there is no CLI for supplying a grade,
a claimed coverage percentage or a precomputed report. Keep all output private.
No research worker receives additional files, clocks or privileges.

## Reproduce with invented records

Use the [historical directory](historical-directory.md) example to import
`directory-synthetic.json`. Set `ws` to that workspace and use the
[dated selection Build](universe.md#dated-selection-241) including the four
symbols and `st suspended delisting_period close`. Set `build` to its ID.
After each create/bind, substitute the returned version and cycle IDs.
For a strategy-bound grant, repeat its exact `--for-strategy ID` on assess.

```sh
prajna-universe create --workspace "$ws" --universe veto \
  --selection '{"market":"cn_main_board_filtered","exclude":["st","suspended"],"min_listing_days":0}'
prajna-universe bind --workspace "$ws" --universe veto --version "$version" --build "$build" --name veto
prajna-universe assess --workspace "$ws" --name veto --cycle "$cycle" --date 2024-04-30 --coverage declared

prajna-universe create --workspace "$ws" --universe rank \
  --selection '{"market":"cn_main_board"}' \
  --pipeline '{"stages":[{"id":"small","from":"base","field":"close","order":"asc","take":1}]}'
prajna-universe bind --workspace "$ws" --universe rank --version "$version" --build "$build" --name rank
for scope in declared full_market; do
  prajna-universe assess --workspace "$ws" --name rank --cycle "$cycle" --date 2024-04-30 --coverage "$scope"
done
```

* **L1, verified for the stated use:** the first selection is empty. 600083
  lacks ST status, but suspension alone excludes it. The finding preserves
  the missing flag and the decisive veto. This is a membership result, not
  evidence of trading, valuation or market completeness.
* **L2, bounded reconstruction:** in the second selection 600083 lacks a
  timely close; it could displace 000004. For a single rank of a known
  reference with k missing inputs, the best possible new positions for the
  missing names are 1 through k. At most min(k, take) can enter the top set.
  Only observed ranks greater than take minus k and no greater than take
  could be displaced. This bounds the membership difference only, not the
  missing prices, a portfolio loss or a multistage ranking.
* **L3, exploration only:** the same rank cannot bound the effect of an
  unknown full-market denominator. Even a complete declared shard cannot
  establish that denominator. An unconfirmed identity is counted without
  naming it. Imported intervals, unaudited share events and unresolved
  upstream filters do not acquire strict evidence from import or sorting.
  The frozen pipeline's missing policy still applies: a stopped computation
  supplies no rank. No coverage threshold is inferred from the example.
  Try May 7: the protected session is refused, without an assessment.

For [indicators](indicators.md), append `--assess-use decision` or
`--assess-use forward` and choose the actual formulas with `--fields`.
Each security/formula has its own dependencies. PE depends on a raw close,
total shares and attributable earnings. Margin does not need prices or
shares. The supplied unaudited filing leaves revision coverage open. The
synthetic regression adds an independent revision audit through the cutoff:
the reconstructed 600083 margin on April 29 at 16:00 is then L1 for a
historical decision, while PE still has unverified share-event coverage.
Forward use additionally checks receipts for the selected filing, share
events and close as applicable. Unknown is L3, one second late is L4.
Archival collection cannot establish an original quote's receipt.
A zero denominator is known invalid, not a missing estimate. A known
zero total invalidates PE, PS and PB, not an independent margin. Positive
circulating shares against that zero also invalidate the circulating cap;
the raw counts remain diagnostic evidence. No current
trading readiness follows.

For [one action interval](daily-actions.md), keep the original `--purpose`
and append `--assess-use` with the same use. A reference check or cash
agreement alone cannot verify a complete revision history. A missing
required valuation remains unavailable. The only cross-use diagnostic is
testing a non-decision extract for decision use, e.g.
`--basis retrospective --purpose review --assess-use decision`. This gives
**L4, diagnosis only** without returning the value. It does not grant
access to review, valuation or label data. Asking for retrospective prices
directly as a decision input remains an error.

An explicit listing or issuer mismatch invalidates just the requested
join (L4): the filing-dependent formula, or the action review with that
reported version. An absent identity is unresolved (L3). Do not transfer
that finding to a market cap independent of filings, another issuer or an independent review
that did not request the conflicting source.

## Read the result

Exit 0 / completed means the **assessment** ran, including L3 and L4.
Inspect `evidence_level`, `use_limit`, `affected_dates`, `affected_symbols`
and `affected_decisions`. Within `assessments`, `available` means a source
result exists, not that its dependencies are usable. Read the findings for
each dated use. Worst impact wins; unknown cannot override known invalidity.
Keep the policy version, coverage, cutoff, source evidence digest and exact
invocation with the private evidence. The digest identifies the checked
source result, not the authorization or the requested purpose. Unassessed
exports are unchanged. No account or formal eligibility, no provider health
claim, no licensed Group B sample or human acceptance.

No new dependency. The existing calendar, dated grants, indicator and action
readers own point-in-time selection and arithmetic. Their readiness flags do
not quantify decision changes, so a shared impact reducer and a rank bound
are added here. Offline regression:

```sh
scripts/test.sh tests/test_v2_universe.py tests/test_v2_indicators.py tests/test_v2_daily_actions.py -q
```
