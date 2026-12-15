# Historical revision impact and recalculation (#230)

Use a private **operator** shell, never a research process. The input is
the `receipt_id` of a [completed update](update-packs.md), not a Version
ID, input shard, interrupted job, initialization receipt or mutable alias.
An audit alone does not update a Build, grant, result or account.

## Reproduce offline

From the installed checkout, run this self-contained **synthetic** example
in a fresh shell. It creates a new temporary workspace, not real data.

```bash
set -eu
ws=$(mktemp -d)
ws=$(cd "$ws" && pwd -P)
catalog=examples/init-packs/synthetic.json
prajna-data init-packs --workspace "$ws" --catalog "$catalog" --pack daily >"$ws/init"
base=$(python -c 'import json,sys; print(json.load(sys.stdin)["packs"]["daily"][0]["version_id"])' <"$ws/init")
prajna-data build-daily --workspace "$ws" --version "$base" --symbols 000066 \
  --fields close --start 2026-11-25 --end 2026-11-27 --as-of 2026-11-28T09:00:00+08:00 >"$ws/build"
build=$(python -c 'import json,sys; print(json.load(sys.stdin)["build_id"])' <"$ws/build")
prajna-data cycle-daily --workspace "$ws" --build "$build" --name pilot >"$ws/cycle"
cycle=$(python -c 'import json,sys; print(json.load(sys.stdin)["cycle_id"])' <"$ws/cycle")
python - "$ws" <<'PY'
import hashlib, json, pathlib, sys
src, out = pathlib.Path("examples/init-packs"), pathlib.Path(sys.argv[1])
patch = json.loads((src / "daily.json").read_text())
patch["collected_at"] = "2026-11-29T10:00:00+08:00"
patch["daily"][0].update(close="12.00", available_at=patch["collected_at"])
raw = json.dumps(patch).encode()
(out / "daily.json").write_bytes(raw)
plan = json.loads((src / "synthetic.json").read_text())
plan["packs"] = {"daily": plan["packs"]["daily"]}
plan["packs"]["daily"][0]["sources"][0].update(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
(out / "audit.json").write_text(json.dumps(plan))
PY
prajna-data update-packs --workspace "$ws" --base "$base" --pack daily \
  --catalog "$ws/audit.json" --as-of 2026-11-29T10:00:00+08:00 --recheck 2026-11-25 2026-11-26 >"$ws/audit"
receipt=$(python -c 'import json,sys; print(json.load(sys.stdin)["receipt_id"])' <"$ws/audit")
prajna-data revision-impact --workspace "$ws" --receipt "$receipt"
prajna-data recalculate-daily --workspace "$ws" --receipt "$receipt" --name pilot --cycle "$cycle"
prajna-data project-daily --workspace "$ws" --name pilot --cycle "$cycle"
```

The Nov 29 correction replaces one Nov 25 daily partition. The operator
sees the affected Build, pilot cycle, original projection ID and a change
from 11.99 to 12.00. The two closes total **23.98** in the original
projection and the time-gated replay; **23.99** is retrospective only.
The Nov 26 raw price return in `recalculation.windows` is zero both
originally and at decision time; only retrospective replay changes to
(11.99 − 12.00) / 12.00. The last command still shows the original
two closes of 11.99. Repeat
the recalculation: the result ID must match. Change `--name` to a wrong
name: exit 2 without a result. The example digest is computed locally
only for invented bytes; real transfers require independent provenance.

## Interpreting the reports

- `revision-impact` is a read-only dependency inventory at the time of
  inspection. It checks source and partition hashes, compares changed
  historical partition references (including backfills, excluding ordinary
  new daily sessions), then compares rows rather than sampling the first
  100 examples in the update receipt. Sparse event partitions can include
  releases effective outside the interval; they do not yet feed daily
  Builds. No flag in this report grants access to Validation.
- In `daily-revision-impact-v2`, join each `dependencies` entry on
  (table, date) to `partitions` for the before/after Parquet hashes of
  this update (`base` → `version_id`). An absent before hash is a
  backfill. Each edge identifies one symbol and field, matching
  `build_ids` (see `build_versions` for their own pins), `cycle_ids`,
  Discovery projection `result_ids` and prior `comparison_ids`.
  A prior comparison also includes checksums for its entire selected
  symbol/field series, not just the specific return windows it computed.
  This inventory can grow with new grants and comparisons; no implicit
  recalculation or publication. Keep it private.
- Match the base and its ancestors through completed update receipts,
  not provider or strategy names. Missing update links in the manifest
  parent chain stop both tracing and recalculation, even for a Build
  pinned to the update's immediate parent. An initial Version has no
  parent update to resolve. Match selections by symbol, field and
  interval. A changed close does not retract unchanged volume; a release
  clock correction alone affects all fields of that row. Report impacted
  Build IDs, named cycles and affected warmup, Discovery and Validation
  dates. A cycle's result here is the pinned Discovery projection; no
  affected Discovery or warmup dates means a null result ID. Prior
  comparisons on affected fields are in `comparison_ids`. Dependency
  impact does not establish that a historical decision changed.
  For universe cycles, include each frozen internal planning field and
  the optional cap distribution's close in this inventory. Those fields
  remain internal: a universe grant cannot run `recalculate-daily` or
  read a raw daily projection. Rebind a new authorized cycle to compare
  results rather than overwriting the old one.
- `recalculate-daily` requires an **explicit** cycle name and ID. It
  compares the frozen Discovery projection (including warmup) with
  corrections in the named descendant, without moving the calendar,
  grant or cut. Only dates in that projection can contribute. Timing
  gates require both declared availability and the new collection clock
  by the old signal and grant cutoffs. Updated daily and status partitions
  pin sparse per-symbol field clocks alongside, not inside, the original
  vendor data. Use each changed field's own publication and collection;
  repeated rechecks do not retime it. Without field evidence the update
  collection remains the conservative bound. Later corrections stay in the operator's
  retrospective comparison, never in a historical decision. Reject
  unrelated, unchanged, partial or Validation-only updates.
- `daily-revision-comparison-v2` references the original Build, cycle,
  projection and update receipt. Here `partitions` compares the frozen
  `original_version` directly to `version_id`, not just the last update.
  Only partitions containing changed granted cells are listed. Join
  `changes` on table/date and inspect each cell’s `available_at`,
  `collected_at`, `decision_cutoff` and `applied_at_decision`. Never
  feed operator reports into a research worker.
- For synthetic `close` / `etf_close` corrections, `recalculation` prices
  each affected adjacent session pair once (changed numerator or
  denominator). `unadjusted_close_return_v1` = (end close − start close)
  / start close, ratio as a decimal string (50 significant digits,
  half-even). Windows end in Development; only the final warmup day
  can seed the first return. Compare `original`, `point_in_time` and
  `retrospective_only` on the same frozen calendar. Missing prices give
  null and `incomplete`, never a bridge across a gap. `computed` means
  every reported pair is priced. No affected pair (including a grant
  without close) gives `no_affected_window`; non-synthetic inputs give
  `unsupported_data_kind` for this metric. Neither is a computed return.
  This is not a total return, fill simulation or approval.
- `comparison` retains the affected field totals with non-null
  counts. A flag total counts true values; an empty total is null. These
  are input checksums for comparing data, **not** prices, returns, a
  factor study, strategy replay, Validation or Shadow Live. The existing
  daily cycle publishes inputs, not strategy results. To authorize a
  different study, choose a new [Build](daily-build.md) and
  [cycle](daily-cycle.md) and review overlap separately.
- One recalculation adds only a content-addressed comparison receipt,
  never a copy of the lake. Repeating identical inputs verifies and
  reuses it. `storage space` traces `comparison_inputs`; the operator
  API `market_versions.read_pack_receipt(data_root, result_id)` reads
  the saved comparison. Restore missing or altered evidence exactly.
  No Validation debit, simulation step or automatic upgrade.

Reuse the existing immutable Parquet partitions, update receipts, fixed
grants, market writer lock, and standard-library Decimal. No new dependency.
An update alone neither indexes downstream grants nor compares results;
the ledger and Validation engines are not invoked by these commands.
The operator needs exact, clock-separated Decimal inputs; the factor
preview engine does not bind this receipt or grant. No alternate strategy
runner or execution engine is involved.

## Acceptance and remaining consumers

Run `scripts/test.sh tests/test_v2_daily_revisions.py tests/test_v2_update_packs.py -q -m "not isolation"`.
The ETF case uses a synthetic `init-packs --catalog --pack etf` version,
a separate single-version Build with an explicit cycle (#227), then a
completed catalog `update-packs` (#229). Changing the second of three
Development closes from 1 to 2 changes only retrospective returns
from 0, 0 to +1, −0.5. A simultaneous protected correction lists only
its cycle, not a Discovery result. Negative cases cover absent ancestors,
late backfills, narrow fields and immutable synthetic store sentinels.
Opaque sentinels test non-mutation only. The existing isolated synthetic
receipt/ledger regression remains separate and requires a permitted
macOS isolation-capable run.

- #229 `--etf-handoff` coverage has `revision_scan=not_supported`.
  Its receipt is rejected, not upgraded to a completed correction.
  Review-only Builds grant no research access. Real local and network
  revision evidence remain pending authorized versioned corrections and
  a separate eligible research grant; no human acceptance is implied.
- #250, #257, #289 and #300 must verify consumption of the versioned
  impact edges when their own downstream computations are available.
  Do not infer factor DAG propagation, portfolio replay, Validation,
  Shadow or user acceptance from this operator metric.
