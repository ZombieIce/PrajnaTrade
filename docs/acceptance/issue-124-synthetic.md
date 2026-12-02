# #124: two-stock synthetic acceptance

- **Engineering acceptance — verified offline.** The public CLI seals a synthetic
  snapshot, freezes the Campaign, runs Discovery and controlled formal Validation,
  records human approval, and tracks a separately opened Shadow account.
- **Qualified candidate — synthetic fixture only.** The toy plugin passed the
  frozen synthetic round and was manually approved for simulated tracking. No
  real strategy or market candidate was evaluated; the fixture says nothing
  about investment performance.
- **Operator-local real-data end-to-end validation — not run.** Before any
  real-data evaluation, the operator must obtain and reconcile coverage,
  point-in-time filings, prices, trading rules and opening evidence locally.
  No such data, account or result is part of this acceptance.

## Worked ledger

The same six-session sequence is dated separately in each phase, with the
same economic inputs and CNY 12,000 opening cash. The two synthetic securities
trade at CNY 10 and CNY 5, in lots of 100, with a 10 bps fee.

| Session | Settlement or event | Cash | Receivable | NAV |
|---|---|---:|---:|---:|
| 1 | No opening order; place two buys for next open | 12,000 | 0 | 12,000 |
| 2 | Buy 900 core shares; upper limit blocks the second stock | 2,991 | 0 | 11,991 |
| 3 | Buy 100 swing shares; record entitlement on all 1,000 shares | 1,990 | 0 | 11,990 |
| 4 | Lower limit blocks the swing sale; ex-date books CNY 1/share | 1,990 | 1,000 | 12,990 |
| 5 | Retry 300-share swing sale, fill 100; buy 100 of the second stock; dividend pays | 3,468.50 | 0 | 12,968.50 |
| 6 | Hold; no order, payment or tax repeats | 3,468.50 | 0 | 12,968.50 |

Session 5 cash is `1,990 + (1,000 − 1) − (500 + 0.50) + (1,000 − 20)`.
The 20 tax attaches to the actual 100-share swing lot; tax on 900 held core
shares is pending. The plugin reduces its outstanding sale amount by the
actual CNY 1,000 fill, leaving CNY 2,000. The synthetic Dividend Baseline V1
stand-in buys 500 shares once, retains its CNY 500 dividend and ends at NAV
12,495. Both formal runs use the same frozen opening account, pool and policies.

The authorized history splits into 14 development and six trailing sessions.
Discovery uses the first development date for warmup and deliberately ends
with shares, an unfilled CNY 7,000 instruction and private progress still in
its account. Validation starts clean and scores every trailing session.
Shadow starts later under a separate opening-account identity and has no
pre-enablement ledger rows. The plugin checks the decision-date input window
and an after-cutoff announcement. The research entry point cannot open
trailing data, validate or approve; published status omits trusted curves
and order intents. Validation resumes after a trusted receipt write using
one allowance; Shadow retries around the same settlement's commit without
duplicating either the ledger or plugin progress.

Run `scripts/test.sh tests/test_issue124_stock_golden_cli.py -q` for the
subprocess golden. The frozen ETF compatibility suite is
`tests/test_legacy_etf_artifacts_cli.py`; set
`PRAJNATRADE_TEST_LEGACY_ETF_SRC` to the archived `src/` from each of
`2bd3dcf`, `bcf337f` and `c5c0517` to replay the existing receipts and ledgers.
