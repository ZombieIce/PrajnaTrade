# Independent historical universes (#240)

No strategy, external connection or Validation access. Use the private
outer workspace from [daily import](daily-import.md) and its
[synthetic Build](daily-build.md) with both securities. Run the four
commands on the trusted host. Keep the first three reports private.

For history, changes, comparisons, distributions and strategy-scoped grants,
see [pool analysis](universe-analysis.md).

## Offline example

From the checkout, set `ws` to the outer workspace and `build` to the
Build ID. Replace `version` and `cycle` with the returned digests.

```bash
prajna-universe create --workspace "$ws" --universe pair --symbols 000066 513300
prajna-universe create --workspace "$ws" --universe main --market cn_main_board
prajna-universe create --workspace "$ws" --universe sample \
  --history examples/universe-synthetic.csv --data-kind synthetic \
  --source fixture --license fixture --collected-at 2026-11-28T09:00:00+08:00 \
  --sha256 15ad4438683f24519f924874c34c5a2a1184483405e925981324adf53d0d3968

prajna-universe version --workspace "$ws" --universe sample --version "$version"
prajna-universe bind --workspace "$ws" --universe sample --version "$version" \
  --build "$build" --name imported
prajna-universe export --workspace "$ws" --name imported --cycle "$cycle"
prajna-universe export --workspace "$ws" --name imported --cycle "$cycle" --date 2026-11-26
```

The [invented intervals](../../examples/universe-synthetic.csv) give only
513300 on Nov 25 (known at the cutoff) and only 000066 on Nov 26 (one
second late on Nov 25). Request Nov 27 or replace the cycle ID with the
Build ID: exit 2, no rows. Bind the other two definitions by their own
versions with distinct names. Expect two identities each day for `pair`
(including a suspended ETF), one for `main` (including the ST stock).
Do not infer tradability, strict PIT verification, return eligibility or
whole-market coverage from these examples.

## Definition, history and versions

* Use lower-case ASCII names, beginning with a letter, then letters,
  digits, underscores or hyphens; 64 characters maximum. Supply one rule:
  distinct six-digit `--symbols`, `--market cn_main_board|cn_etf|cn_all`
  **within the pinned Build**, `--history`, or the [selection](#dated-selection-241) below. Optional `--description`
  is private. Fixed symbols are order-independent. Repeating the same
  definition returns the same version. Change a rule, description or
  original bytes and a new version coexists. No current pointer.
* Outside private managed assets, use a direct licensed UTF-8 CSV (header required) or Parquet
  with five **text** columns in any order:
  `symbol,exchange,effective_from,effective_to,available_at`. Keep leading
  zeroes. Use SSE/SZSE with supported stock/ETF codes. Dates are ISO.
  The start is inclusive; the end is exclusive (empty or Parquet null
  for no declared end). A symbol may re-enter; adjacent intervals are
  valid, overlapping or duplicate rows are not. Start within its listed
  lifetime. Formal delisting caps membership regardless of the declared end.
* `available_at` is the first public time for the **whole declared interval**
  including any scheduled expiry, not a row's effective date or the file
  modification time. An offset timestamp is usable at or before the
  session's frozen decision time. A date alone is usable only on a later
  open session. Never backdate a corrected interval or a newly announced
  expiry. This adapter is for non-overlapping, as-known periods, not a
  multi-revision event feed. Supply a new version for revisions.
* Supply an independently verified SHA-256, non-secret source and license
  identifiers, offset-aware collection time and `synthetic|replay|real`
  matching the Build. Declaring the license attests to private research
  and archival rights, not redistribution. No record may first become
  available after collection. This is historical reconstruction, not proof
  of forward receipt. Limit: 32 MiB file, 500,000 intervals, 128 MiB
  declared uncompressed Parquet row groups. No URL, SQL, coercion or
  provider fallback.
* Versions are stored outside Git in the private `PrajnaUniverse`
  registry under the workspace, separate from platform, strategy,
  environment and data roots. Back up the registry separately. The
  market library archives the original member bytes and projections;
  daily storage operations include them. Reopen exactly the recorded
  version via `version`. On missing or altered bytes restore those
  originals, never fall back to latest. A rejected import publishes no
  definition. After interruption rerun the same command.

## Authorization and replay

`bind` grants **membership only** on an independently named
[daily cycle](daily-cycle.md). Operator approval, not possession of an ID,
is the authority to create a cycle. It pins the exact Build, universe and
membership versions, signal clock (default 15:31 Shanghai, change with
`--signal-cutoff HH:MM`), open calendar and one floor 70/30 split. The
cycle shares the overlap index with daily field grants. A new name is
required for a different binding. The full operator receipt includes
protected calendar dates, never pass it to a worker. A membership grant
cannot issue a field projection through `project-daily` or vice versa.

There are no bar or warmup requirements for a membership study. Retain
open dates through settlement, collection and Build cutoffs even without
quotes. Only include identities on an open venue in
`[listing,delisting)`. The original daily schema has no listing notice:
`declared_identities` is limited to the declared calendar, **not** proof
that identities were public then. When an extended directory provides a
listing notice field, require a visible notice; missing notices are not
positive evidence. No date receives a future exit, quote, flag or future
member. ST, suspension or missing quotes do not themselves remove members.

`export` checks the exact name + cycle and optional Discovery date, then
verifies pinned inputs and issues only Development JSON on stdout. For
more than 100,000 interval/session combinations use one `--date` at a time.
Operator Python seam: `prajna_core.universe.cycles.export_universe(roots,
name, cycle_id, day=...)` with `resolve_workspace(...)` roots. Do not
grant the CLI, registry, original history, workspace or cycle index to
research code. Stage only the checked result under existing process
isolation. No ranking, Validation, account or debit here.

No new dependencies. Reuse the V2 symbol checks, canonical digests,
operator storage, pinned PyArrow, stdlib CSV, Build checks, cycle index
and signal clock. A separate interval join is needed because fixed
daily projections wait for simultaneous observations and omit lifetime
events. Reproduce with `scripts/test.sh tests/test_v2_universe.py
tests/test_v2_daily_cycles.py tests/test_workspace_setup.py -q` on a
Mac allowing native sandbox and loopback tests.

## Dated selection (#241)

Use the synthetic [historical directory](historical-directory.md) import in a
new workspace. Set `v` to its version ID, then fill the returned Build,
definition and cycle IDs in order. The dates are invented, not market evidence.

```bash
prajna-data build-daily --workspace "$ws" --version "$v" \
  --symbols 000004 000540 002001 600083 --fields st suspended delisting_period close \
  --start 2024-04-29 --end 2024-05-08 --as-of 2024-05-08T17:00:00+08:00
prajna-universe create --workspace "$ws" --universe basic \
  --selection '{"market":"cn_main_board_filtered","exclude":["st","suspended"],"min_listing_days":0}'
prajna-universe bind --workspace "$ws" --name basic --universe basic --version "$version" --build "$build"
prajna-universe export --workspace "$ws" --name basic --cycle "$cycle" --date 2024-04-30
```

April 29: both names qualify. April 30: neither. ST and suspension overlap
on 000004; 600083 is suspended with ST unknown. May 6: no confirmed
candidates; 002001 is unknown. May 7 is protected: exit 2, no rows.
Only the final command may supply a checked result to Discovery.

* `--market cn_main_board` is the original unfiltered membership, even
  for ST, recent listings, suspensions or absent quotes.
  `--market cn_main_board_filtered` expands to
  `{"market":"cn_main_board_filtered","exclude":["delisting_period","st","suspended"],"min_listing_days":60}`.
  This is **not** the status-only rule above. ST covers *ST. Count the listing
  session and each subsequent open session on that venue through the decision
  date, including a halt. Session 59 fails, 60 qualifies. If listing predates
  the Build and observed sessions cannot prove the minimum, report unknown.
  Empty exclusions and zero are explicit. No price, turnover, capitalization,
  limit, execution or future-survival test.
* A selection is a JSON tree, at most 63 nodes, root depth zero through 12.
  Use `{"intersection":[A,B]}`, `{"union":[A,B]}`, `{"difference":[A,B]}`
  or `{"complement":B,"within":A}` (A minus B), replacing A/B with objects.
  No implicit global complement. See `version` for canonical steps and
  zero-based input indices. For example:
  `{"intersection":[{"market":"cn_main_board"},{"field":"close","op":"le","value":"10"}]}`.
  Use any listed market or `{"universe":"sample","version":"<digest>"}`
  for an exact prior fixed, market or external history definition. An
  external interval contributes only once effective **and** known. Reuse
  a composite by binding it directly, not as an interval reference.
* Explicit conditions require Build fields. Compare flags with `eq` and a
  JSON boolean. For raw daily values use `eq|lt|le|gt|ge` and an exact
  nonnegative decimal string in the Build unit. A missing, late, inapplicable
  or withheld value is unknown, not zero. Template exclusions absent from
  the Build are unknown, including unconfirmed liquidation status.
* Use [snapshot imports](membership.md) for
  `{"index":"hs300","snapshots":"<digest>","max_age_days":1}`
  (also zz500 or sz50) or `{"industry":"旧行业","snapshots":"<digest>"}`.
  Both use whole decision snapshots only, age default zero. With the
  linked synthetic inputs, bind at `--signal-cutoff 16:01` for April 30.
  The former has 5 reported names, 3 excluded (2 off-board), 2 matches,
  stale by one day. The latter matches both. Missing industry and unavailable
  snapshots stay unknown; for incomplete indices, absence does not prove
  nonmembership. Inspect source counts, issues and taxonomy before use.

Selections require a single Discovery `--date`. The operator checks all
definition, source, Build and cycle pins. Binding authorizes only the
dated membership trace over the selected Build scope, including intermediate
sets. It does **not** grant raw values or a daily field export. Only the
trusted operator resolves the frozen snapshot and session-specific inputs;
never hand a worker the registry, private history, archive IDs or data paths.
`days[0].selection` shows scope, ordered steps, missing reasons and unresolved
names. `overlap_count` for exclusions counts repeated hits beyond the first;
`excluded_count` counts distinct rejected names. A confirmed veto wins even
if another flag is missing. Intersection needs both yes, union either yes,
difference a yes and a confirmed no. Unknown is not reversed into yes by
complement. Only definite candidates appear in `days[0].members`. These are
exploratory results, not eligibility for execution or Validation.

No dependency change. The small selection interpreter is necessary because
a fixed daily projection requires common observations and ordinary set
subtraction silently promotes missing evidence. Reuse the existing daily
field clocks, interval grants, snapshot selector and Python decimal/set
operations. Offline regressions:
`scripts/test.sh tests/test_v2_universe.py tests/test_v2_membership.py tests/test_v2_daily_cycles.py -q`.
No real or network data, whole-market checks or human acceptance here.

## Staged selection (#242)

On the trusted host, start with the [directory fixture](historical-directory.md)
and its `ws` and `v`. Build as in #241 above (only `st suspended close`
are needed). Set `build`, `version`, `cycle` from the Build, create and
bind receipts respectively. All values and dates below are **synthetic**.

```bash
prajna-universe create --workspace "$ws" --universe small \
  --selection '{"market":"cn_main_board_filtered","exclude":["st","suspended"],"min_listing_days":0}' \
  --pipeline '{"stages":[{"id":"small","from":"base","field":"total_market_cap","order":"asc","take":30}]}'
prajna-universe bind --workspace "$ws" --universe small --version "$version" \
  --name small --build "$build" --capital examples/capital-synthetic.json \
  --capital-sha256 b1acc959afabcd0375c2cdeaaf0d95dea3857750988ae869d4fd50785069f633
for d in 2024-04-29 2024-05-06; do
  prajna-universe export --workspace "$ws" --name small --cycle "$cycle" --date "$d"
done
```

This tiny CLI example ranks 000004 then 600083 on April 29. On May 6,
600083 is excluded for ST, 000004 for suspension; 002001 is unknown.
No usable reference remains: inspection succeeds, **selection is blocked**.
May 7 is protected: exit 2 and no rows. Never convert a blocked result to
an empty portfolio or an exit. No eligibility to trade or validate.

### Definition and grant

* `base` means the final set of the required `--selection` tree.
  Supply 1–32 ordered stages; each has a unique `id` (lower-case ASCII
  letter then letters, digits or underscores; up to 32 characters) and
  `from`. Every stage narrows its predecessor. For ranks, `from` can name
  **any earlier** pool, including base: rank that pool and intersect its
  first N with current survivors. Do not rerank the survivors or bring
  back excluded names. For conditions and signals use the immediate
  predecessor. A backward dependency on a later stage is a cycle.
  Set `"state":"draft"` beside `stages` to save a non-bindable definition
  with missing-reference or cycle diagnostics. Correct it and create a
  new version without draft status to run.
* Rank a numeric daily field or total market cap with `order` asc/desc
  and positive integer `take`. Exact numeric order, then ascending
  six-digit symbol in either direction; ordinal ranks begin at 1, no
  expansion at a tie. Members are in symbol order; use `ranks` for order.
  Conditions use #241 operators and units, e.g.
  `{"id":"priced","from":"base","field":"close","op":"gt","value":"10"}`.
  Cap thresholds are exact CNY strings. A positive external signal is
  `{"id":"picked","from":"base","signal":{"universe":"outside","version":"<digest>"}}`:
  authorize an exact #240 licensed historical interval definition in
  the same Build scope and data kind. Only active, already-known rows
  count. No affirmative observation means unknown, not a negative signal.
* Bind freezes the definition (including policy), Build, source pins,
  clocks and original cut. A cap stage requires historical identities,
  settled signal cutoff, authorized unadjusted close and both capital
  flags above. Unlike the standalone [capital inspection](capital.md),
  **binding archives** the verified licensed packet under the private
  market root. Its events must match identities within this Build.
  Same event, correction, stale-source and exact multiplication rules
  as #235. No reported, adjusted or estimated substitute. Restore exact
  missing bytes; changes require a separate cycle. No daily-value grant.

### Interpreting a checked export

Read `days[0].selection.status` first. `steps` retains the #241 trace then
appends stages with reference members, missing and exclusion reasons,
survivors and, for successful ranks, the ordinal map. `unknown` accumulates
distinct unresolved symbols, not confirmed vetoes. Unconfirmed historical
directory identities count separately in `directory_unknown_count`; names
stay withheld. Specify policy keys **beside** `stages`:

* `"missing":"available"` (Discovery default) reports gaps and proceeds
  on observed values. With gaps and no usable observations, stop.
* `"missing":"strict"` stops at the first affected stage.
* `"missing":"custom","max_missing":1` allows at most one unresolved
  identity across stages, including directory gaps. Set the budget
  explicitly; zero is valid. No zero imputation.

An unresolved dependency propagates `rank_scope: available_only` even
through later complete fields. `declared_reference` refers only to the
specified pool in the authorized Build, never full-market certification.
A fully evidenced empty set differs from a blocked computation. Earlier
unaffected steps remain available for inspection.

### Group B evidence boundary

Run `scripts/test.sh tests/test_v2_universe.py -k synthetic_b -q` for
a larger **invented** cross-section, no strategy or network. Of 40 names,
38 then 36 survive only ST and suspension exclusions. April 29: 600083
ranks 7; 600029 wins the 30/31 tie. May 6: 600083 is ST, outside the
reference. Also run `tests/test_v2_capital.py` for the separate synthetic
35-gap / ten-control comparison. Neither is the licensed local panel.
The real 3,199 → 3,086 / 3,052 and 35 gaps together remain **unverified**;
no local, network or human acceptance is claimed. A uniform reconstructed
panel need not match a mixed reported/backfilled reference.

No dependency change. Reuse checked historical membership, Builds,
capital logic, Python graphlib, stable sort and Decimal. A simple sort
alone cannot preserve scoped grants, cumulative unknowns or a distinct
prior reference set. Regress #241, #235 and daily access via
`scripts/test.sh tests/test_v2_universe.py tests/test_v2_capital.py tests/test_v2_daily_cycles.py -q`.
