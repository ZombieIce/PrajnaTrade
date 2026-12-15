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

## Fixed ETF rehearsal (#227, offline synthetic only)

Use a fresh, independently authorized `cn-daily-v1` fixture with
`private_research_and_archive` scope. This exercises the **single-version**
research route, not real-data acceptance or the [review-only ETF handoff](daily-build.md).
A review Build cannot open a cycle; a digest, a review grant or an old
cache entry is not research authority. Do not convert review payloads
into research imports.

With the test extra and console scripts installed, run from the checkout.
Substitute each operator result's ID in the next command:

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
PYTHONPATH=tests python -c 'import json; from test_v2_etf_cycles import synthetic_basket; print(json.dumps(synthetic_basket()), end="")' > "$ws/fixture.json"
prajna-data import-daily --workspace "$ws" --expect-data-kind synthetic \
  --file "$ws/fixture.json" --sha256 "$(shasum -a 256 "$ws/fixture.json" | cut -d' ' -f1)"
prajna-data build-daily --workspace "$ws" --version <version_id> \
  --symbols 511260 513300 518880 --fields etf_close etf_volume suspended \
  --start 2026-11-24 --end 2026-12-10 --as-of 2026-12-10T16:00:00+08:00
prajna-data cycle-daily --workspace "$ws" --build <build_id> --name basket \
  --warmup 2 --fields etf_close suspended
prajna-data project-daily --workspace "$ws" --name basket --cycle <cycle_id>
```

- 518880 lists Nov 25. Warmup Nov 25–26 leaves ten sessions: seven
  Discovery (Nov 27–Dec 7), three protected (Dec 8–10). The Dec 2
  15:31:01 close is late, and Dec 3 has no rows. Both sessions stay
  in the calendar. Expect 23 closes and 24 suspension flags including
  warmup, no volumes or protected dates.
- For #320/#321 reuse the checked projection above, not a second split.
  Add `--label-from 2026-12-02 --horizon 1`: the input window stops at
  the gap, not the next quote. Dec 7 as origin must fail. Neither case
  produces an executable label. Pass only the isolated grant to researchers.
- Run `scripts/test.sh tests/test_v2_etf_cycles.py tests/test_v2_etf_builds.py -q`
  on macOS for the review fence, wrong grant/cache rejection, independent
  names with shared projection, revision with an earlier listing, and
  isolated read/write boundaries. No real local, online, manual or
  Formal Validation result follows from this rehearsal.
