# Trend, breakout and downside risk (#254)

Compare three [built-in expressions](factor-expression.md) on the same
**synthetic** raw close series. Use an empty private workspace without
external root overrides. This preview does not open a market Build, run
Validation or qualify a strategy.

```sh
ws=$(mktemp -d)
sample='{"scope":"synthetic","sessions":["2026-01-05","2026-01-06","2026-01-07","2026-01-08","2026-01-09"],"fields":{"close":[10,8,12,12,9]}}'
for name in trend breakout downside_risk; do
    prajna-factor expression --workspace "$ws" --scope builtin --factor "$name" \
        --parameters '{"days":2}' --sample "$sample"
done
prajna-factor expression --workspace "$ws" --scope builtin --factor breakout \
    --parameters '{"days":0}'    # blocked, exit 2
```

The positive integer `days` (N) defaults to 20. Count sessions on the supplied
axis, including gaps. History below includes today (t). For ETFs prefix each
name with `etf_` and supply `etf_close` in CNY/unit instead of `close` in
CNY/share. Each declaration takes exactly one field. No dividend adjustment,
benchmark or annualization is implied.

| Name (family) | Definition at close t | Required closes | Rows for the example |
| --- | --- | --- | --- |
| `trend` (trend) | Today's close / arithmetic mean of closes t−N+1 through t, minus 1 | N | null, −1/9, 1/5, 0, −1/7 |
| `breakout` (breakout) | Today's close **strictly exceeds** the highest close from t−N through t−1 | N+1 | null, null, true, false, false |
| `downside_risk` (risk) | Root mean square of min(r, 0) over N daily simple returns ending at t | N+1 | null, null, 0.14142136, 0, 0.17677670 |

For the first risk value, returns are −20% and +50%. Positive returns
contribute zero but still count: √((0.2² + 0²) / 2). This is deviation
from a zero target, not dispersion around the average loss. Trend and risk
are ratios; breakout is a flag, not an order or a crossing event.

Constant nonzero prices give zero trend, no breakout and zero downside
risk after `warmup`. A flat window uses the price itself as its exact mean
to avoid rounding noise. A zero mean or prior close used as a divisor
gives `zero_denominator`, never zero risk. A fall from a positive close to
zero is a −100% simple return. A tie at zero is not a breakout. Missing
closes remain null with `missing_input:FIELD` throughout every affected
window after warmup. A masked quote instead retains its `quote_status`
reason (for example, `suspended`), even when a carried price is present.
No gap is skipped or filled. As a negative example,
replace 8 by null above: the fourth trend is valid, but the fourth
breakout and risk still require the missing second close.

No new packages. The shared planner handles dates, window inference,
types, missing reasons and repeated subexpressions. Existing population
standard deviation centers its input, so it cannot measure deviation
from zero. The additional general `rolling_rms` uses Python's `math.hypot`
on scaled inputs and `math.sqrt` to avoid overflow in squared sums.
Reproduce offline with
`pytest -q tests/test_v2_factor_trend.py tests/test_v2_factor_expression.py tests/test_v2_factor_registry.py`.

## Same clock, different recovery

Run the [six ETF commands](factor-returns.md#compare-all-six-etf-windows-on-one-clock).
With `days=2`, trend needs two consecutive observed closes. Breakout and
downside risk need three. Reasons below mean a null value.

| January session | Trend | Breakout | Downside risk |
| --- | --- | --- | --- |
| 12 | suspended | suspended | suspended |
| 13 | −1/3 | suspended | suspended |
| 14 | 1/3 | false (tie) | √(1/8) |
| 16 | 0 | false | 0 |
| 20 | stale | stale | stale |
| 21 | −1/5 | stale | stale |
| 22 | 1/3 | true | √(1/18) |

On January 22, 8 clears the prior high of 6, but the window still contains
the loss from 6 to 4. The rebound to 8 contributes zero to downside risk;
both returns count. Changing only the two carried marks to 999 and 0
must leave every row unchanged, including reasons. Check all six series
with `pytest -q tests/test_v2_factor_etf_windows.py`.
