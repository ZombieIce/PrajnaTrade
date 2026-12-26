# Fixed Discovery first evaluation (#321)

**Synthetic only, 仅探索.** An operator may narrow an existing [named
cycle](daily-cycle.md) for a fixed Asset or the native three-ETF basket,
study and decision. This is not an authorization to obtain data. Two lanes
remain distinct: the original independent `prajna-synthetic-fixture` /
`fixture-v1` daily import, and the same-version authorized synthetic native
cycle described below. Neither accepts a real or replay package. An L3
observation is only for Discovery exploration, not evidence of real historical
availability or permission to promote a derivative result. All receipts exclude Formal
Validation and Shadow. No dynamic ranking, account matching, decision
qualification, total-return inference, downstream acceptance or #247 evidence.

## Independent synthetic fixture through installed commands

Install a non-editable wheel with test dependencies. In a clean local shell
without workspace or asset overrides, from the checkout, use the installed
programs and a fresh private workspace outside all repositories. In actual
use, fixed grants require the owner-checked roots recorded by `prajna-setup`;
grants do not follow copied
state. This offline test helper writes invented input, a matching Strategy
Package and a test record in the setup-state format; it does not install,
import, build, grant or calculate. Use Bash:

```bash
set -eu
ws=$(mktemp -d)
ws=$(cd "$ws" && pwd -P)
PYTHONPATH=tests python -c 'import sys; from pathlib import Path; from test_v2_factor_fixed import fixed_fixture; fixed_fixture(Path(sys.argv[1]))' "$ws"
get() { python -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }
data() { local action=$1; shift; prajna-data "$action" --workspace "$ws" "$@"; }
factor() { local action=$1; shift; prajna-factor "$action" --workspace "$ws" "$@"; }
sha=$(shasum -a 256 "$ws/fixture.json" | cut -d' ' -f1)
version=$(data import-daily --file "$ws/fixture.json" --sha256 "$sha" \
  --expect-data-kind synthetic --source prajna-synthetic-fixture --license-reference fixture-v1 | get version_id)
build=$(data build-daily --version "$version" --symbols 513300 518880 --fields suspended etf_open etf_close \
  --start 2026-11-25 --end 2026-12-04 --as-of 2026-12-04T16:00:00+08:00 | get build_id)
cycle=$(data cycle-daily --build "$build" --name pilot --warmup 1 | get cycle_id)
study=$(factor start --for-strategy demo_template --factor etf_returns | get study_id)
pin=(--for-strategy demo_template --study "$study" --name pilot --cycle "$cycle")
expiry=$(python -c 'import datetime as d; print((d.datetime.now(d.UTC)+d.timedelta(hours=1)).isoformat())')
grant=$(factor authorize-fixed "${pin[@]}" --symbol 513300 --session 2026-11-26 --expires-at "$expiry" | get grant_id)
factor evaluate-fixed "${pin[@]}" --grant "$grant"
```

Expect 12 / 10 − 1 = 20%, then 0% with a separate November 27
authorization. December 1 has missing quotes, **not** a zero return.
Warmup contributes history but is never an authorized decision date.
An explicit strategy clock must match the cycle; a cycle at 15:31 cannot
silently stand in for a strategy at 15:30. Without an explicit strategy
clock, this synthetic test uses the frozen cycle clock.
For the stock variant use a new workspace, `fixed_fixture(..., stock=True)`,
`000066`, `open close suspended` and `returns`. For a [Python
factor](python-factor.md) bind the prepared version to `start`, the lock to
`authorize-fixed --environment-lock SHA` and the same owner throughout.
An unavailable lock or OS boundary is a blocker. Only the declared trailing
columns, sessions and parameters reach the restricted process. Expressions
use the closed planner/interpreter, never a Python source import.

## Independent fixture fit-only permission

The operator may **register** invented opening eligibility, not prices.
This separate version is private and bound to its decision grant; no
observation, clock, path, price or cutoff can be passed to a consuming
command. A daily non-suspension flag cannot establish opening eligibility.

```bash
fixture='{"source":"synthetic-open-v1","statuses":{"513300":{
 "2026-11-27":{"value":"tradable","economic_at":"2026-11-27T09:30:00+08:00","available_at":"2026-11-27T09:31:00+08:00"},
 "2026-11-30":{"value":"tradable","economic_at":"2026-11-30T09:30:00+08:00","available_at":"2026-11-30T09:31:00+08:00"}
}}}'
status=$(factor register-open-fixture "${pin[@]}" --grant "$grant" --fixture "$fixture" | get fixture_version)
fit=$(factor authorize-fit "${pin[@]}" --grant "$grant" --fixture-version "$status" \
  --fit-session 2026-11-30 --horizons '[1,2,3]' | get grant_id)
factor fit-fixed "${pin[@]}" --grant "$fit"
```

Raw h=1: enter November 27 at 12, exit November 30 at 18, +50%.
h=2 is pending; h=3 clipped before access. This is **not** the i→i+h
decision window. The cycle must already grant the matching raw open.
Fit session picks an existing frozen clock. Fit opens only the original
version's selected date shards for raw open and daily suspension, not the
decision cache. An observation that missed its own historical signal
may become available for a later permitted fit, but the signal does not
change. Price, daily status
and timed opening eligibility must all be visible by both fit and the
Discovery cap. A later optional status `received_at` delays maturity;
missing, late or blocked execution evidence cannot be inferred. Register
the other member's statuses in the same fixture to request
`--benchmark 518880`: its lateness blocks excess only. No event evidence
or actual market reception time is inferred from this synthetic version.
Fit receipts have `decision_input=false`; no label field is admitted.

## Same-version native synthetic ETF lane

Use the *same* #225 field-evidence receipt, #355 immutable handoff version,
#226 owner research grant and metadata-only Build, and #227 frozen native
cycle. The operator must already have current authority under the frozen
source access (historical Discovery or system replay). A cycle ID, projection
ID, receipt ID, Review grant, different workspace, or a later publication is
not authority. No import, refreeze, source copy or permission escalation
occurs in factor evaluation. The independent fixture path is not a fallback.

With installed commands and a registered workspace that has the required
declared ETF inputs, pin a study then issue a fresh decision grant:

```bash
prajna-factor authorize-fixed --workspace "$ws" --for-strategy demo_template \
  --study "$study" --name "$cycle_name" --cycle "$cycle_id" \
  --research-grant "$research_grant" --symbol 513300 --session "$decision_day" \
  --expires-at "$expiry"
prajna-factor evaluate-fixed --workspace "$ws" --for-strategy demo_template \
  --study "$study" --name "$cycle_name" --cycle "$cycle_id" --grant "$decision_grant"
```

Replace `--symbol 513300` with `--basket` only for all three declared
511260, 513300 and 518880. A basket returns ordered per-Asset results using
the *same* evaluator, not ranking or portfolio construction. In both cases the
current owner/source rights, strategy, pinned factor definition/dependencies,
environment lock, unadjusted after-close fields, and Discovery dates are
checked before loading a price. The original Shanghai 15:31 cap, historical
release interval and actual system received/queryable clocks stay separate.
Evidence, source identity, and missing reasons travel with the receipt.
The frozen projection's L3 exploration restriction stays on narrower grants,
results and fit authorizations even when `contains_l3_evidence=false` for the
returned rows. Warmup only supplies history, never a decision session, and an
authorized missing observation is not zero. Reuse rechecks current rights
before opening each authorized reference/shard and before opening or writing
a result. A single current instant checks the owner grant, source terms and
narrower consumer expiry. After the restricted Python worker loads its
definition, that same check runs again before sending the declared history
window. The worker receives only that window and parameters, not market paths,
workspace roots, dates beyond the window, or a fit receipt. No host fallback
and no claim of retracting previously authorized reads.

To authorize a fit use the same strategy/study/cycle pins, the separately
authorized single-Asset decision grant and
`authorize-fit --native --grant DECISION --fit-session DATE --horizons '[1,2]'`.
Read it with `fit-fixed --grant FIT`, never `evaluate-fixed`. Native fit
requires opening-field authority and only considers entry `i+1`, exit
`i+1+h` within Discovery and with an authorized fit cutoff. A daily
`suspended=false` is not evidence of execution eligibility at the open.
The current native producer doesn't supply that independent timed status:
leave candidate returns missing at otherwise in-bounds horizons; declare
later horizons pending or clipped, without opening status/price shards to
substitute a guess. A supplied opening fixture is rejected on the native
lane. The separate legacy opening-status fixture still tests the timed
maturity and benchmark rules in its own lane, not native acceptance.

Non-editable wheel checks:
`pytest -q tests/test_v2_native_etf_factor.py -m 'not isolation'` exercises
the installed producer/publisher/Build/cycle/factor chain, scope and revision
refusals, field clocks, missing fit status and a Python-level file-open
canary. Use `-m isolation` on a supported macOS host for the restricted
worker test. Neither test substitutes for real source evidence, stage
review, #356 or the user's data acceptance.

## Chain of custody

On the independent fixture lane, operator-only metadata binds the current workspace reference, owner
manifest and pinned study graph, cycle
index, Build, selection, source version, security/calendar/membership and
Development snapshot digests. The decision or fit grant includes a separate
date→table→partition digest index fingerprint; an absent observation in
the original differs from a missing or damaged pinned file. Reconstruct the
grant before each read. Verify the exact authorized dated shard hashes. The decision verifies
the content-addressed Development snapshot before narrowing it; fit
binds the same cycle identity but only reads its own endpoint shards and
independent registered status events. No read
of an unsplit original or protected shard; this is **not** a full backup
integrity audit. The legacy general projection reader remains unchanged.
Workspace binding reuses the checked setup roots fingerprint plus local
owner and directory identity. Only the digest appears in grants and
receipts. It prevents grant portability, not tampering by a trusted user
who already controls the private store. A second workspace, moved
installation or recovered copy needs renewed authorization; a shared
PrajnaData directory or identical Strategy Package is not authority.
Expiry authorizes access, not information availability. Receipts and grant
IDs live in distinct owner-private archives; repeating an evaluation
recomputes with the pinned study. A receipt, path or projection ID is not
a grant. Do not expose operator IDs or private files to research workers.

Run `pytest -q tests/test_v2_factor_fixed.py -m 'not isolation'` and, with
native macOS isolation available, `pytest -q tests/test_v2_factor_fixed.py
-m isolation`. These include archive and I/O guards, purpose separation,
late benchmark/asset status and version replay. Downstream dynamic
composition and engineering handoff remain separate (#256, #356).

## Standalone ETF momentum (#393)

Separate from the synthetic-only, strategy-bound commands above. This
operator study requires **no Strategy Package**. Use the installed
`prajna-factor` in the private workspace that owns an already authorized,
frozen historical Discovery cycle. Do not start a new cycle to obtain a
longer window. No network or data acquisition. Obtain separate permission
for private personal research before using the real lane.

Example (Bash): set `ws`, `name`, `cycle`, `research_grant`, `symbol` (one
authorized ETF), `fit_session` (an actual Development date), and `expiry`
(a future offset timestamp) from the private operator context. For synthetic
engineering fixtures only, **omit** `--personal-research`. Neither mode
accepts the other kind of data.

```bash
set -eu -o pipefail
get() { python -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }
factor() { local cmd=$1; shift; prajna-factor "$cmd" --workspace "$ws" "$@"; }
study=$(factor start --scope builtin --factor etf_momentum --parameters '{"days":20}' | get study_id)
pin=(--study "$study" --name "$name" --cycle "$cycle")
fit=$(factor authorize-etf-fit "${pin[@]}" --research-grant "$research_grant" \
  --symbol "$symbol" --fit-session "$fit_session" --expires-at "$expiry" --personal-research | get grant_id)
receipt=$(factor study-etf "${pin[@]}" --grant "$fit" | get receipt_id)
factor study-etf "${pin[@]}" --grant "$fit" --verify "$receipt"
```

- `start` pins the built-in definition and positive trading-session lag
  `days` only. A new parameter requires a new pin and independent fit
  grant. `authorize-etf-fit` binds the owner, source authority, version,
  Build, cycle, Development projection, signal plan, selection and cutoff
  using metadata only. The owner grant alone cannot run a fit.
- `study-etf` checks current authority before reading the selected ETF's
  unadjusted close and suspension status. Use only the required tail of
  frozen warmup and Development through the fit session. Keep gaps on
  the original exchange calendar. Momentum at D is close(D) / close(D−days)
  − 1, using only observations admitted at each day's Shanghai 15:31
  cutoff. A personal L3 daily assumption is **not** an original release
  time, actual system receipt or opening tradeability proof.
- For h = 1, 5, 20, compare **statistical** raw close(D+h) / close(D) − 1
  over the same matched event windows. Report positive and nonpositive
  signal counts and means. `hold_mean` always holds in those windows;
  `timing_mean` counts zero cash return only on matched nonpositive
  signals. Empty means are null; no matched horizons is
  `insufficient_sample`. No dividends or costs, no executable fills,
  continuous account returns, significance claim or strategy selection.
  Next-open execution evidence is unavailable, never filled from closes.
- Per horizon, `matched + pending + clipped + sum(losses)` equals observed
  Development session count. First exclude exits outside Development
  (clipped), then beyond fit (pending), unavailable signals and missing
  exits. `overlapping` counts matched starts before the preceding matched
  exit. Do not treat the observations as independent. Overall signal and
  field-gap counts are separate diagnostics, not additional deductions.
- Keep IDs and output private. Only aggregate diagnostics and identity
  fingerprints are archived, not source rows. `--verify` rechecks the same
  grant, recomputes and compares the sealed receipt; no repair, refresh
  or cached grant. Revocation, expiry, changed evidence and mismatches
  block reuse. No Formal Validation, Shadow or #273 acceptance implied.

### Single-ETF time-series diagnostics

To add diagnostics, explicitly request `--diagnostics` on
`authorize-etf-fit` (not on evaluation). The fit pins
`--rolling-sessions` (default 60) and `--rolling-min-pairs` (default
20), with 3 ≤ minimum ≤ window ≤ 252. Changing either value needs a
separate fit. Without that flag the version-1 authorization and receipt
are unchanged, and existing version-1 receipts still verify.

Each horizon's diagnostics uses exactly the existing matched statistical
pairs: continuous momentum at D and raw close(D+h)/close(D) − 1. Pearson
is ordinary correlation; Spearman correlates average ranks, including
ties. Report the number of actual usable pairs (`effective_pairs`), not
an estimate of independent sample size. Fewer than three pairs, constant
signal or constant return yields null and a reason. These are **time-series
associations of one ETF**, not cross-sectional IC/ICIR, predictive proof
or an execution label. Neither timings nor returns are changed.

A separate non-overlap contrast starts at the **first frozen Development
session** and keeps every h-th candidate decision slot. An unavailable
pair stays omitted; do not slide the anchor or pick a better phase. Its
return intervals do not overlap, but momentum windows can still overlap,
and returns may be serially dependent. Report the smaller paired count
and the same two associations rather than claiming independent draws.

Rolling windows advance one exchange session at a time, across a fixed
number of slots including gaps, with observations indexed by their
**label exit session**. Only outcomes matured by that window's end can
contribute. Report per-window count, associations and null reasons;
positive fraction means strictly positive coefficients divided by defined
coefficients separately for Pearson and Spearman. It is null when there
are no defined windows. No prices or row-level matched returns are printed;
a pair identity binds the dates, signals and labels for private replay.

Uncertainty uses moving-block percentile bootstrap, not an IID confidence
formula. At horizon h the block length is max(5, 2h, lookback+h) sessions
to cover the dependence induced by the momentum and label windows. Sample
overlapping, contiguous blocks from the original candidate decision axis,
with replacement and without wrapping, truncating back to that axis's
length. Missing slots remain in the blocks. Use seed 741935+h and 399
replicates. Require at least 32 usable pairs and eight aligned full
blocks that each have at least half their pairs present (round up).
The 95% percentile interval needs at least 360 defined replicates with
at least 32 pairs each, or is null with the reason recorded. Finite blocks
cannot account for every dependence, and this is a descriptive interval,
not a significance or trading decision. Reproducibility uses the stored
policy and the same installed, locked toolchain and frozen projection.
`study-etf --verify` independently recomputes before comparing the sealed
receipt. Neither diagnostics nor verification grants additional data rights.

### Extended single-ETF studies (engineering fixtures)

The same installed commands also support the pinned ETF built-ins below on
an authorized **synthetic** native Discovery cycle. The real personal
research lane above remains momentum-only. A real run of these additional
families, including checks of source permissions and Volume evidence, is
not implied by this engineering entry point.

| Built-in | Signal selected for the conditional comparison |
|---|---|
| `etf_returns` | Positive raw close change over `days` sessions |
| `etf_trend` | Close above its `days`-session moving average |
| `etf_volatility` | Population standard deviation of daily raw-price returns strictly greater than a predeclared `--split-threshold` ratio (e.g. `0.01`); `days` sets the lookback |
| `etf_price_volume` | Positive `days`-session, ETF-volume-weighted daily raw-price return; missing or late volume remains unavailable |
| `etf_breakout` | Current close strictly above the preceding `days` closes; a price-trigger event only, not an issuer announcement, distribution or other corporate event |

For volatility, set the threshold when authorizing the fit, before any
calculation, not by screening the observed sample. It forms part of the
immutable authorization and is not an evaluation argument. No other family
accepts that option. All families count `selected` and `other` with
separate means on the same matched windows as the hold and timing controls.
Maintain the same statistical vs execution-label distinction. The
price-volume operator requires `etf_volume` in the existing frozen scope;
a fit does not add a missing field permission.

Each extended fit pins its profile settings at authorization. The
Development-only factor profile reports mean, population standard
deviation, 5/25/50/75/95% linear quantiles, skew and excess kurtosis
(population moment estimates, null with fewer than four observations
or constant/undefined input), missingness and 1/5/20-session
autocorrelations using only available pairs at exact session lags.
Use `--diagnostics` and the same predeclared rolling settings as above
to additionally report the 1/5/20-session time-series Pearson/Spearman,
block uncertainty and fixed non-overlap contrast. Extended diagnostics
also report ordinary univariate slope, intercept and R² on those same
pairs, both full sample and rolling by **matured label exit**. These
regressions have no IID p-values, are not predictive models and never
enter the decision stream. Insufficient or constant pairs are null.

For numeric factors, historical quartiles use the preceding 60 frozen
Development session slots and at least 20 available signals by default.
You can pin `--quantile-lookback` and `--quantile-min-history` at fit
authorization (3 ≤ minimum ≤ lookback ≤ 252). Do not compact gaps,
read D or the future to set cutoffs, or fit cutoffs to label outcomes.
Equal-to-boundary observations go to the higher bucket, and coincident
cuts leave the row unassigned. Counts, mean, top minus bottom and
always-hold mean on the same classified cohort are descriptive.
For breakout, the separate price-event report accepts a confirmed
false-to-true transition on consecutive known signal sessions,
de-duplicates a continuing episode and enforces a minimum gap between
accepted events (default 5 sessions; `--event-spacing` 1–252). A missing
signal breaks observation continuity; it does not create an event.
Accepted events are determined before labels are attached, then
compared on matured event windows with same-horizon unconditional hold.
The ordinary true/false signal comparison remains separate. No
corporate-announcement ingestion, dividend-event or statement events.

Optional `--stationarity` requires an installed locked
`prajnatrade[factor-diagnostics]` extra and authenticates the tested
backend version before payload access. For a separate installed test or
research environment use `uv sync --locked --extra factor-diagnostics`;
do not rewrite an existing managed workspace. Both tests use the earliest
of the longest contiguous finite segments, at least 40 sessions,
constant-only regression, ADF one lag/no autolag and KPSS four lags.
No gaps are stitched. Constant and discrete price-event flags do not
produce inferential results. ADF's null is a unit root; KPSS's is
level stationarity. They may disagree; no automatic verdict or
transformation. For KPSS table bounds the p-value field comes with
its bound direction. Insufficient or failed tests return a reason;
an absent/mismatched backend rejects the request, not a stationarity
result. The older momentum v1/v2 policies and receipts are unchanged.

Dependency inventory: [statsmodels 0.15.0 (BSD-3-Clause)](https://pypi.org/project/statsmodels/0.15.0/),
selected for its documented [pandas 3 compatibility](https://www.statsmodels.org/stable/release/),
via [PyPI](https://pypi.org/) and `uv.lock` content hashes. Its added
transitives are Patsy 1.0.3 (BSD-2-Clause), Formulaic 1.2.2 (MIT),
Interface Meta 2.0.1 (MIT) and wrapt 2.5.2 (BSD-2-Clause);
base and existing package versions are unchanged. The existing test
extra includes the same pinned extra. No new backend is imported by
the legacy startup path. See the original API contracts for
[ADF](https://www.statsmodels.org/stable/generated/statsmodels.tsa.stattools.adfuller.html)
and [KPSS](https://www.statsmodels.org/stable/generated/statsmodels.tsa.stattools.kpss.html).

For a later cutoff within the **same frozen Development** using the same
workspace, parent authority, version and study, obtain a separate fit grant.
The earlier extended fit and receipt can seed only the earlier prefix
signals:

```bash
factor study-etf "${pin[@]}" --grant "$later_fit" \
  --extend-from "$earlier_fit" --prior-receipt "$earlier_receipt"
factor study-etf "${pin[@]}" --grant "$later_fit" --verify "$later_receipt"
```

Without `--extend-from`, `study-etf` does a full calculation. The
incremental result and receipt are identical to that full result. Earlier
fit/evidence expiry, parent revocation, wrong scope, or a missing or
damaged receipt/cache blocks extension rather than silently falling back.
Cache identity binds purpose, scope, exact projection and fit authority.
The private cache explicitly inherits the synthetic Discovery scope labels;
missing or conflicting labels are rejected before opening quote payloads.
Authenticated earlier derived signals stay alongside scoped receipts. Reuse only avoids recalculating the causal signal prefix.
Authorized payloads are still integrity-checked and read locally, and all
label windows are independently rematched at the later cutoff. New versions
and changed authorizations require a full calculation; there is no reuse
across a changed split or data version. `--verify` recomputes from the
pinned data without any signal cache. No source downloads or upgrades are
part of these commands.
