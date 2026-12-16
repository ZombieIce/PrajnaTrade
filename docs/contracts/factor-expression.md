# Expression v1: a causal synthetic preview (#249)

This grammar is for a **single synthetic Asset**, not a market query or a completed
factor study. Use a private temporary workspace and the installed console
command. Start from the repository root, with no external workspace overrides:

```sh
ws=$(mktemp -d)
factor() { action=$1; shift; prajna-factor "$action" --workspace "$ws" "$@"; }
factor expression --factor momentum --scope builtin --parameters '{"days":2}'
spec=$(cat examples/factor-expression-synthetic.json)
sample=$(cat examples/factor-sample-synthetic.json)
factor register --factor demo --definition "$spec"
factor expression --factor demo --sample "$sample"
bad=$(printf '%s' "$spec" | sed 's/lag(close, days)/lag(close, -1)/g')
factor register --factor invalid --definition "$bad"
factor expression --factor invalid   # blocked, exit 2
```

The first command plans three sessions including today. Without `--sample`
nothing runs. The [example](../../examples/factor-expression-synthetic.json)
compares today's close with the mean of the previous two closes, provided
`st` is false. In the [fixture](../../examples/factor-sample-synthetic.json)
the first two outputs are null (`warmup`), the third is 6 / 3 − 1 = 1,
and the fourth is 0 because the flag is set. A negative lag fails even
inside an unused branch. Registration alone is not a syntax check.

## Compose pinned factors (#249)

On the same temporary workspace, bind the registered `demo` by exact
version. Its two source fields become the complete input of the parent.
This uses the existing operator grammar, typed registry and in-memory
column evaluator, not a second engine or a persistent result cache.

```sh
pin=$(factor resolve --factor demo | python -c 'import json,sys; print(json.load(sys.stdin)["version"])')
combo=$(python -c 'import json,sys
d = json.loads(sys.argv[1])
d.update(formula="rolling_mean(demo, 2)", inputs={}, parameters={})
d["dependencies"]["upstream"] = {"demo": sys.argv[2]}
print(json.dumps(d))' "$spec" "$pin")
factor register --factor smooth --definition "$combo"
factor expression --factor smooth
factor expression --factor smooth --sample "$sample"
```

Expect four required sessions and values `null, null, null, 0.5`:
the source has `null, null, 1, 0`. A newer default does not replace the pin.
A missing or unavailable version blocks the new preview, as do unused
upstream bindings, mismatched declarations and illegal operations in any
reachable definition, even in unselected branches. A self-reference to a
different, older version is not a graph cycle. No implicit latest lookup.

- Each symbol maps to a [registry name or alias and exact version](factor-registry.md).
  Bind the defaults in each upstream declaration. Override parameters only
  on the requested root. Use the declaring strategy's scope on each edge;
  shared declarations cannot capture private substitutions.
- Composite `plan.upstream` records each owner, symbol, version, calculation
  ID and output node. `plan.inputs` is the exact union of declared fields,
  by catalog name, with identical types and units wherever repeated.
  Map the supplied columns by those names, not by order. The preview shares
  structurally identical typed operations on the same sample and axis;
  field names, bound values, windows and input nodes distinguish computations.
  Node identity follows canonical JSON: even for a `number` parameter,
  `1` and `1.0` are distinct because their arithmetic can differ.
  There is no reuse between calls or across data versions.
- Only synthetic raw close-time Asset inputs on one axis are supported.
  Formal first evaluation with an authorized cycle belongs to #321.
  For frozen v2 study replay on the trusted host, use
  `expression_preview(study["resolution"], sample, upstream=study["upstream"])`
  after `resume_study`; do not synthesize missing pins for legacy studies.

## Wire contract

- Select names, scope, explicit versions and parameters exactly as with
  [resolve](factor-registry.md). The result carries that full `resolution`.
  For a standalone pinned study use `expression_preview(study["resolution"], sample)`
  from `prajna_core.factor.expression` on the trusted host after
  `resume_study`. Only use registry resolutions, not custom plan JSON.
- `plan.nodes` is a topologically ordered array. Each unique operation has
  `op`, scalar `type`, `unit`, inclusive `history`, and, where applicable,
  zero-based operand indices `args`, bound `window`, `name` or `value`.
  `root` indexes the output. Equal subexpressions share one column.
  `plan.history` gives the minimum required sessions; an explicit declaration
  may overestimate but never underestimate it.
- Supply `scope: synthetic`, 1–4096 strictly increasing ISO
  `sessions` and `fields` containing every declared column, each the length
  of that axis. This is a complete **caller-supplied synthetic clock**,
  not a verified exchange calendar. Represent gaps with null, not carried
  valuations or deleted sessions. Only pass observations available at
  that session's close. This preview cannot verify external provenance.
- For [returns, momentum, reversal](factor-returns.md) and other expression
  previews, the only optional top-level key is `quote_status`: one of
  `observed`, `suspended`, `stale`, `missing` per session. Anything but
  observed masks that session's stock/ETF OHLC, volume, amount and stock
  turnover **before** lag or rolling calculation; the status is the null
  reason. No session is dropped. Reference prices and independent fields
  such as ST are not masked. A declared true `suspended` field also vetoes
  quotes; conflicting explicit statuses are blocked. Otherwise unflagged
  non-null quotes are assumed observed. The synthetic clock and flags are
  caller assertions; equal prices alone never prove a halt. This extension
  does not change the separate Python fixture contract.
- Only raw, close-time Asset declarations with
  `missing_with_reason` and `compute: {"expression":"1"}`
  are accepted. Input fields must permit decision use in the catalog.
  There is no cross-section, membership lookup, protected data, or trading
  eligibility here. No study, cache or research record is changed.

For the separate, closed built-in Pair operation and exact cross-sectional
previews, see [operator inventory](factor-market.md).

## Allowed grammar

Names refer only to fields, upstream bindings or scalar parameters; the latter two may
not shadow catalog fields. Use finite numeric and Boolean literals. No
attributes, indexing, arbitrary calls, keywords, lambdas, comments, dynamic
offsets or forward references. Limit: 2,048 ASCII characters and 192 AST nodes per declaration,
64 upstream edges per path, 256 bindings, 512 unique plan nodes,
and five million rolling input cells per preview.

| Syntax | Contract |
| --- | --- |
| `+x`, `-x`, `abs(x)`, `x + y`, `x - y` | Numeric. Add/subtract like units. |
| `x * y`, `x / y` | Scale by a scalar or ratio. Equal-unit division produces a ratio. No unrepresented units. |
| `< <= > >= == !=` | One comparison at a time. Equality also supports like Boolean or string types. |
| `and or not` | Boolean operands only. Missing propagates, even against false. |
| `where(test, x, y)` | Boolean test, compatible branches. After warmup only the selected branch contributes missingness. |
| `minimum(x, y)`, `maximum(x, y)` | Pointwise numeric extrema. Same unit rules as addition. |
| `sign(x)` | Numeric input. Returns −1, 0 or 1 as a ratio. |
| `sqrt(x)`, `log(x)`, `exp(x)` | Scalar or ratio only; return a ratio. Negative square roots and nonpositive natural logs give `domain_error`. |
| `lag(x, n)` | Exactly n sessions back; adds n to x's history. |
| `rolling_mean`, `rolling_sum`, `rolling_min`, `rolling_max`, `rolling_std` | Each takes `(x, n)`; full trailing numeric window ending today, adds n − 1 sessions. Population standard deviation. |
| `rolling_rms(x, n)` | Same full trailing window. Root mean square of all n numeric values, preserving the input unit. See [downside risk](factor-trend.md). |
| `rolling_median`, `rolling_mad`, `rolling_range` | Each takes (x, n). Median, median absolute deviation from the median (unscaled) or max minus min. Preserve units. |
| `rolling_rank`, `rolling_zscore` | Each takes (x, n). Today's ascending one-based average tie rank divided by n (ratio) or population z-score (score, null on zero dispersion). |
| `decay_linear`, `decay_exponential` | Each takes (x, n). Normalized finite weighted mean, preserving units. Linear weights 1 through n oldest to newest. Exponential weight at age k is ((n−1)/(n+1))^k; newest weight 1. |

Every rolling or decay window requires all n values and includes today.
Use a positive integer literal or a declared integer parameter for n.
Other operators take the maximum history of their operands including both
branches. Like-unit operations, comparisons and branches allow a scalar
threshold in field units. Integers widen to number, never to Boolean.
Type and unit must match the output declaration. Missing results have a
reason: `warmup`, `missing_input:FIELD`, `zero_denominator`, `domain_error`, `non_finite`,
or a masked quote status.
Never skip a gap inside a rolling window or read a subsequent row to fill it.

No new dependencies. Python's AST parser supplies syntax without executing
source; operator and statistics provide bounded reference calculations.
General expression engines do not enforce the registry's allowed fields,
unit rules, causal history or reason propagation. This small reference path
is for worked examples, not the bulk calculation engine. Reproduce with
`pytest -q tests/test_v2_factor_expression.py tests/test_v2_factor_registry.py`.
