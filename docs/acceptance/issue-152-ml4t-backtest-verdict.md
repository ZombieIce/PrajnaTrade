# ML4T Backtest Adoption Verdict Report — #152

**Scope: synthetic only. Verdict: retain PrajnaTrade as the A-share Formal
Validation authority.** `ml4t-backtest` remains available for Discovery. This
audit neither changes nor approves switching Shadow authority (#154).

## What ran

The audit ran upstream [`ml4t-backtest==0.2.2`](https://pypi.org/project/ml4t-backtest/0.2.2/)
([release source `7c9b04f`](https://github.com/ml4t/backtest/tree/7c9b04fe1b256042b4fa04f1c791d088cc563609)).
The runner checked all **114** package Python files against the installed
wheel's SHA-256 `RECORD` before and after the audit. The digest of the
sorted source-hash map was
`f69ffcc4d97b32c0c3956bfeb246a7ce5365be7ce54a435f6310d8ecfa6efc05`.
Neither upstream package source nor the PrajnaTrade V1 runtime or workflow
was changed.

The V1 side calls `run_partition_strategy` or reads public Discovery
receipts from the named frozen fixture tests, which still run their original
assertions. The ML4T side uses public `DataFeed`, `Engine.run()`,
`TargetWeightExecutor`, broker order snapshots and result ledgers. Synthetic
sessions are kept in fixture order on a Shanghai clock; no exchange calendar
repairs the deliberately artificial dates. A close decision submits for the
next bar's open. Lot rounding is enabled only on the A-share lot cases.
Amounts are translated to targets using the signal close, never V1 fills or
next-open prices. No V1 suspension, monthly decision, tax, or allocation
rules are emulated on the ML4T side.

The comparison preserves event order, dates, statuses, share/lot quantities
and tax-lot identities exactly. Cash, marks, fees, receivables, tax amounts
and NAV allow an absolute **0.01 CNY** difference; weights, tax rates and
returns allow **1e-6**. The report distinguishes unsupported observations
(`{"unavailable":true}`) from an observed null, empty list, or zero. Counts
are field mismatches, not independent engine defects. The order comparison
pairs the V1 lot-order receipts with native broker submissions by sequence,
including pending and rejected orders with no fill. Fractional V1 receipts
provide ordered basket attempts but not an ordered per-leg submission tape;
native legs in those baskets are reported against unavailable V1 evidence,
not inferred from fills. An order still pending at settlement is also
distinguished from its later terminal status.

The late-data probes compare dates with observed V1 signals and native
broker submissions and the outcomes of orders originating in each scheduled
cycle. A submission can settle after rollover; it does not become an
unsubmitted signal. Unobservable native deferral metadata is reported
separately. The corporate-action probes compare exported native entitlements
to V1 book entries or legacy receivables. ML4T's `entitlement_at` drives the
effective posting, not a separate record-close eligibility capture; setting
it to the record date would move the posting ahead of the ex-date. The
report records the unsupported record-date and withholding inputs separately
from unobservable record-close, acquisition-lot, and withholding outputs.
It preserves the original and corrected per-share terms normalized from the
captured facts. The disposal probe uses the original native action so it
can measure subsequent withholding; the unsupported post-payment revision
is reported, not backdated or synthesized as a native forward event.
A feed with missing corporate terms that the engine rejects is reported as rejected; its
price-only diagnostic execution does not count as an action-enabled result.

## Results: five smoke branches and four golden branches

**23 case rows; 700 mismatched field observations.** The runner reproduces
all existing cases; the previous write-up undercounted them as 22. The
daily rebalance matches on fills and accounts, and the fully evidenced
cash-dividend control also matches on the reconciled entitlement. Neither
establishes strict order parity without a V1 per-leg submission tape.

| Branch | Fields | Date and observation | PrajnaTrade | Pinned ML4T |
|---|---:|---|---|---|
| Smoke: normal daily `cn_etf` rebalance | 4 | 2024-02-02 end of final rebalance | CNY 6,000 cash; 100 × 511260 and 300 × 518880; NAV 10,000 | Same, with four ordered fills over the run |
| Smoke: evidenced partial-halt open, ADR 0002 | 82 | 2024-01-03 resumed 511260 buy; whole basket | Open 10; 1,999.0004997501248 shares; 5 fills; price archive and resumption evidence | Open 10; 2,000 shares; 4 fills; native price execution does not attest notice provenance. Same shortfall in the normal-open fee control |
| Smoke: suspension versus data gap, ADR 0003 | 25 | 2024-01-06 held 511260 | Confirmed suspension NAV 1,000; unknown status NAV null (`unknown_trading_status`) | NAV 1,000 in both; 511260 stale mark in both and absent from both price callbacks |
| Smoke: `actual-open-lot-v1` | 38 | 2024-02-01 sale funds two buys with fees/slippage | 500 shares of each buy; cash 1,967.99 | 1,000 and 196 shares; cash 4.06804. The second fill breaks the 100-share lot despite native lot-rounded targets |
| Smoke: ex-date/pay-date cash dividend | 124 | 2024-02-01/02 declared terms; 2099 stock revision control | 20 receivable on ex-date, then cash 20; revised stock claim can wait for pay-date evidence | Declared terms match; missing pay date rejects action initialization instead of keeping a pending claim |
| Golden: halt/cash-shortfall partial basket | 104 | 2024-02-01 unfilled sell; 2024-02-05 zero-trade completion | No proceeds/no buy on halt; no resend; genuine zero-trade moves anchor to 2024-02-02 | Halt-day sale does not fund a buy, but pending 511260 sell fills on 2024-02-02 resumption; no corresponding anchor or zero-trade basket status |
| Golden: late after-close and month rollover | 115 | 2024-01-31 earlier order; February recovery / March expiry | Prior 200-share fill survives the pause; the deferred 02-02 signal completes with zero trade; March expires unsubmitted (`not_executed`) | Prior fill also settles, but new orders are submitted on the late 01-31 callback. No 02-02 submission; 02-05 orders are separate. The rollover probe submits 03-01 and fills 200 shares 03-04 |
| Golden: action during suspension and resumption | 111 | 2024-01-06 to 01-09; ambiguous split/dividend control | Evidenced cash case: mark 9.80, receivable 20, pay once on 01-08, then cash 20/NAV 970 on resumption. Ambiguous case: NAV null, 100 shares, no posting | Evidenced monetary legs match, without V1 authorization flags; declared pre/post terms also match the sequenced controls. When forced to supply the native pre-event basis for unspecified sequence, it applies the event: NAV 1,000, 200 shares, receivable 20 on 01-06 |
| Golden: disposal withholding per tax lot | 97 | 2099-02-13/14, 600001 | Core lot 3 days: 20%, tax 40, cash/NAV 2,260/3,760. Swing lot 43 days: 10%, tax 20, cash/NAV 3,140/3,640 | No corresponding tax-lot/withholding entries; cash/NAV 2,300/3,800 and 3,200/3,700. The exported 200-share claim matches quantity and ex/pay dates; CNY 400 vs V1's final corrected CNY 500 |

The suspension control checks that the carried close was not injected into
native execution or price history. The frozen V1 warmup acceptance test
independently checks observation isolation, and the original cutoff tests
check V1 Discovery/Formal Validation/Shadow parity and the late-data case.
These results describe the tested public daily-bar configuration, not a
proof that all possible ML4T configurations lack each missing mechanism.

## Reproduce the full mismatch table

From this worktree root with Python 3.12 and `uv`:

```bash
audit="$HOME/PrajnaTrade-audits/issue-152-run-1"
mkdir -p "$audit"
unset GIT_CEILING_DIRECTORIES
if git -C "$audit" rev-parse --absolute-git-dir >/dev/null 2>&1; then
  echo "Choose an audit directory outside all Git checkouts" >&2
  exit 1
fi
uv venv --python 3.12 "$audit/venv"
uv pip install --python "$audit/venv/bin/python" -e '.[test]' ml4t-backtest==0.2.2
PYTHONPATH=tests "$audit/venv/bin/python" -m scripts.ml4t_audit \
  --scratch "$audit/fixtures" --output "$audit/evidence.json"
jq -c '.cases[] |
  ({branch, case, scope} + (if has("data_kind") then {data_kind} else {} end)) as $provenance |
  .mismatches[] | $provenance + .' "$audit/evidence.json"
```

Use a fresh `--scratch` directory outside all Git checkouts each run. The
V1 snapshot-store guard remains active. `--require-parity`
makes a completed non-adoption result exit 1. The default exits 0 on a
completed audit and records the verdict, package integrity, raw fixture
inputs, both daily ledgers, all fills/orders, status and tax events, and
every exact mismatch row. No provider, real orders, or network is used by
the audit after dependency installation.
