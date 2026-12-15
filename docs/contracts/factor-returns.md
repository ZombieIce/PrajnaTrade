# Single-asset price returns, momentum and reversal (#253)

Use the installed `prajna-factor expression` command with a private temporary
workspace. This [fixture](../../examples/factor-returns-synthetic.json) is
**synthetic**, not market data. It includes two deliberately carried marks.

```sh
ws=$(mktemp -d)
sample=$(cat examples/factor-returns-synthetic.json)
preview() {
  prajna-factor expression --workspace "$ws" --scope builtin --factor "$1" \
    --parameters "$2" --sample "$sample"
}
preview returns '{"days":1}'
preview momentum '{"days":2}'
preview reversal '{"days":2}'
preview returns '{"days":0}'   # blocked, exit 2
```

The result is a **ratio**, not a percentage, forecast, total return or
order. All declarations use raw prices known at the close. There is no
dividend or split adjustment. Use `close` in CNY/share; for CNY/unit select
`etf_returns`, `etf_momentum` or `etf_reversal` with `etf_close` **instead**.
A declaration takes one price column; the two units are never spliced.

| Name | Default days | Formula on session t |
| --- | ---: | --- |
| returns | 1 | R = P(t) / P(t − days) − 1 |
| momentum | 20 | R (no skip period) |
| reversal | 5 | −R, not the reciprocal return |

The first `days` rows are warmup; the inferred history includes today.
The two endpoints must be observed, but a mark between them is not an
input. Gaps remain sessions on the supplied clock. In the example:

- One-session returns: null, null, null, 0, null, null, 0. The second
  10 and the second 15 at observed endpoints are genuine zero returns.
- Two-session momentum: null, null, 0.25, null, null, 0.50, null.
  The two observed pairs are 8 → 10 and 10 → 15. Reversal negates these
  values without changing the missing rows. The suspended and stale
  marks cannot be a current or lagged observation.
- With equal `days`, returns and momentum have different declaration
  versions but the same calculation ID. The original momentum version
  and defaults remain unchanged. Pin with `--version SHA` if needed.

See [Expression v1](factor-expression.md) for status flags, typed windows
and missing reasons. No new dependency or separate calculator: these are
registry declarations using the existing lag, division and unary minus.
Only the optional fixture status mask is new: an unannotated number alone
cannot distinguish an unchanged price from a ledger mark. No cycle,
data access, Python execution, Validation or decision qualification.
Reproduce with `pytest -q tests/test_v2_factor_returns.py tests/test_v2_factor_expression.py tests/test_v2_factor_registry.py`.

## Compare all six ETF windows on one clock

From the repository root use the installed command in an empty workspace
with no external root overrides. This [synthetic sample](../../examples/factor-etf-windows-synthetic.json)
has a suspended mark on January 9 and a stale mark on January 19. Neither
is a quote. This checks the expressions, not authorized first evaluation
(#321), a market Build or a completed study.

```sh
ws=$(mktemp -d)
sample=$(cat examples/factor-etf-windows-synthetic.json)
for name in returns momentum reversal trend breakout downside_risk; do
    prajna-factor expression --workspace "$ws" --scope builtin --factor "etf_$name" \
        --parameters '{"days":2}' --sample "$sample"
done
```

Count supplied sessions, not calendar days. On January 12 the two endpoints
are 8 and 10: returns and momentum are +25%, reversal −25%, despite the
intervening suspension. On January 13 the lagged endpoint is the suspended
mark, so all three give null with reason `suspended`. On January 20 the
observed pair 10 → 6 gives −40%, −40%, +40%; January 21 gives `stale`.
Compare [the rolling windows](factor-trend.md#same-clock-different-recovery)
before treating two-session indicators as interchangeable.
