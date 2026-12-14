# #218 CI scheduling and review

**Rollout: shadow only.** A mapped plan is **not** a successful run.
`scripts/ci.py` reports what L1 would select but still executes **all** tests.
No branch rules, release authority or business dependencies change. See the
[observed baseline and pilot matrix](ci-baseline.md). The 1 / 2–5 / 10–20 minute
L0/L1/L2 goals are observations to measure, never timeout or test-count budgets.

## L0: before pushing

Use a clean feature worktree based on current `origin/codex/issue-218-v2`.
Install Python 3.12 and `.[test]`. Run the relevant public entry/consumer tests
first, then Ruff and diff checks. For the selector itself:

```sh
python -m pytest -q tests/test_ci_plan.py tests/test_import_boundaries.py -n 2
ruff check .
git diff --check origin/codex/issue-218-v2
```

Group related fixes into one push. Run the independent feature review and
unblocked work in parallel with CI. A new head invalidates prior review.
If the target moves, reconcile the actual merge result, rerun affected checks,
and refresh the review when behavior or evidence changes. Do not push straight
to integration or main.

## L1: integration feature PRs only

Three workflows retain all six job names and no trigger path filters:

* `pytest (fast, ubuntu)` (base), `pytest (isolation, macos)` (real OS boundary),
  `fast suite with ML4T research dependencies` (optional stack).
* `Python imports (editable)`, `Python imports (wheel)` always use fresh venvs,
  install and import outside the checkout with `-I`; cache pip downloads only.
* `ruff` always checks the repository.

Inspect the JSON before each job's checks. To reproduce the **plan** from the
exact checked-out GitHub merge in an isolated worktree with full history:

```sh
GITHUB_EVENT_NAME=pull_request GITHUB_BASE_REF=codex/issue-218-v2 \
CI_BASE="$BASE_SHA" CI_HEAD="$PR_HEAD_SHA" GITHUB_SHA="$TESTED_MERGE_SHA" \
python -I scripts/ci.py plan
```

It verifies both ordered parents, that base is an ancestor of head, and that
the tested tree matches the candidate. The entire base→tested diff is read with
NUL delimiters; renames become delete+add. Only regular edits on the closed
`LEAVES` list can qualify. `changes` explains each file; `selected` is the union
of its owners, consumers and always-on probes; `omitted` lists other test files
(no matching impact group). The marker still separates macOS from Linux.
Check `execute`, not just `eligible`. The three non-pytest checks never narrow.

* Source indicator diagnostics include historical versions, fields, universe
  and factor consumers. Universe and factor checks include downstream plans,
  registry/operator tests, ML4T and decision contracts. Skill changes add setup
  and relevant strategy, validation, shadow or data coverage.
* Contracts, version writers, engine, permissions (including universe analysis),
  isolation, dependency manifests, CI, test helpers, structural changes and
  unmapped edits force full. So do stale ancestry, incomplete Git access,
  empty diffs and missing mapped tests. A checkout SHA mismatch is a hard error.
  Treat semantic risk in a mapped leaf as full too: set `ci:full` **before**
  opening or synchronizing the PR, if available. Labels alone don't trigger runs;
  require fresh evidence with `execute=full`. Without it, do not merge.
* Require a nonempty report, successful process exit (including teardown),
  real Discovery isolation, base boundary checks and both ML4T extra modules on
  their respective lanes. Distinguish explicitly listed platform/optional skips
  from passed IDs. Unexpected omissions require full investigation before merge.
* Independent feature review, public entry validation, these six successes and
  any further actual required checks must hold for the candidate and current
  baseline. Failure, cancellation, skip, neutral or absent evidence is not green.

## L2 and L3

`pull_request` on #317 runs every integrated update in full, including Draft.
No duplicate integration push trigger. Keep main push and other PRs full.
Concurrency keys isolate workflows and PRs; only first-attempt ordinary PRs
share a key with superseding commits. #317, ci:full, main and reruns have run/attempt
keys. Freeze integration while reviewing a stage. For an exact full replay,
use `gh run rerun RUN_ID` for **each** of its three original full runs (not
`--failed`). A replay of a selected run is not a full run. If a run expired or
the SHA is unavailable, obtain fresh full runs and review the new candidate;
never substitute today's branch tip for a historical result.

Record PR/base/head, **actual merge SHA** (`tested`), workflow ref/SHA and file
digest, run IDs/attempts, runner image/OS/arch, Python and package fingerprint,
selection and per-lane passed-ID digests/skips. Compare against checkout and job
logs. Only reuse identical complete successful evidence for the same tested SHA,
baseline, workflows, environment and coverage. Missing metadata is not a match.
The API's PR head alone is insufficient.

On failure, record the first failing job, step/test and affected paths in the
#317 index and review ticket. Stop affected merges immediately; if impact is
unclear, stop all merges relying on that baseline. Prioritize a reviewed repair
PR; independent development can continue. Resume only after full regression of
the repaired candidate. No stage unlock until cross-module acceptance and two
independent Standards / Spec reviews agree on that same SHA. Keep #247, #273,
#297 and #316 as human decisions. #317 remains Draft through #316.

## Activation and rollback

1. Keep shadow full during comparison. For low/high/unknown PRs compare selected
   tests and omissions against the actual full results. Record failures, recovery,
   stale cancellation, frozen replay and timings per the baseline matrix.
2. Only after acceptance, full CI, independent review and integration of #327,
   use a separate reviewed policy PR to change `ENABLE_L1` and update the
   shadow assertion in `test_ci_plan.py`. This change itself forces full. Verify
   the next #317 full run and first eligible feature run. Record measured costs
   in #327; no estimated times as successes.
3. Suspected omission or cancellation error: freeze affected merges, require fresh
   full evidence, restore shadow via a separate full-CI PR (or revert the CI PR
   if the wrapper is suspect), verify all six checks and #317. Any change to
   repository protections needs separate user confirmation.
