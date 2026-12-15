# Fixed Discovery first evaluation (#321)

**Synthetic only, 仅探索.** An operator may narrow an existing [named
cycle](daily-cycle.md) for one fixed Asset, study and decision. This is not
an authorization to obtain data. It accepts the independent
`prajna-synthetic-fixture` / `fixture-v1` daily import, not an SDK capture,
ETF handoff, revision, real or replay package. L3 is a ceiling on reuse,
**not** a finding that a real source meets L3. All receipts exclude Formal
Validation and Shadow. No dynamic ranking, account matching, decision
qualification, total-return inference, downstream acceptance or #247 evidence.

## Reproduce through installed commands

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

## Separate fit-only permission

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

## Chain of custody

Operator-only metadata binds the current workspace reference, owner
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
