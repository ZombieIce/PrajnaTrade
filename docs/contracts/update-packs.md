# Pinned catch-up and historical audit (#229)

Use an operator shell, not Discovery. Follow the [initialization
contract](init-packs.md) for catalog provenance, licensing and hard limits.
One call checks **one named pack, one shard and one pinned base version**.
Use the same source, license, units, identity, kind and conventions as the
base. Preview new transfers with `init-packs --pack <name> --preview` first.
A snapshot can come from a file or the same explicitly enabled loopback
collector. Never treat an unknown provider, a fallback with a different
source, or a changed security master as a compatible correction.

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
  existing row requires availability **after** the base collection. Old
  evidence may not disappear. A newly supplied historical row is a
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
