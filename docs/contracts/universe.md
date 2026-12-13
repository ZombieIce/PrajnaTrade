# Independent historical universes (#240)

No strategy, external connection or Validation access. Use the private
outer workspace from [daily import](daily-import.md) and its
[synthetic Build](daily-build.md) with both securities. Run the four
commands on the trusted host. Keep the first three reports private.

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
  **within the pinned Build**, or `--history`. Optional `--description`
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
isolation. No selector, ranking, Validation, account or debit here.

No new dependencies. Reuse the V2 symbol checks, canonical digests,
operator storage, pinned PyArrow, stdlib CSV, Build checks, cycle index
and signal clock. A separate interval join is needed because fixed
daily projections wait for simultaneous observations and omit lifetime
events. Reproduce with `scripts/test.sh tests/test_v2_universe.py
tests/test_v2_daily_cycles.py tests/test_workspace_setup.py -q` on a
Mac allowing native sandbox and loopback tests.
