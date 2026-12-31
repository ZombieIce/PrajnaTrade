# Three-ETF migration baseline (#221, #218 group A)

**Synthetic, historical replay only.** The reference implementation is #217
(`4d9a6f3`). This is a comparison target, not a verified exchange calendar,
a real ETF result, forward performance or human sign-off. The independent
[expected accounts](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/fixtures/issue221-synthetic.json) contain
no mutable IDs, workspace paths or clock times.

## Reproduce offline

Run from the checkout with Python 3.12, cached locked test dependencies and
a macOS host that allows loopback and native worker isolation:

```sh
uv sync --offline --frozen --python 3.12 --extra test
PYTHON=.venv/bin/python scripts/test.sh -q tests/test_v2_etf_baseline.py
```

The [two cases](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/tests/test_v2_etf_baseline.py) create separate temporary
workspaces. They reuse the [threshold example](../../examples/threshold/README.md),
the Tencent/Sina-format loopback source, and the public commands behind
definition, `prajna-data sync` and `discover`. The second case also exercises
`prajna-validation freeze/run/admit/history/report` with a synthetic operator
and `prajna-shadow update/report --mode replay`. No private market data,
real Validation allowance, external source or account is needed. A skip or
an unavailable sandbox is **not** a pass. Do not disable worker isolation.

## Hand-check the reference

Both examples use 511260 / 513300 / 518880, in that order. Price is 10
unless specified; adjustment is identity, initial cash 30,000, costs and
slippage explicitly zero, trading unit 100. Dates are synthetic weekdays in
2026, Asia/Shanghai. Order rows show signal date, execution date, completion
flag, resulting holdings and cash.

1. **Monthly benchmark vs threshold.** Oct 29–Nov 25, 20 observations.
   Oct 29 close targets equal weights; Oct 30 buys 1,000 each. Nov 2 is
   the first November session. The first ETF closes at 10.50, exactly 5%
   above its anchor, so only the benchmark rebalances. Nov 3 opens at
   12 / 10 / 9: equity 31,000, target 10,333⅓ each. Rounding down leaves
   800 / 1,000 / 1,100 and 1,500 cash. At 10 each the benchmark ends at
   30,500, the unchanged candidate at 30,000.
2. **Cold accounts and recovery.** Freeze the November-only 21-day cycle
   (14 Discovery, 7 Validation). Both validation accounts stay at 30,000.
   Check the single use, receipt, frozen candidate and cycle against the
   admitted release. Shadow starts empty. Reveal Dec 1–3, then Dec 4–11,
   then repeat the update. Both accounts buy 1,000 each on Dec 1 from
   the Nov 30 signal; no second benchmark order in the construction month.
   The first ETF closes at 10.50, 11 and 12 on Dec 2, 3 and 4 respectively.
   Only Dec 3 triggers. On Dec 4 the second ETF has no bar: the first
   sells 200, cash becomes 2,400 and **all three Dec 1 anchors remain**.
   On Dec 7 the third ETF opens at 10.20 but closes at 10. Retargeting
   restores 1,000 each, leaves 400 cash and resets all three anchors to
   that opening, not the close. Nine replay rows end at 30,400 vs 30,000.
   A duplicate update must not advance the ledger or change its digest.

## Migration check

Run the same cases before and after changing the ingress or report format.
Adapt only the test drivers for renamed entry points and calendar inputs;
keep the hand-calculated orders, NAV and anchor checks. Compare IDs **within**
a run, never across independent admissions. Record both SHAs and any
differences, distinguishing intentional calendar/eligibility changes from
accounting drift. Do not retain the old date-axis engine to run the test or
rewrite historical receipts. For the surrounding regression checks see
[the #196 map](issue-196-synthetic.md), especially rows 3, 5–7 and 10.
