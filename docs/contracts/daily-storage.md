# Daily market storage (#232)

Use `prajna-data storage` only in a trusted operator shell. These commands
move **private market data**, not a redacted Discovery projection. Check
archival rights and use a private destination. Keep the report, including
the snapshot digest, separate from the backup.

## Offline exercise

Use the fresh **synthetic** workspace from [daily import](daily-import.md)
and [create a Build](daily-build.md) there. Set `build` to its ID. In the
example, `disk` is an existing private directory outside Git, not a backup
on a different device. For an actual backup select a separate volume.

```bash
disk="$(mktemp -d)"
disk="$(cd "$disk" && pwd -P)"
prajna-data storage space --workspace "$ws"
prajna-data storage backup --workspace "$ws" --to "$disk/backup"
```

Save the backup report's `snapshot_sha256` as `expected`. Restore into a **new**
data root. For this exercise the outer workspace has no setup pins.

```bash
prajna-data storage restore --workspace "$ws" --data-root "$disk/restored" \
  --from "$disk/backup" --sha256 "$expected"
prajna-data storage space --workspace "$ws" --data-root "$disk/restored"
prajna-data read-build --workspace "$ws" --data-root "$disk/restored" --build "$build"
prajna-data storage migrate --workspace "$ws" --to "$disk/external"
prajna-data read-build --workspace "$ws" --data-root "$disk/external" --build "$build"
prajna-data storage cleanup --workspace "$ws"
```

Compare the snapshot digest and the original frozen `read-build` rows.
With the example selection the stock's Nov 25 volume remains 100 shares.
Run the migration a second time to see exit 2: existing destinations are
never merged or replaced. A different expected digest on a fresh restore
also fails. Neither failure changes the source. A clean import needs zero
bytes of cleanup.

## Boundaries and recovery

- `space` checks every managed object, counts logical file bytes once
  (not filesystem blocks), and traces each [cycle](daily-cycle.md) to its
  Build and projection, then Builds and pack receipts to versions and
  their source and partition hashes. All publications stay
  protected, even with no inbound reference. Snapshot identity hashes
  the canonical map of relative evidence names to file SHA-256. It does
  not depend on the mount, lock file, timestamp or redundant scratch.
- Scope is the new daily market archive: original packages, Parquet,
  versions, field-clock evidence, Build lists, rejections, pack and
  revision receipts and private daily cycle and projection files when
  present. Only numbered, digest-checked records in the cycle sequence
  are managed. Non-JSON notes there are neither copied nor deleted; invalid
  JSON index entries block the operation. Keep data roots outside workspace
  metadata (`.prajna`) for all daily operator commands. This is **not** a workspace
  backup. Legacy archives, research runs, Validation receipts, account
  ledgers, strategies and workspace settings are neither migrated nor
  deleted. No evidence or credentials go to Discovery.
- `backup` and `migrate` use the same verified copy protocol. `--to` and
  `--from` are data-root paths (relative to the shell or absolute). The
  parent must exist. Use direct owner-managed paths on a filesystem with
  private permissions, outside Git and separate from other assets. The
  operator holds the market writer lock, streams the retained objects,
  rehashes the staged copy and publishes its market directory by rename.
  `restore` additionally requires an independently retained digest. A
  digest checks integrity, not origin. Never trust an unverified archive.
- Migration is side by side. Use the new data root explicitly; for a
  setup-pinned workspace, use a fresh outer workspace with that root.
  No pin changes, implicit cutover or removal of the original. On an
  interrupted copy, leave incomplete targets alone, inspect the original
  and retry with a fresh target. On a missing reference or hash mismatch
  recover the exact snapshot, never a substitute version.
- `cleanup` only removes unreferenced writer scratch whose bytes still
  match a separately retained, verified immutable sibling. It rechecks
  both under the lock. Unique scratch, orphan publications and unknown
  directories are not cleanup targets. Do not expand this to general
  cache, evidence or age-based deletion.

Reuses the platform's writer lock, private-root checks, manifest readers
and digest plus Python's streaming copy and hashing. Single-object publication
alone cannot verify a complete set of shared references after a move.
No new dependency. Reproduce with
`scripts/test.sh tests/test_v2_daily_storage.py tests/test_v2_daily_builds.py -q`.
