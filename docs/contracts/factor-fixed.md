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

### Matched momentum and trend comparison (#393)

On the same authorized frozen Development, pin a second built-in
`etf_trend` study with exactly the momentum study's `days`. For a same-window
20-day comparison, use the existing commands and add only the comparison
study to the fit authorization (not to computation):

```bash
trend=$(factor start --scope builtin --factor etf_trend --parameters '{"days":20}' | get study_id)
fit=$(factor authorize-etf-fit "${pin[@]}" --research-grant "$research_grant" \
  --symbol "$symbol" --fit-session "$fit_session" --expires-at "$expiry" \
  --personal-research --diagnostics --compare-study "$trend" | get grant_id)
receipt=$(factor study-etf "${pin[@]}" --grant "$fit" | get receipt_id)
factor study-etf "${pin[@]}" --grant "$fit" --verify "$receipt"
```

Synthetic fixtures omit `--personal-research`. The second pinned definition
must be the built-in trend (same lookback); other names, mismatched windows,
or substituted definitions are rejected before quote payload access. The fit
pins both definitions, calculation and execution IDs. It uses one authorized
projection for unadjusted close and suspension status, and no extra field or
access. A `days` change still requires an independent fit grant.
Momentum is C(D)/C(D−N)−1; trend is C(D)/mean(C(D−N+1)…C(D))−1.
The larger causal lookback sets required warmup. A date is included for a
horizon only if **both** signals are valid and the same close label has matured.
The shared `matched` and `hold_mean` apply to both signals. `trend` contains
its own positive/nonpositive counts, conditional means, and zero-cash
`timing_mean`; `direction_disagreement` counts matched windows with different
strictly-positive signal classifications. Momentum statistics retain their
existing keys; neither signal reads labels to set its rule. Missing trend
signals are counted in `losses` after the primary signal check and before the
exit-status check, so exclusions are not double counted. Global per-signal
losses are observational diagnostics only. The paired receipt has a distinct
schema and both series fingerprints; earlier single-factor schemas and their
verification remain unchanged. `--diagnostics` uses the existing correlation,
non-overlap, rolling and moving-block diagnostics for each on that same cohort.
This compares descriptive raw-price event windows, not cumulative strategy
returns, executable opens, dividends, or an independent validation.

### Close-only breakout and fixed-volatility studies (#393)

The same existing `start`, `authorize-etf-fit`, `study-etf`, and `--verify`
commands support two additional **pinned built-in close-only** factors. They
consume an already authorized frozen Development projection with exactly
`etf_close` and `suspended`; no new data fields, cache or strategy package.
Use `--personal-research` only with current authorized private real data;
synthetic fixtures omit it. Example: select the built-in and pin the rule
on its own fit authorization before reading any data.

```bash
study=$(factor start --scope builtin --factor etf_breakout --parameters '{"days":20}' | get study_id)
pin=(--study "$study" --name "$name" --cycle "$cycle")
fit=$(factor authorize-etf-fit "${pin[@]}" --research-grant "$research_grant" \
  --symbol "$symbol" --fit-session "$fit_session" --expires-at "$expiry" \
  --personal-research --event-spacing 5 --diagnostics | get grant_id)
receipt=$(factor study-etf "${pin[@]}" --grant "$fit" | get receipt_id)
factor study-etf "${pin[@]}" --grant "$fit" --verify "$receipt"
```

For `etf_breakout`, the existing strict close-above-prior-N-close-maximum
operator supplies a Boolean state. The retained #413 event rule selects a
confirmed false-to-true transition on consecutive known Development sessions,
ignores an initial/unconfirmed edge or continuing true episode, and requires
at least the pinned `--event-spacing` sessions between selected events
(default 5; accepted 1–252). Missing observations break continuity and are not
filled. Events are determined before any forward label. A label outside the
frozen range is clipped; one beyond the fit cutoff remains pending. The
shared `matched` and `hold_mean` count every eligible signal/label window;
`selected`/`other` report the ordinary true/false classes. `price_events`
reports only confirmed events: matched count, mean, same-window unconditional
mean, excess, overlap and reasoned lost labels. `price_event_signals` records
selected and ignored events on the decision axis.

For `etf_volatility`, start that built-in and authorize with
`--split-threshold 0.005` (example fixed daily return standard deviation ratio,
0.5%, not annualized or optimized after calculation) instead of event spacing.
Its existing operator measures population standard deviation of N daily simple
raw-price returns (N+1 closes). `selected` counts strictly above the finite
nonnegative threshold; `other` includes equality. Counts and conditional means,
zero-cash timing mean and unconditional hold use the same matured cohort.
A missing/late input remains missing. The optional diagnostics describe the
continuous factor or ordinary Boolean state, not significance of de-duplicated
event returns; overlapping labels and small event samples constrain inference.
A different factor, days, threshold or spacing needs a new authorization.

`etf_returns` at the same days has the same raw-price formula as momentum;
there is no need to repeat a real study of the identical calculation.
`etf_price_volume` requires valid same-session volume authority; the real
close-only fit does not authorize it. Existing synthetic expression tests and
the independently retained #413 broader synthetic candidate are not evidence
of real volume coverage. Older momentum and paired trend receipts retain their
schemas; these new fit/report families are independently pinned. This remains
descriptive raw close-to-close research, not execution, total return, account
P&L, Formal Validation, or Shadow.

### Stored-volume studies on the frozen price cycle (#393)

Select `etf_price_volume` and the existing `days` parameter. The built-in
calculates sum(daily raw-price return × same-session ETF volume) divided by
sum(same-session ETF volume) across N returns, requiring N+1 closes. A strictly
positive value is the selected group. Missing/late observations and a zero
volume denominator are unavailable, not imputed. The existing 1/5/20-day
same-window controls and optional diagnostics apply.

For the old personal daily archive, the price-cycle field evidence may have
only close/open/status even though the authenticated daily parquet contains
volume in **units (fund shares)**. Preserve its old field-evidence digest,
receipt, source version and freeze. The owner uses the existing
`authorize-etf-research` command with the *same* native handoff version,
`historical_discovery`, `--allow-l3`, one originally authorized ETF, exact
original warmup/Development dates, original cutoff, and fields
`etf_close etf_volume suspended`. Use that current, time-bounded grant on
`authorize-etf-fit` with the original price cycle ID and name, `--personal-research`,
then `study-etf` and `--verify` as before. The original price grant must also
remain current. The supplemental grant is not a new freeze or a price-source
registration. No original capture archive read, data-set creation, data acquisition, or source
permission change is required. Provider authorization, archived scope,
identity, original boundary and current source facts remain checked.

The Data projection authenticates the parent price cycle before the first
payload open, requires the exact one-symbol Development scope, and binds each
supplemental field to the original one-day partition hash, close evidence ID,
native units and same end-of-day receipt/cutoff. It verifies that partition's
bytes and decodes the additional `volume` column only for this explicit
study. The resulting value fingerprint is derived from the native integer
volume; it is not claimed to be a previously saved volume-specific field
receipt, verified release instant or independent source. A day without a
qualified close does not authorize a separate volume read. Missing/zero
supplemental volume is reported as a gap; original price-only consumers and
receipts do not read volume. Every native payload open checks both existing
authorities; expired/revoked, wider, mismatched or nonpersonal authority is
rejected. Synthetic cycles with already-authenticated `etf_volume` use the
normal native field projection, without the supplemental real path.

The volume report includes actual selected-day count, present and missing or
excluded volume, zero and suspension counts, original units, and the first
eligible complete window's return×volume sum, volume sum and independent
ratio compared with the pinned expression. These are private descriptive
statistics, not source rows or an executable allocation. `--verify` repeats
that same scoped calculation from authorized immutable data. No new cache,
change to original record, formal Validation, Shadow or orders is implied.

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

## Multi-ETF descriptive cohorts (#394)

For the legacy explicit fit commands, use an independently issued, live
historical close/status research grant over
exactly the original same-owner frozen Development calendar (including its
original warmup, if any). The original cycle, Build, historical grant and
projection reference are immutable provenance; an expired grant is never a
current read credential, and a revoked grant fails. The narrow reader validates
the original version, source, calendar, projection fingerprint and protection
before reading the live scope. The original Development metadata may be
reverified; only the current narrow fields and dates are materialized.

Pin a built-in study using `start`. Authorize with `authorize-etf-multi-fit
--study ID --name CYCLE_NAME --cycle CYCLE_ID --research-grant PRICE_GRANT
--expires-at TIME --personal-research`. For breakout and volatility, bind
`--event-spacing 5` or `--split-threshold 0.005`, respectively. Volume needs an
independent live `--volume-grant` for the same original basket, dates and source,
with close/volume/status; each actual volume partition must authenticate exactly
one member. The existing single-symbol volume path remains unchanged.

`study-etf-multi --study ID --name CYCLE_NAME --cycle CYCLE_ID --grant FIT_ID`
computes a descriptive receipt; `study-etf-multi-batch --name CYCLE_NAME
--cycle CYCLE_ID --grants FIT_ID ...` shares a single read when all live scope
identities and expirations agree. It does not rerun existing saved receipts to
display them. Each factor and horizon intersects exact (signal, exit) dates
across the selected members, keeping original slots, maturity and losses. Each
ETF has its own unconditional close-close baseline. Breakout confirmed events
and ordinary breakout states are separate. The fixed volatility threshold may
yield an empty high or low group; counts are zero but means are null. Correlation
is per-ETF time series, never cross-sectional IC or an executable backtest.
Different factors or lookbacks may have different cohorts.

`read-etf-multi --receipt REPORT_ID` verifies the stored owner-local receipt and
returns the same descriptive output without price reads or recalculation.
This read-only replay is not independent recomputation. Use
`etf-multi-collection --collection-action save|remove|list|rate` (mutations
take `--receipt REPORT_ID`; rate also takes `--evaluation pending|observing|
candidate|adopted|archived --reason TEXT`). Collection and manual evaluation
are separate, and removal never deletes the receipt or evaluation. These commands
provide no eligibility for Validation, Shadow or trade decisions.

For the interactive local collection, use the same explicit launch convention as
the tracking board: `etf-multi-board --open-browser`. An explicit receipt list
(`--receipts REPORT_ID ...`) remains available to a research assistant.
It renders solely the selected owner-local immutable reports, starts an
on-demand loopback-only HTTP session with an unpredictable entry URL
capability, a separate random request token and exact Host/Origin checks,
and stops when the terminal closes. The launcher opens the session URL
automatically; bare loopback paths cannot read reports. Treat the session URL
as private; this is not protection from software already authorized to read
the owner's browser or files. No market operation is
an endpoint. Page save/remove/rate/list invoke the same
`etf-multi-collection` authority; the saved horizon is one field of the
same receipt entry, not browser storage. CLI save may specify
`--horizon 1|5|20`. A reopened board reads the same collection, and a
favorite jumps to its saved factor and horizon without recomputing. With
multiple frozen datasets, the landing page lists their names, members,
scoring intervals, source type, versions, frozen identities, Builds and
Development snapshots (distinct sibling Builds stay separate even when
their frozen calendar/source version is the same). Identifiers are shortened
by default; the exact full values are available under the optional details. The user
selects a group and can return to the chooser; only its reports and
collection entries are served on that group route. One group opens directly.
The offline HTML fallback is deliberately read-only; the local launch
script needs no user configuration or resident server. No browser-side
persisted collection is maintained.

## Generic ETF research entry (#394 framework)

A researcher may use one operator entry, not manually assemble grant, cycle
and receipt IDs:

- Optionally preview an existing uniquely matching live Development scope:
  `research-etf-multi --factor NAME --scope workspace --parameters-list '[{"days":10},{"days":20}]' --symbols 511260 518880 --score-start YYYY-MM-DD --score-end YYYY-MM-DD --compare --preview`.
  It derives the pinned expression input union, causal history and evaluation
  policy, verifies only authorized source metadata and returns the scoring
  interval and actual necessary history bounds. Score endpoints must be sessions
  of the original frozen Development calendar. Missing or ambiguous active
  scopes (including distinct Builds/development snapshots) fail; no grant, dataset or cut is created or broadened.
- Use `--execute` directly for deterministic expressions. The stored receipt
  binds the exact plan, factor dependencies, parameters, source and cut.
  This path creates no per-parameter fit grant or one-hour timer. Explicit
  legacy grants, their expiries and trained models keep their own rules.
  Personal history requires `--personal-research`. When several datasets
  match, specify `--dataset NAME` and scoring dates. Data uses the current
  named Discovery view or rechecks the existing source and frozen cycle.
  New personal history can bind the volume field in its original source
  receipt. Check the exact Development window and signed cells, including
  warmup. Price reads do not decode volume. A named price-only freeze
  cannot supply volume. For an original personal
  cycle a matching live Development volume scope can supply close, status
  and volume together. A stored column alone confers no permission.
- Price calculations request only close, status and their clocks. Compatible
  parameters share a physical projection and each uses its own causal prefix
  and score window. A subset of a multi-member daily object requires an
  independently addressable member file. No label or exit may cross the
  selected scoring end. A lookup after upgrade still requires verified
  ownership. Source expiry, withdrawal and physical checks remain active.
- A registered raw close Asset expression computes from the existing exact
  causal planner and pinned upstream closure, including independently validated
  input fields. Python, unsupported fields/shapes and missing dependencies fail.
  New continuous definitions default to association-only; an explicitly chosen
  finite numeric threshold may create descriptive groups and timing statistics.
  The existing five sample research policies remain backward-compatible.
- Explicit comparison stores a separate immutable common signal/exit cohort
  across every selected report and member. Its per-report descriptive results
  use that common cohort, including any lost dates, without changing the
  independent reports. Opening the board and selecting a stored comparison
  consumes only receipts; no new quote or fit. Separate results lacking a
  comparison receipt are not represented as common-window statistics.
- The on-demand board defaults to discovering verified owner-local receipts
  of a unique frozen source; when distinct sources are available the operator
  selects one explicitly. Labels use report identity, actual parameters,
  members and scoring interval. Favorites and manual evaluation remain
  independently indexed by immutable receipt/selected horizon.
- From a saved favorite, select an existing ETF strategy in the board and
  choose **交接当前收藏**. The local endpoint validates the exact saved receipt and
  horizon and uses the same handoff as the assistant CLI
  `reuse-etf-multi --receipt REPORT --for-strategy STRATEGY`, which resolves a new
  strategy study at the exact saved definition/version/parameters/transitive
  pins using the ordinary registry; mismatched, unavailable or archived
  closures fail. It does not copy a research grant, evaluation, label,
  returns, or eligibility. The strategy must use the existing independent
  native fixed Discovery authorization and decision session. No automatic
  deployment, Validation, Shadow, order or promotion follows. The board
  reports unavailable exact versions or dependencies instead of substituting
  a newer version; it does not alter strategy configuration.

The first sample is an independently registered two-moving-average
expression. Its formula is confined to the registered definition and tests;
the generic engine/board do not special-case its name. The bounded five
prior real reports remain read-only compatible, and are not recomputed.
