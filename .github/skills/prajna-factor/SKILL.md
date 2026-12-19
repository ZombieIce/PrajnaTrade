---
name: prajna-factor
description: Register, inspect, version and pin reusable factor declarations for independent research without a strategy.
---

Use the installed `prajna-factor` command in the private outer workspace on the
trusted host. See [factor declarations](../../../docs/contracts/factor-registry.md)
for the JSON schema, examples and limitations. Never import submitted
code on the host. Only an explicitly requested, isolated Python calculation
may run it (see below).

1. Use `versions --factor NAME` and `resolve --factor NAME`. Show the
   canonical name, selected scope, shadowed names, version, calculation ID,
   history, input/output types and units, dependencies and actual parameters.
   Use `--scope builtin|workspace|strategy` for explicit selection. Include
   `--for-strategy ID` only for the requested package context.
2. For inspection before publication use `draft --factor NAME --definition JSON`
   and `resolve --factor NAME --version SHA`. To publish the same definition
   use `register --factor NAME --definition JSON` (or upgrade). Default
   publication is to PrajnaFactors. Only an explicit private edit uses both
   `--scope strategy --for-strategy ID`: this changes the package seal.
   `alias --factor NAME --alias SHORT` creates an additional local name.
   `upgrade --factor NAME --previous SHA --definition JSON` and
   `deprecate --factor NAME --version SHA` never rewrite old definitions.
   Only after deprecation, `archive --factor NAME --version SHA` retires it
   from new starts, retaining inspection and old study replay.
3. `start --factor NAME [--version SHA] [--parameters JSON] [--hypothesis TEXT]`
   pins a definition-only study. Report the resolved `upstream` pins for
   composite v2 studies. Unavailable upstreams block starts; historical v1
   declarations alone do not verify upstream availability. Save the study ID. Use `resume --study SHA`
   (and the same strategy context, if any), not a fresh latest resolution.
   An explicitly selected deprecated version is historical reuse, not a recommendation.

4. `expression --factor NAME [--version SHA] [--parameters JSON]` plans
   [Expression v1](../../../docs/contracts/factor-expression.md). Report
   the bound operators and inclusive history. For composite Asset expressions,
   inspect `plan.upstream` and supply exactly `plan.inputs`. Upstream names
   or aliases must be pinned by SHA; never substitute the latest version.
   This is a synthetic preview, not authorized first calculation. For
   [returns, momentum and reversal](../../../docs/contracts/factor-returns.md)
   or [trend, breakout and downside risk](../../../docs/contracts/factor-trend.md)
   use `--scope builtin`, positive `days` and the correct stock or ETF field.
   For [volatility and volume-weighted returns](../../../docs/contracts/factor-market.md)
   keep raw closes, shares and ETF units separate. For ordered Pair spreads
   use the matching built-in, timed series in left/right order and nonnegative
   `lag_days` on the right return. Check `pair_id`, timestamps and units.
   `coverage` lists synthetic families and operators by interface, not market
   coverage. Use `align --mode union --operator cs_rank|cs_zscore` only
   on a complete same-field synthetic cross-section.
   Keep suspended and stale marks off the quote history via `quote_status`.
   Only use `--sample JSON`
   for the synthetic preview. Keep its null reasons and synthetic label;
   never present it as research evidence or a change to a pinned study.

For [standalone single-ETF momentum](../../../docs/contracts/factor-fixed.md#standalone-etf-momentum-393),
use `start --scope builtin --factor etf_momentum`, then `authorize-etf-fit`
on an already authorized frozen Development projection. Use
`--personal-research` only for authorized private real data. Run
`study-etf` and verify the private receipt with `--verify`. No Strategy
Package, download or new split. Report matched 1/5/20-session close
statistics, warmup, losses and overlap; never describe them as fills
or account returns. Leave executable opening labels missing.
For [time-series diagnostics](../../../docs/contracts/factor-fixed.md#single-etf-time-series-diagnostics),
authorize separately with `--diagnostics` and a fixed rolling policy.
Report Pearson/Spearman, usable pairs, non-overlap and block uncertainty;
do not call this cross-sectional ICIR or treat nulls as zero.

For [extended study fixtures](../../../docs/contracts/factor-fixed.md#extended-single-etf-studies-engineering-fixtures)
reuse the same entry with an allowed ETF built-in on a synthetic frozen
cycle only. Require already scoped Volume evidence and declare the
volatility split threshold before fitting. Price breakout is not a
corporate event. Include history-only quartiles or the confirmed/spacing
dedup event study, descriptive profile and autocorrelation. With
`--diagnostics` report time-series/horizon contrasts and descriptive
mature-pair regressions. `--stationarity` needs the locked optional
backend and reports ADF/KPSS only on adequate contiguous numeric data.
An earlier authorized receipt can extend only the causal signal prefix;
verify the later result by independent full replay.

For a [synthetic Discovery label comparison](../../../docs/contracts/factor-labels.md)
use `labels --request JSON` with a Discovery-only calendar and explicit
`discovery_end`. Compare the T+1 open proxy with statistical controls,
report horizon-specific clipping, missing reasons, return basis, costs
and maturity. Never treat a proxy as a fill, use labels in a decision,
or extend the calendar into Validation.

For the [same-version native fixed ETF lane](../../../docs/contracts/factor-fixed.md#same-version-native-synthetic-etf-lane),
pin the study and pass the current #227 cycle's owner grant to
`authorize-fixed --research-grant SHA --symbol CODE` (or `--basket` for the
three declared ETFs). Report the actual calculation only after
`evaluate-fixed`; retain field-evidence grades and explicit missing reasons.
Native fit is separate, and missing timed opening eligibility cannot be
filled by registering an auxiliary fixture.

Report `definition_pinned` as **not computed / Untested**. Pinning does not
open a data cycle, run a formula, verify runtime package availability, access
Validation, authorize a decision or simulate an account. Do not expose the
registry, private sources, workspace or study archive to research processes.

For the [Python sample](../../../docs/contracts/python-factor.md), check
explicit history, exact platform dependency pins and typed fields. Use
`prepare-python --factor NAME` to seal the library without executing code.
Only for a requested calculation, run
`python --factor NAME --version SHA --environment-lock SHA --sample JSON`
with the returned pins, same scope and requested `--parameters JSON`. Report
the synthetic last-session value, window digest and execution ID, not
Validation or market evidence. If history, lock or preflight fails, report
the blocker. Do not run on the host or install packages to bypass it.

For [synthetic alignment](../../../docs/contracts/factor-alignment.md)
use `align --sample JSON --mode independent|union|intersection|asof`.
Only asof requires `--max-age-seconds N`. Report the Asset, Pair, Market
or Matrix identities, actual units, price bases, timestamps and gaps.
Do not promote a carried observation, a label or a retrospective value
to a fresh decision input. This preview does not load market data.

For an explicitly authorized [fixed synthetic first calculation](../../../docs/contracts/factor-fixed.md),
use a named daily cycle and strategy-bound study. `authorize-fixed` only
issues a grant; `evaluate-fixed` returns the computed value or missing
reason. Keep the original context, expiry and L3 **仅探索** ceiling.
Training proxies need separate registered synthetic opening evidence,
`authorize-fit` and `fit-fixed`. Never use their results as decision fields.
