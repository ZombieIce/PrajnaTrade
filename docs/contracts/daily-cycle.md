# Named daily research cycles (#227)

Use the [offline synthetic Build](daily-build.md) with both securities,
`volume etf_close st suspended` and the same workspace. **Trusted operator
only**: the first result includes the protected calendar. Choose a new
name only for an intentionally separate cycle.

```bash
prajna-data cycle-daily --workspace "$ws" --name pilot --build <build_id> \
  --symbols 000066 --fields volume
prajna-data project-daily --workspace "$ws" --name pilot --cycle <cycle_id>
prajna-data project-daily --workspace "$ws" --name pilot --cycle <cycle_id> \
  --label-from 2026-11-25 --horizon 1
```

- Expect Discovery Nov 25–26 (volumes 100 and 0). Nov 27 is an open gap
  in Validation, not a skipped session. Move the label origin to Nov 26:
  exit 2 with no rows. A window selects inputs through its endpoint,
  not a return, a filled observation or a license to train on a future label.
- Repeat the first command: same cycle, no resplit. Change only the name
  to `second`: different cycle, same authorized projection, Nov 27 overlap
  reported. This is a separate record, **not** independent evidence.
  The operator sees overlaps against all prior daily cycles of that data
  kind in this store, including protected days now in Discovery or warmup.
  These are calendar intersections, not a claim of actual Validation use.
- Reusing a name with a changed Build, clock, warmup or selection fails.
  To study a revision or increment, use its exact Build and a new name.
  Restore damaged source, Build or projection bytes; no substitution.
  No data fetch, strategy execution, Validation or debit occurs here.

## Frozen grant

Names are store-wide, lower-case ASCII, up to 64 letters, digits, hyphens
or underscores, beginning with a letter. Build bounds apply by default.
Use the same narrowing flags as `read-build` to grant only needed symbols,
fields, dates and availability. Every selected field must apply to some
selected security; each security needs at least one applicable field.

For the current **fixed** Build, require all applicable fields together at
the first decision and on `--warmup N` consecutive preceding open sessions
(default 0). Require non-null values with declared availability by the
same session's `--signal-cutoff` (Shanghai HH:MM, default 15:31). A correction
or backfill with recorded collection must also have arrived by that cutoff.
Omit only late fields; do not backdate them or drop unchanged timely fields. Use settled market sessions through the
selected cutoff, not a union of quotes. Preserve later missing sessions.
Split the post-warmup calendar once at floor(70%); both sides must exist.
The Build does not yet represent dynamic historical membership. These are
unassessed research inputs, not strict PIT or forward evidence.

## Isolation and reuse

The trusted orchestrator calls `freeze_daily_cycle(data_root, name, build_id, ...)`
in `prajna_core.data.daily_cycles`. Only it can resolve the name plus exact
cycle ID via `read_daily_projection`. Neither ID is a bearer credential.
A full grant match reuses the cut and checked projection; identical
Discovery content can share storage while every cycle keeps its own
authorization. Recheck Build, source, selected partitions and projection
digests even on reuse. Never grant the cache or library to a worker.

For isolated Python research, use `run_daily_discovery(data_root, name,
cycle_id, source)`. It stages only checked Discovery JSON as
`Path(DEV_SNAPSHOT) / "daily.json"` in a temporary read-only grant for the
existing macOS launcher. Only process output survives. No operator paths,
Build IDs, Validation details, SQL or full-calendar queries. No unsandboxed
fallback. No change to existing strategy execution or older receipts.

No new dependency. Reuse the cycle index, overlap logic, Build selectors,
market archive, split arithmetic, PIT and Discovery launcher. The old
strategy-bound projection cannot bind a strategy-free daily field grant
or retain market-wide gaps. Reproduce offline with
`scripts/test.sh tests/test_v2_daily_cycles.py tests/test_v2_research_cycles.py -q`
on an isolation-capable Mac. Elsewhere use `-m "not isolation"` and report
that boundary separately.
