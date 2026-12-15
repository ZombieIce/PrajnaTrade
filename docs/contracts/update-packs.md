# Pinned catch-up and historical audit (#229)

Use an operator shell, not Discovery. Follow the [initialization
contract](init-packs.md) for catalog provenance, licensing and hard limits.
One call checks **one named pack, one shard and one pinned base version**.
Use the same source, license, units, identity, kind and conventions as the
base. Preview new transfers with `init-packs --pack <name> --preview` first.
A snapshot can come from a file or the same explicitly enabled loopback
collector. Never treat an unknown provider, a fallback with a different
source, or a changed security master as a compatible correction.

**Bound share reports are not generic range bases.** A
[local share report](init-packs.md#local-share-evidence) has its own exact
directory and approval. Partial replacements cannot carry that authorization
over to inherited rows. `update-packs` rejects the request before reading
the catalog or subscribing, and workers recheck earlier queued jobs before
transfer. Preview a complete replacement via `init-packs --pack universe
--local-share-report`, then publish only with a fresh approval for that
input and directory. Historical reads and legacy catalog updates are unchanged.

## Offline walkthrough

Use the synthetic catalog from the checkout. No live source, strategy,
Build, user data or Validation needed.

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
catalog=examples/init-packs/synthetic.json
prajna-data init-packs --workspace "$ws" --catalog "$catalog" --pack daily
# Replace BASE with the daily shard's version_id, not the receipt_id.
prajna-data update-packs --workspace "$ws" --catalog "$catalog" --pack daily \
  --base BASE --as-of 2026-11-28T09:00:00+08:00 --recheck 2026-11-25 2026-11-26
prajna-data update-packs --workspace "$ws" --catalog "$catalog" --pack daily \
  --base BASE --as-of 2026-11-28T09:00:00+08:00
```

First expect exit 0 and the same version, through Nov 26. The second
call finds missing daily and status rows on Nov 27, exits 3 and does **not**
advance the base. Supply a corrected, separately pinned catalog to retry.
Repeat this exercise with `--pack actions` and that pack's version for
reported event evidence, not daily coverage. Run
`scripts/test.sh tests/test_v2_update_packs.py -q` for generated synthetic
1/3/5/50-session gaps, replay, revisions and two-way event checks.

## Scope, clocks and evidence

- `--as-of` requires an offset. Use an independent contiguous calendar
  through the Shanghai settlement bound (15:31 convention; include closed
  dates). Supply all open sessions since the prior cursor **plus five prior
  trading sessions** or all history if shorter. Cross a month or use
  `--monthly` for 20 instead. Calendar days without reports are not an
  update cursor: trailing incomplete daily/status partition counts widen
  catch-up conservatively, including possible whole-day halts. Check each
  listed security on its own exchange; explicit suspension excuses an absent
  bar, not a missing status. Null flags are not trading permission.
- `--recheck START END` instead audits an inclusive settled base interval
  only. It does not catch up, move the settlement cursor or certify current
  coverage. Wider daily inputs cannot replace rows outside the audit.
  New and old calendars must agree on overlapping dates. Collection may not
  precede the base collection or exceed the requested clock. A changed
  existing row requires availability **after** the collection that last
  verified that table/date partition in the base. A narrow recheck does
  not advance the clocks of untouched partitions. A no-change result
  reuses the same immutable version. Old evidence may not disappear. A newly supplied historical row is a
  backfill, not proof it was received at its original effective time.
- For sparse reported snapshots include both effective dates in range
  and releases in range even if effective earlier or later. This includes
  non-session release dates, through the requested local day on catch-up.
  Supply the entire matching date partition with its original identities.
  The `events` list identifies the matching axes. Here `available_at` is
  the supplier-declared release/availability clock and `date` the reported
  session under that pack's convention. These snapshots are **not** a
  complete announcement feed or PIT reconstruction. Unreported events
  cannot be discovered without supplier evidence.
- Check `query_bound`, `previous_settled`, `latest_settled`, `available_through`
  (last settled observation in the audited range, not continuity),
  `audit_sessions`, `catch_up`, `coverage` and `reason`. Missing, change and
  event details include at most 100 examples each plus totals. Use narrower
  rechecks for detail. Exit 0 means this scope was checked, not that
  earlier unaudited history, provider health or research eligibility passed.
  Exit 3 retains the old base; inspect the failure and retry. Exit 2
  signals invalid input, incompatible versions or storage failure.
- Before importing anything, the operator verifies the pinned sources,
  dimensions, partition and field-clock hashes. A missing base object
  blocks publication even if identical bytes are in the incoming shard.
  Restore the original evidence explicitly. Queue status can still record
  the failed attempt. Version checks stream hashes without decoding rows.
- A valid standalone input may be archived as `patch_version` even when
  catch-up fails. Only a successful `version_id` is the next base. No
  mutable latest pointer, cycle or automatic upgrade. Unchanged reruns
  reuse verified inputs; `input_reused` and transfer attempts can change
  without changing the logical receipt. Verify with `prajna-data version`
  or the private `market_versions.read_pack_receipt` API. Composite versions
  bind source hashes, parent, replacement range and retained partitions;
  `package_sha256` names the new shard, not a fabricated combined file.

No dependency change. #228 checks bounded whole-source transfers, but
does not compare revisions or join intervals. #224 supplies the atomic
archive, writer lock and content-addressed Parquet. Reuse date partitions
without concatenating vendor files, encode only the joined calendar and
verify retained bytes. Only overlapping daily history needs decoding;
sparse snapshots require scanning availability across partitions. These
are operator-side audits, not a scheduler, research grant or real-data
acceptance.

## Shared updates and recovery (#231)

Run on the operator host. The default on-demand command and
`--trigger manual` subscribe to the same work and try to run it immediately.
Use `--enqueue` to submit without waiting for a transfer, or
`--schedule-at ISO_WITH_OFFSET` to request a one-shot scheduled update
instead. Nothing installs a daemon or alters OS settings. For unattended
operation invoke `update-jobs wake` from an explicitly authorized local
scheduler at the desired times and on restart/wake. Without a scheduler,
run it yourself. Each wake picks up overdue work, including after sleep.
**Execution time is not the query clock.** The request audits through its
pinned `--as-of`, never through an inferred current date. Submit a fresh
approved catalog, as-of and successful base to cover additional sessions.

Using the synthetic `ws`, `catalog` and daily `BASE` above:

```bash
# The date in the past models a missed wake. No transfer until dispatch.
prajna-data update-packs --workspace "$ws" --catalog "$catalog" --pack daily \
  --base BASE --as-of 2026-11-28T09:00:00+08:00 --recheck 2026-11-25 2026-11-26 \
  --schedule-at 2000-01-01T00:00:00Z
prajna-data update-packs --workspace "$ws" --catalog "$catalog" --pack daily \
  --base BASE --as-of 2026-11-28T01:00:00Z --recheck 2026-11-25 2026-11-26 \
  --trigger manual --enqueue
prajna-data update-jobs list --workspace "$ws"
# Replace SECOND and FIRST with subscription values, not the shared job_id.
prajna-data update-jobs cancel --workspace "$ws" --subscription SECOND
prajna-data update-jobs wake --workspace "$ws" --limit 1
prajna-data update-jobs status --workspace "$ws" --subscription FIRST
```

Expect one job, two subscriptions, then one active subscriber. Only FIRST
receives the successful unchanged version. Repeating wake processes zero.
`list` returns the 128 newest noncancelled subscriptions. Save your ID.
A `progress` response means the request was recorded or a worker is busy,
**not** that data is ready. Only `state=completed` on the requested
subscription returns a successful update. For an interrupted job use
`wake` again; for a cancelled, partial or failed subscription, correct
the cause then use `update-jobs resume --workspace "$ws" --subscription ID`
to obtain a fresh subscription and run `wake`. The old result remains.
If a pinned catalog changed, submit a new request instead.

- One active job per data root and identical pinned inputs: pack, base,
  normalized query instant, audit options, catalog location and byte
  digest, collector port and timeout. The first due noncancelled request
  enables the shared work. A manual request for the same result may thus
  satisfy a future subscription early. Cancelling the only immediate
  subscriber before dispatch restores the future schedule. Once only
  future or no subscribers remain, stop at the next source or publication
  checkpoint. An in-flight transfer may finish. The final due subscriber
  cannot cancel once publication has started.
- At most 128 open jobs, 128 active subscribers per job, one nonblocking
  worker lease per data root and 1–8 jobs per wake (default 8). Check
  `busy` and `remaining` (due jobs only); wake again if needed. Source,
  transfer and retry budgets remain those of the initializer. A failed
  audit does not stop other due jobs. Recheck a completed version with
  `prajna-data version`; status is the job's historical result.
- Reuse the existing kernel-lease probe, verified shard archives, T11
  audit and immutable writer-locked publication. The old acquisition
  journal lacks cross-process subscriptions and atomic admission, so
  standard-library SQLite adds these with short transactions (3 s lock
  timeout), never holding one during a transfer. A killed worker drops
  its lease; the next dispatch retries the same input and can reuse a
  verified shard. No partially published version is a job result. Queue
  state stays local to this private root; market backups carry immutable
  market evidence, not executable schedules or subscriptions.

Run `scripts/test.sh tests/test_v2_update_packs.py -q` for synthetic
examples including concurrent subscribers, a killed CLI worker, a local
loopback collector and recovery. No external source, OS wake integration,
real-data coverage or Validation is certified by these tests.

## Offline Minimal ETF handoff updates

The catalog above updates one market version. For the
[ETF-only handoff](minimal-etf.md#etf-only-consumer-handoff-355), use
`--etf-handoff` **instead of** `--catalog`. The existing operator command
can audit and extend those references without re-importing history,
copying prices, contacting a provider or granting research access.
Independently confirm the current caller, workspace, maintenance purpose,
source, full base scope, new interval, private archive and reuse rights
before each operation. Stop on unknown or revoked rights. Neither receipt
nor plan ID grants permission.

Continue the **synthetic** Minimal example with the original
`etf_handoff_version` and the current authorized receipt clock. Pin
`as_of` once for the preview and execution. Set it no earlier than collection
of all inputs, not to a simulated historical decision time.

```bash
as_of=$(python -c 'from datetime import datetime, UTC; print(datetime.now(UTC).isoformat())')
audit_etf() {
    prajna-data update-packs --workspace "$ws" --pack etf --etf-handoff \
        --base "$etf_handoff_version" --etf-symbols 511260 513300 518880 \
        --start 2024-04-29 --end 2024-04-30 --as-of "$as_of" \
        --expect-data-kind synthetic --archive-reference fixture-v1 "$@"
}
audit_etf --through 2024-04-30 --preview
# Exact hit: verify the selection first; use this update's plan_id.
audit_etf --through 2024-04-30 --execute --confirm-private-archive "$plan_id"
audit_etf --through 2024-04-30 --recheck 2024-04-29 2024-04-29 --preview
# Without new pins: exit 3 with uncovered calendar ranges, not current coverage.
audit_etf --through 2024-05-06 --preview
```

- `--start` and `--end` must match the immutable base exactly. The
  inclusive `--through` cannot precede its end or exceed the Shanghai
  settlement bound. A shorter authorized target is not a latest-data claim.
  Audit all original fields (unadjusted OHLC, previous close, quantity,
  amount, suspension) against the original evidence. Plan five prior open
  sessions, 20 across a month or with `--monthly`; `--recheck START END`
  selects settled base sessions only, with no extension. The integrity
  check still covers every authorized shard. No supplier revision scan
  is implied (`revision_scan: not_supported`).
- For an extension, separately use `minimal-etf` for **only** the authorized
  missing calendar ranges and funds (including closed dates). Report any
  actual transfer separately. Use the resulting original version IDs as
  `--add-versions ID ...` on both preview and execute; pin a new clock
  after those receipts. Check the plan, then confirm its exact digest.
  Do not mix in collector, scheduling, trigger, queue or catalog options.
  Publication verifies the entire new selection with the same 64-shard,
  grant, source, field, calendar and identity rules as the original handoff.
- Partial evidence exits 3 with gaps; check field counts and
  `missing_quotes` (excludes reported suspensions). Replace incomplete
  **candidate** shards, not previously published history. A corrupt base,
  wrong scope or overlap exits 2. Never append corrections. Where needed,
  separately verify a complete non-overlapping replacement via `init-packs`.
  No corrected-history lineage or retroactive availability is inferred.
- Execute returns an immutable maintenance `receipt_id` and the existing
  or new `etf_handoff_version`. Only the latter goes to the handoff reader
  with its exact new scope. The old scope and version still replay.
  Repeating the identical plan reuses both IDs, with zero market requests.
  This is not a catalog revision-impact receipt, Build or research grant.

Run `scripts/test.sh tests/test_v2_etf_increment.py tests/test_v2_etf_handoff.py tests/test_v2_update_packs.py -q`.
The synthetic cases cover 1/3/5/50 sessions, cross-month extension, denials,
partial results, reruns and backup references. Real local and online evidence,
human review, and the broader Standard market, listing and late-revision
cases remain separate.

### Shared offline ETF jobs (#231, synthetic only)

The direct ETF mode above remains unscheduled. To opt into the shared
operator queue, use `--etf-job-until ISO_WITH_OFFSET` on **both** preview
and execute. This is an exclusive local deadline for a synthetic job,
not a license, retention extension, provider check or query clock.
Only native synthetic Minimal pins under `fixture-v1` qualify. Real and
unknown grants are refused: an archive reference alone cannot provide
machine-verifiable expiry or revocation. No collector or timeout options.

Continue the synthetic `audit_etf` example above. Keep the same `as_of`,
base and deadline throughout; inspect the new plan before approving it.
For an extension include the same `--add-versions` and `--through` at both
steps. Use a future ISO timestamp for a real timer exercise; the past
timestamp here simulates a missed one-shot invocation, not the data date.

```bash
until_utc=$(python -c 'from datetime import datetime,UTC,timedelta; print((datetime.now(UTC)+timedelta(hours=1)).isoformat())')
timed_etf() { audit_etf --through 2024-04-30 --etf-job-until "$until_utc" "$@"; }
timed_etf --preview
# Use the timed preview's plan_id, not the direct maintenance plan ID.
timed_etf --execute --confirm-private-archive "$job_plan_id" --schedule-at 2000-01-01T00:00:00Z
timed_etf --execute --confirm-private-archive "$job_plan_id" --trigger manual --enqueue
# Save FIRST and SECOND subscription IDs; both calls return the same job_id.
prajna-data update-jobs cancel --workspace "$ws" --subscription SECOND
prajna-data update-jobs wake --workspace "$ws" --limit 1
prajna-data update-jobs status --workspace "$ws" --subscription FIRST
prajna-data update-jobs wake --workspace "$ws"
```

- Without `--enqueue` or a schedule, on-demand (default) and manual
  execution try the shared worker immediately. Only execute takes trigger
  options. Wake is explicit, not a background daemon. The first wake
  processes one due job, the next zero in an otherwise empty queue.
  A cancelled subscription receives no result. The existing lease,
  subscriber limits and final-publication cancellation boundary apply.
- The timed digest (`approval_id` on status) binds the exact maintenance
  inputs and normalized deadline, not the subscriber or trigger. Every
  admission, resume and dispatch rechecks the pinned native headers,
  grant and identity. Timed preview checks expiry before each new
  protected payload and before returning a plan. A worker checks time
  and cancellation before opening the next capture, normalized object
  or Parquet partition, before consuming a shared audit projection,
  and when admitting publication. It does not interrupt an object read
  already in progress. Once admitted, the immutable commit finishes. After expiry use a new preview and approval,
  never retry with a stale digest. Only `state=completed` supplies a
  successful maintenance receipt and consumable `etf_handoff_version`;
  check it and the old pin separately via `init-packs --offline`.
- Overlapping targets stay independently scoped. During one wake, the
  worker loads each distinct calendar audit projection once by immutable
  version (at most 8 × 64). `audit_shards_loaded` and `audit_shards_reused`
  count **only** these projections. Each job still revalidates its full
  source and selection before publication. No new raw data cache or
  dependency. The separate catalog route can reuse a previously archived
  exact input digest across overlapping rechecks, not splice different
  source files. Neither observation proves shared real downloads.

Run `scripts/test.sh tests/test_v2_etf_jobs.py tests/test_v2_etf_increment.py tests/test_v2_update_packs.py -q`.
The synthetic cases cover controlled sleep, repeated wake, a killed
process, independent cancellation, overlapping scopes, simulated grant
denial, conflicting pins and deadline rejection. Real local data, live
downloads, real grant lifecycle, OS scheduling and user acceptance are
not exercised. Real evidence remains with #225/#229/#231 and #233.
