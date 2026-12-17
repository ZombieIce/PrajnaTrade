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

## Native synthetic fixed ETF cycle (#227)

This separate operator entry accepts only the recorded #355 native three-ETF
release, a current workspace-local #226 authorization and the metadata-only
[cycle Build reference](daily-build.md). No Review, raw path, general Research
Build or fixture import can stand in for those references. First use
`prajna-data build-daily --research-grant "$grant" --cycle-reference` with the
authorized symbols, fields, interval and cutoff. Then:

```bash
prajna-data cycle-daily --workspace "$ws" --name basket --build "$build" \
  --research-grant "$grant" --warmup 2
prajna-data project-daily --workspace "$ws" --name basket --cycle "$cycle" \
  --research-grant "$grant"
```

- The decision clock stays Shanghai 15:31 on the original day. Calendar
  dates are reconstructed from authenticated status partition metadata and
  must match the original #355 calendar digest. Any mismatch fails closed;
  the calendar is not loaded from market payload or inferred from price
  rows. The planner inspects only the eligibility of the prefix needed to
  find the first common anchor. All requested fields must qualify for all
  basket members on the first common session. For a new ETF historical
  Discovery cycle requesting close, open and suspension status, once that
  priced anchor exists, a verified full-day halt with a usable prior close
  may preserve the warmup or be the first scored date after warmup. Every
  gap on that date must be covered by such a halt. It is an observation and
  valuation date, not an executable opening for the affected symbols.
  Unproven gaps cannot qualify, and existing frozen windows never move.
- The post-anchor calendar is split once, 70/30 by floor. Later evidence
  gaps remain on the calendar, separately marked by field and date inside
  Discovery. No common start reports missing fields without issuing a
  cycle. The operator can see the new Validation date bounds and count,
  but not Validation observations or individual protected dates.
- Retrying the same authorized cycle returns its frozen references. Equal
  calendar bounds may be reused under a different current approval whose
  fields and purpose qualify at the existing anchor. Changing parameters
  does not resplit that window. A new request that would put an already
  protected date into warmup or Discovery fails without disclosing those
  dates or unrelated cycle identities. New native Validation may not make
  earlier frozen warmup/Discovery dates inaccessible either. Both writers
  check this shared protection domain under the same market lock. Legacy
  verification must open the complete source object, not just the selected
  day rows; it fails closed before reading a source whose recorded span
  crosses native protection. A new native boundary likewise cannot prevent
  a previously authorized legacy whole-source verification. A revision
  is a distinct source identity; it never moves an existing split.
  Synthetic overlap counts only prior records for the current owner and
  exact authorized scope. For personal real price research, the subject is
  the same fixed three-ETF basket: count prior real cycles of this physical
  workspace whose protected sessions actually overlap, even after a field
  change, grant renewal or version extension. Never mix synthetic and real
  histories or disclose another owner's dates, IDs or counts.
- Native `cycle-daily` reports `validation_overlap_status: "known"` and an
  integer `validation_overlap_count` for the current generation and its
  verified predecessors. Each prior cycle counts once, not once per day.
  Only the active setup chain back to initial setup is in scope. Earlier
  branches, restored copies and unrelated workspaces are not inferred
  from paths or shared storage. An unbound legacy upgrade, missing or
  invalid snapshot, or partially verified chain means `"unknown"` and
  `null`, not a partial total or zero. A later upgrade cannot backfill a
  missing binding. Neither zero nor unknown proves an independent sample
  or a completed Validation.
  Retrying a name with the same current grant returns its recorded result.
  For older records without status, only the operator display is corrected
  from the original index prefix; the stored record, ID and cut never change.
  Upgrade history authorizes no grant, Build, projection or report access.
- Build registration and cycle creation are metadata-only. The cycle and
  reusable projection cache bind the original evidence, exact grant,
  physical workspace, date boundary and current source restrictions, but
  contain no market values. The native reference is inline in one atomic
  cycle record, so a refused declaration cannot leave a separate orphan
  reference. Native operations hold the market lock and then the owner
  grant lock. Cycle declarations then hold the setup state lock through
  publication. Revocation takes the owner then setup locks. Current grant and
  source deadlines are checked at the same observed time immediately
  before cache-file opens and the atomic publication. An admitted open or
  atomic write linearizes at its current check, not at process startup.
  Revocation cannot undo bytes already read while authorized. The projection
  may narrow dates/fields/symbols without changing the cut, but only if entire
  selected physical objects are authorized. It returns only Discovery and
  necessary warmup. It does not open Validation Parquet, raw SDK/source
  packages, or unauthorized physical partitions. Whole-object checksum
  reads are not column-byte isolation; the acceptance sentinel audits
  Python file opens, not syscalls or Arrow internals.
- Both the market evidence and actual receipt/queryability clocks remain
  intact. Any L3 content stays explicitly Discovery/exploration-only, with
  its assumptions and limitations on returned rows. The cached broad
  projection's exploration restriction is inherited even on a narrower
  slice. The entry preserves the existing original-day 15:31 policy and
  does not implement next-open execution. Unknown evidence does not become
  L3. The release pins the exact version and its available correction or
  withdrawal evidence; it does not reconstruct a complete historical
  version chain or verify a real source. Nothing here allows Formal
  Validation or Shadow.

**#321 follow-up, not implemented here:** use a distinct least-authority
handoff over an independently current cycle and its already frozen Discovery
projection. A cycle ID or cache digest is not permission. The data here are
decision inputs, not executable future labels or fit authority. A future
consumer must obtain the separate fit grant, prove endpoint maturity within
Discovery and never re-read the source lake or protected partition. This
entry does not launch workers or issue label windows.
