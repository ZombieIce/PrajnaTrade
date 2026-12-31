# CI scheduling and review

[tests.yml](../../.github/workflows/tests.yml) classifies the actual checkout once. PRs use their base
branch, never their head branch. Pushes use the exact full branch ref. The [#427 diagnostics](ci-stability.md),
work budgets and native macOS isolation remain in force. Older integration
pilots below describe their original workflows only.

## Before pushing

Use a clean feature checkout from the current remote target. Run the relevant
entry and consumer tests, then Ruff and the diff check. For the selector itself:

```sh
python -m pytest -q tests/test_ci_plan.py tests/test_import_boundaries.py tests/test_ci_mac.py tests/test_ci_adaptive.py -n auto
ruff check .
git diff --check origin/main
```

Group related fixes into one push. A new head invalidates prior review.
If the target moves, verify the actual merge tree and update the evidence.

## PR checks

The plan verifies the checkout and ordered merge parents. It reads the full
NUL-delimited base-to-merge diff, treating a rename as deletion and addition.
Unknown event state, incomplete identity or an empty diff cannot select a
smaller run. A parent mismatch selects full coverage. A dirty checkout or
wrong tested SHA fails the job.

| Event or change | Required checks |
|---|---|
| Rerun of all jobs, manual dispatch or PR labelled `ci:full` | Full coverage including native isolation, regardless of target or diff |
| Push to `main` | Only a verified documentation-only range gets the documentation checks below; all other pushes require full coverage |
| Ordinary PR targeting `refactor/minimal` (Draft or Ready), or push to that branch | Ruff and selected Ubuntu tests: four-module probes plus affected tests. Check changed guides and Skill instructions as applicable. Skill inventory changes fall back to full |
| Only listed Markdown guides or edits to existing Skill instructions | Whitespace and local inline links in changed pages, plus incoming links to deleted pages. Skill edits also check the actual registered files, metadata and installation |
| Other Draft | Ruff and selected non-isolation pytest, for feedback only |
| Other Ready PR, including each subsequent head | Full coverage |

The workflow listens for opening, reopening, synchronization, transition
to Ready, label additions and edits (including retargeting an unchanged PR to main). Adding `ci:full` starts a check on the current
head. Keep it applied to request full coverage on later Draft pushes.
A Ready product PR targeting main cannot use Draft or short-branch results. A docs-only change can finish
without product jobs. Skipped jobs never count as executed tests.

For pushes, verify the event's before and after commits, tested HEAD, complete
history and before-to-after ancestry. Inspect both the net diff and every commit
introduced in the range, including intermediate changes later reverted. A
created, deleted or forced ref, missing commit or empty net diff cannot prove a
docs-only push. The same document checker uses the exact before commit and
checks incoming links to deleted pages. No event path filter or manual list of
the last commit's paths can substitute for that proof.

The short branch is not a release channel. Its quick run probes Data contracts,
Factor returns, Engine portfolio rules and the App's personal dataset CLI
boundary, plus package import boundaries. Add reviewed path-to-consumer impact groups and directly changed test
modules, including unchanged affected consumers. Account for known additions,
deletions and both sides of renames, and retain all obligations across the
pushed commits. Unknown source or shared test-harness changes, non-regular file
changes or missing mapped tests require full coverage; filename resemblance is
not an impact mapping. The fast runner rechecks the event selection before running, collects the selected non-isolation
IDs independently and reconciles them with actual results. This is *not* the
full V1/V2, optional dependency or macOS gate. If a mapped module cannot supply
the expected coverage, the job fails; never treat its omitted cases as passes.

Before each refactor batch, review its exact entry points, shared dependencies,
and consumers. Reuse impact groups and extend the reviewed mapping in the same
batch, with failing-then-passing checks of unchanged consumer selection and
its actual execution, plus negative cases. List actual selected tests, reasons
for full fallback, and any outstanding mapping work. Keep unknown impacts full
and reject insufficient evidence; do not leave known routine changes on full
indefinitely. The quick time target applies only to mapped routine changes.
The initial #472/T1 combination of shared reads/writes, install and CI changes
and adapter retirement requires one complete check on its exact combined head,
not a short-branch exception. The final integration into main also requires the
existing full gate.

Draft selection uses reviewed impact groups and core import and contract
probes. Unmapped changes get those core probes. File names alone cannot
establish marker or optional dependency ownership. CI changes include
selector and native scheduling tests. Skill inventory changes require full
coverage even on Draft. Main Ready product PRs and forced runs
keep all six public results. The base Ubuntu job installs `.[test,daily]` and runs all non-isolation
tests. The existing ML4T check installs `.[test,ml4t,daily]` separately and
uses `scripts/ci.py ml4t --extras-only` for the retained research module. Both
prepare and load the daily extensions with `scripts/ci_daily.py` before testing.
Check the module and its exact IDs, not a second run of the base suite. Editable and wheel imports
run in fresh environments outside the checkout. Ruff checks the repository.

* Require a nonempty report, successful process exit (including teardown),
  real Discovery isolation, base boundary checks and the ML4T research extra on
  their respective lanes. Distinguish explicitly listed platform/optional skips
  from passed IDs. For every eligible plan (also during shadow full), independently
  collect the mapped files with the lane marker and no `PYTEST_ADDOPTS`. Require
  each assigned module to collect tests on the right lane(s), then reconcile
  exact IDs against JUnit, including counts and duplicates. Check
  `mapped_ids_sha256`, pass digest and skips separately: a skip is never a pass.
  Allow the known ML4T research collection skip only for a missing optional
  stack on base/macOS. On Linux fast and ML4T, only two native macOS cases can
  report `pytest.skip`: the registry bootstrap simulation and the Python factor
  dependency-closure/payload guard. Require each exact ID and reason, not a
  reason prefix, xfail or missing report. Each assigned module still needs a
  passing case on its lane. Both are non-isolation tests: the
  hosted macOS isolation lane does **not** cover them. Check them separately
  on native macOS via `python -m pytest -m 'not isolation' tests/test_v2_python_factor.py tests/test_v2_strategy_registry.py`.
  Missing, skipped or clipped mapped coverage outside those exceptions fails the job.
* Independent feature review, public entry validation, these six successes and
  any further actual required checks must hold for the candidate and current
  baseline. Failure, cancellation, skip, neutral or absent evidence is not green.

## Native isolation (#346)

On full runs the stable `pytest (isolation, macos)` result is a Linux
evidence check. All isolation test execution stays on macOS. Check the
native producers as well as the six stable results. Internal shard jobs
are intentionally skipped only when the planner itself ran the tests.

On macOS, each execution through the native isolation probe gives pytest
a fresh child of a private temporary directory under the system temporary
root at `/private/tmp`. The parent is unique per probe and removed on exit.
Only synthetic fixture paths are shorter. Ancestor observations, worker
separation, budgets, collection, assignment and observer storage are unchanged.

* For full first attempts, including `ci:full`, `mac_plan` independently
  collects every isolation ID. The pinned calibration in
  `.github/ci/mac-weights.json` is the same 303 timing hints as the
  [paired trial](https://github.com/ZombieIce/PrajnaTrade/pull/407).
  New IDs get the median known weight. Only scheduling uses these hints.
  Two fresh standard Macs (`mac_a` and `mac_b`) each run one disjoint part.
  No duplicate full run is needed. Compare actual assigned IDs on every
  worker, JUnit results, collection skips, all three phases, the native
  sentinel and the union against the original inventory. Both job receipts
  carry the same attempt, plan and candidate binding. Job outputs pin file
  digests independently of the three-day artifacts. Read per-shard JUnit
  pass digests and the combined digest of hashed pytest node IDs separately.
  Keep CPU counts in the evidence. Standard Macs can expose different counts.
  Exact coverage is still required. Performance comparisons still require
  identical hardware and overlapping execution.
* A missing, failed, expired, stale, corrupt or cancelled producer cannot
  give a successful aggregate. An independent sibling may finish. Never
  replace a red shard with a passing test subset. Recover by rerunning
  **all jobs** on the fixed candidate. A new attempt runs the original
  full suite on one Mac. A failed-jobs-only attempt cannot reuse old shards.
* For operational rollback, set the Actions variable `PRAJNA_MAC_MODE` to
  `single` before starting a new run. Any nonempty value forces the original
  full Mac lane. Unset it to restore the default plan for future first
  attempts. Do not change a running candidate or its required checks.
  Revert the workflow change through a reviewed PR for a permanent rollback.

## Full coverage and cancellation

The [PR event list](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request)
and [workflow concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
apply to all PRs. New first attempts supersede previous first attempts
of the same workflow and PR, including labelled runs. Main pushes and
manual retries use distinct run and attempt keys so an old retry cannot
cancel the latest PR run.
Do not rerun an obsolete head. Check the latest head, base, merge tree,
run and attempt before accepting evidence. Ordering is not guaranteed.
A cancelled or incomplete run cannot supply checks for the replacement.

For recovery rerun **all jobs** on the current candidate. Require the plan,
six existing public results, complete base and native coverage and the
ML4T research module on the same attempt. A failed-jobs-only rerun, a Draft subset
or stale shard receipts cannot establish full coverage. Review the actual
main regression separately.

Record PR/base/head, **actual merge SHA** (`tested`), workflow ref/SHA and file
digest, run IDs/attempts, runner image/OS/arch, Python and package fingerprint,
selection and per-lane passed-ID digests/skips. Compare against checkout and job
logs. Only reuse identical complete successful evidence for the same tested SHA,
baseline, workflows, environment and coverage. Missing metadata is not a match.
The API's PR head alone is insufficient. The exact receipt checks the
tool path, actual source bytes and modes, index, and extra inputs before any
test and rechecks after. Failed boundaries or drift never emit a successful
coverage receipt. The ML4T probe pins the executed child interpreter to the
fingerprinted Python. Local probes without `GITHUB_SHA` mark
`source_verified=false`: they are not reusable CI evidence.

All three pytest probes emit `skip_details`, one [type, reason category] pair
per `skipped` ID in the same order, including unmapped full runs. Never log
the raw JUnit skip message, text, arbitrary type or path in the receipt.
Only the exact public IDs in the lane inventory may appear as skipped:
the missing-ML4T research collection entry on base/macOS, and on Linux the
two native-only cases, four explicit container tests and four fixed legacy
ETF parameter combinations. The non-isolation fast and ML4T lanes also
check the eleven fixed synthetic cases in `test_v2_shared_pinned_sdk.py`
whenever the module is in scope. If both the BaoStock module and distribution
are absent, every case must have an exact `pytest.skip` / `missing_baostock`
record. With the pinned extra installed, all eleven must pass. A partial set,
a mixed outcome or an inconsistent installation blocks the receipt. The
macOS isolation lane has no SDK exemption. A missing-extra receipt gives no
SDK coverage. Release evidence still requires a separate installed
`.[test,source]` run of the module using its synthetic transport.

No arbitrary parameters, other collection IDs,
empty, duplicate or overlapping passed/skipped IDs. Reject unsafe evidence
without printing the offending skip ID in the receipt. Compare **by ID**, not
execution order. Collection skips have no pytest type (`untyped`). These observations
do not authorize any additional skip. An `unknown`, missing or differing detail
blocks pilot equivalence and release evidence reuse even if pytest succeeded.
Past ID-only receipts have **no** observed reason or type; never backfill them
from the current code or a later run.

The verifier separates these public receipts from the pytest transcript.
Its execution forwards neither child stream: test names can occur in timings,
warnings, tracebacks and test output before validation. Independent collection
stdout is consumed privately with an 8 MiB in-flight byte limit and a 120-second
deadline in a dedicated POSIX process group. Overflow or timeout stops only that
group and reaps its leader before returning a failure. EOF alone is not
evidence of completion: the leader must be observed exited but not yet reaped,
with no additional member in its owned process group. An unverifiable group
or remaining member blocks the receipt. Collection must be newline-terminated
UTF-8 and its single reported count must match the list. Unreadable or missing evidence stays red. Public process
telemetry contains the phase, ordered argv digest (only the generated JUnit
path is normalized; the interpreter stays bound), coarse elapsed time and
exit code. The first failing JUnit case carries the SHA-256 of
`classname::name`. Match that digest to a local JUnit report on the same
candidate. Keep detailed local failure diagnostics private. On Linux only, a
previously unclassified error may get a fixed value, type, lookup, attribute,
arithmetic, I/O or runtime hint. The verifier recognizes exact approved JUnit
exception types; only when no type is supplied does it consider an exact
leading pytest exception token. Unknowns remain unknown. A hint is not a
root-cause finding and never changes the exit, receipt or retry decision.

On failure record the first failing job, step/test and affected paths on
the PR and capability issue. Mirror in #317 before first integration.
Pause affected merges. For unknown impact pause all merges relying on
that baseline. Prioritize a reviewed repair and a full regression.
Independent development can continue.
High risk and formal candidates require independent Standards and Spec
reviews on the same SHA. Apply [W7](review-acceptance.md) for #317 after
#247 and #297. The remaining user decisions are #273 and #316.

## Integration rollout history and rollback

The following #317 drills describe the earlier three-workflow policy. Use the current PR checks above for delivery.

The activation sequence below documents the integration pilot. It is not
an extra gate on ETF delivery. Verify the actual workflows in the target
branch before applying any recovery instructions.

1. Leave all six existing jobs full during the #329 tool delivery. In approved
   isolated experiments compare low/high/unknown changes against actual full
   results and validate failures, recovery, stale cancellation and frozen replay.
   Review and run full CI on the exact current #329 merge candidate; historic
   experiments alone cannot sign it off.
2. Only after the acceptance above and an independently reviewed cold L1
   comparison and rollback drill, consider a separate reviewed policy change
   to modify concurrency or connect the selector and change `ENABLE_L1`.
   Apply these prerequisites to both changes even when delivered by separate
   PRs. Each policy change itself must run full. Verify the next #317 full run and first eligible
   feature run. Record measured costs in #327; no estimated times as successes.
3. Suspected omission or cancellation error: freeze affected merges, require fresh
   full evidence and revert the entire policy PR in a reviewed full-CI PR.
   For a merge commit use `git revert -m 1 <policy-merge-sha>` on a new
   feature branch. Restore all three concurrency blocks, job commands, plan
   tests, docs and selector flag together. Reverting only the final selector
   commit leaves the scheduling changes in place.
   Verify all six checks and #317. Any change to
   repository protections needs separate user confirmation.

### Hosted acceptance drill for policy changes

Coordinate with the project owner/scheduler before creating any disposable
branches, jobs or PRs. Use dedicated, never-merge PRs targeting a disposable
overlay of a frozen reviewed baseline, **not** ordinary business PRs. Do not alter protections,
push to integration, change #317 or consume data/Validation. If a safe drill
is unavailable, keep full checks and mark the evidence outstanding.

For the isolated scheduling drill only, substitute the disposable base for
the integration base in the concurrency predicate and its contract test.
Verify that this is the only predicate difference. Keep live checks unchanged
until independent review and acceptance. To roll back grouping, restore the
three workflow concurrency blocks and their contract test from the prior
baseline via a full-CI PR. Recheck both the PR and #317.

1. Capture base B and #317's current run IDs and attempts. Start an independent
   low-risk sibling PR S (README change); record its job IDs. Open disposable
   PR D with a mapped leaf change H1. As soon as jobs start, push H2 to D with
   a second leaf. Record created/start/completed times, attempts, concurrency
   keys and final conclusions by workflow/PR for H1, H2, S and #317. Require
   evidence of same-PR supersession and **no** cross-cancellation. If there
   was no overlap or no observed cancellation, the drill is inconclusive.
2. For **each** of the six lanes capture the checkout log and recorded tested
   SHA M. Resolve the Git object (e.g. `gh api repos/ZombieIce/PrajnaTrade/git/commits/$M`)
   and verify ordered parents [B, H], not just the API head or a later merge
   ref. Compare the selected IDs against the same run's shadow full results,
   including omitted files and skips. If the baseline moved, stop the
   comparison and start a fresh candidate. Do not count stale results.
3. GitHub [concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
   does not guarantee ordering. If H2 instead disappears or gets canceled,
   **block**, even if H1 succeeds. Recover only with completed full evidence
   on the exact H2 event/checkout, all workflows and the original B. A
   [rerun](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)
   uses the original SHA/ref. It cannot refresh a changed baseline. Only
   workflows with the active attempt guard request full automatically.
   Verify the actual scope before counting a replay as full. If exact recovery is impossible, discard the result and
   submit a fresh full candidate through the normal gates.
4. On D collect separate complete runs for a high-risk contract comment and
   an unknown inert file, each relative to B. Both must select full. In a
   dedicated negative revision add one hermetic failing test, confirm nonzero
   job/workflow and first-error reporting, then repair via a new revision.
   Require a complete six-check recovery before interpreting results. Do not
   inject failures into #317 or claim this proves real L2 recovery there.
5. Report run links, SHA/parent checks, q/i/r/t and summed raw runner minutes
   using the [baseline](ci-baseline.md) definitions. Distinguish full shadow
   timing from actual selected-lane pilot timing. To measure the latter before
   activation, run a separately approved non-gating comparison on the exact
   same throwaway candidate with the full gate intact. Record missed tests,
   costs and unmatched conditions. Keep unmeasured rows open. Close disposable
   PRs without merging after evidence capture, coordinated with the scheduler.

**Fixed-candidate proof.** A bare `pull_request` workflow listens to opening,
synchronizing and reopening by default, not to a later label change. For a
real `ci:full` experiment, capture the label in the *launch event*, verify
`execute=full` with the actual tree, and observe that the exact fixed run
survives supersession of ordinary candidates. A UI label added afterward or a
rerun alone cannot pin it. See the [GitHub event rules](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request).
Even with `cancel-in-progress: false`, the default single pending slot can
replace a queued run sharing its group. Verify a distinct protected queue
namespace and sibling survival, not just the absence of running cancellation.
See the [GitHub concurrency rules](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).
A disposable surrogate can check the scheduler mechanics only. It does not
prove real label admission or six complete fixed checks; these remain separate
from shadow-tool delivery.

### Exclusive public legacy Grant group (paired native runs)
Both paired routes keep the two runner limit and the pinned split. The runner
called Mac A takes the original bucket containing the declared public
`test_installed_legacy_owner_keeps_the_exact_frozen_five_to_thirteen_cut[isolated]`.
It runs that case alone with one xdist worker (H), then its remaining cases
with the original worker cap (A). Mac B runs the other original bucket (B).
The single, selected and preflight-drift full/idle routes do not use this
schedule. A group failure does not trigger a route change or retry.

The plan, tested tree, runner identity, attempt, group order, exact assignment
and command bind the three group receipts. Group JUnit, each worker's
collection, skips, setup/call/teardown and native sentinel remain mandatory;
all three nonempty groups must pass and their disjoint union must equal the
independent full collection. The two serial invocations share the original
pytest arm deadline. The original per-command 300 s budget and audit are
unchanged. A measured 156.89 s local run of this public case motivates the
experiment; it neither identifies an unnamed hosted timeout nor establishes
hosted throughput or success.
