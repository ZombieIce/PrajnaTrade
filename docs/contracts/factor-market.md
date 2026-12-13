# Daily volatility, volume and ordered pairs (#255)

These commands run **synthetic previews** on a trusted host from the checkout.
They do not open a Build, validate the provenance of numbers, select a pool,
run a study, authorize a decision or consume Validation. Use the installed
console command and a fresh private workspace without root overrides.

```sh
prajna-factor coverage
ws=$(mktemp -d)
preview() {
    prajna-factor expression --workspace "$ws" --scope builtin --factor "$1" \
        --parameters "$2" --sample "$3"
}
dates='["2026-01-05","2026-01-06","2026-01-07"]'
preview volatility '{"days":2}' \
    '{"scope":"synthetic","sessions":'"$dates"',"fields":{"close":[8,12,9]}}'
preview etf_price_volume '{"days":2}' \
    '{"scope":"synthetic","sessions":'"$dates"',"fields":{"etf_close":[8,12,9],"etf_volume":[99,3,1]}}'
pair=$(cat examples/factor-spread-synthetic.json)
preview etf_stock_spread '{"lag_days":1}' "$pair"
preview etf_stock_spread '{"lag_days":0}' "$pair"
preview etf_stock_spread '{"lag_days":-1}' "$pair"  # blocked, exit 2
prajna-factor align --mode union --operator cs_rank \
    --sample "$(cat examples/factor-alignment-synthetic.json)"
```

## Price and volume

Use [single-asset inputs](factor-expression.md). Raw close P is in CNY/share
and volume V in shares. For ETFs prefix **both** the factor and the fields
with `etf_`: CNY/unit and units. Supply actual quantities, not lots, CNY
turnover or carried marks. These synthetic fixtures assume valid magnitudes
and no corporate action adjustment. Include nulls for unavailable inputs and
use `quote_status` to mask non-observations. Both outputs are ratios, not
annualized percentages.

For positive integer `days` N (default 20), use the N one-session simple
returns r(t) = P(t)/P(t−1) − 1 ending today. This requires N+1 sessions.

* `volatility`: population standard deviation about the window mean.
  The two returns above are +0.5 and −0.25. The last result is 0.375.
* `price_volume`: Σ(r(t) × V(t)) / ΣV(t) on those same N dates. The
  initial price's date has no weight: (3 × 0.5 − 1 × 0.25) / 4 = 0.3125.
  A zero denominator gives null, not a zero return. Even a zero-weight
  date must have a known return. Missing inputs are never skipped.

## Timed pair

Use the [timed fixture](../../examples/factor-spread-synthetic.json) with
the [alignment](factor-alignment.md) clock and exactly two distinct ordered
assets. Pick the matching built-in: `etf_stock_spread`, `stock_etf_spread`,
`etf_etf_spread` or `stock_stock_spread`. The left and right catalog
fields must match that order. The `pair_id` binds the ordered asset IDs
and fields, not data or authorization. The definition and lag belong to
the separate resolution and calculation ID. Inspect `assets` and each row's
`cells` in left/right order for actual units and timestamps.

`return_spread` is a closed Pair operator, **not** a general Asset function.
At clock t it reports r(left, t) − r(right, t−L). The nonnegative integer
`lag_days` L defaults to 1. History is L+2 sessions. Each leg converts
its raw close to a ratio **before** subtraction. This differs from the
raw same-unit difference in `align --shape Pair`. No as-of carry, mixed
price basis, label or future fill. Each day's observation must already
be available that day. Keep all decision dates, even when both observations
are missing (`align_sample(..., mode="union", keep_empty=True)`). Omit
suspended or stale marks from observations. Gaps do not shorten the lag.
An unused right quote at t need not be present when L>0.

* L=1: null, null, −0.5, 1.2. January 7 uses January 6 on the right:
  −0.25 − 0.25. January 8 uses January 7: 1 − (−0.2).
* L=0: null, 0.25, −0.05, null. No right close on January 8.
  Negative lag, duplicate identities and wrong field order are blocked.

## Coverage inventory

`prajna-factor coverage` reports **nine families**, not nine independent
alphas: [returns, momentum, reversal](factor-returns.md);
[trend, breakout, risk](factor-trend.md); volatility, price_volume and
cross_asset. Stock and ETF variants are not new families. The 40 supported
operations span **three** interfaces, not 40 arbitrary composable calls.
The inventory excludes aliases, input nodes, alignment modes and shape
demonstrations.

| Interface | Count | Operation IDs |
| --- | ---: | --- |
| Asset arithmetic | 13 | pos, neg, abs, add, sub, mul, div, minimum, maximum, sign, sqrt, log, exp |
| Asset comparisons and logic | 10 | gt, ge, lt, le, eq, ne, and, or, not, where |
| Asset history | 12 | lag, rolling_mean, rolling_std, rolling_sum, rolling_min, rolling_max, rolling_rms, rolling_median, rolling_mad, rolling_range, rolling_rank, rolling_zscore |
| Asset finite decay | 2 | decay_linear, decay_exponential |
| Exact cross-section | 2 | cs_rank, cs_zscore |
| Ordered Pair | 1 | return_spread |

For the 37 Asset operations see [grammar and units](factor-expression.md).
`align --mode union --operator cs_rank|cs_zscore` requires decision timing,
Asset output and one common catalog field. For each date all supplied
observations must be present and have the same basis. Otherwise **every**
asset gets a null with a reason. This is a synthetic cross-section, not
historical pool membership. The command above reports [1, 0.5] in input
order on January 6 and nulls elsewhere, including the all-missing last
day. Rank uses ascending one-based average ties divided by count; z-score
uses the population standard deviation (constant sample: null).

No new dependencies. Python math and statistics provide the scalar and
window primitives. Existing operators and alignment supply typed arithmetic
and visibility checks. Ordinary price subtraction cannot compare shares
with ETF units, and dropping empty dates changes lag: the small Pair
adapter preserves both identities and the complete clock. Explicit
cross-sectional rules keep the reference set intact. These bounded
examples are not the bulk research engine. Reproduce offline:
`pytest -q tests/test_v2_factor_*.py`.
