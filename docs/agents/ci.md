# CI scheduling and review

[tests.yml](../../.github/workflows/tests.yml) and the [impact selector](../../scripts/ci.py) own routing. Accept checks only for the actual tested tree, base/head, run and attempt. See [review and acceptance](review-acceptance.md) and [delivery ownership](delivery.md#execution-ownership). A local pass, old hosted run or skipped job is not a hosted pass.

## Before pushing

Start a fresh feature checkout from the current target. Run the changed entry points and their consumers, the selector tests, `ruff check .` and `git diff --check`. Preserve main-only fixes and migrate useful affected assertions. A new head, base drift, or workflow change requires checking what actually ran. Do not push directly to either target.

## PR checks

PR routing uses the target branch. Validate the expected base, head and ordered parents of the tested merge. On push, use the exact ref and complete before–after range, including changes reverted inside that range. Missing identity, incomplete history, unmapped product impact, abnormal push, or incomplete evidence cannot justify fewer checks.

| Event | Coverage |
|---|---|
| Manual full run, all-jobs rerun, or `ci:full` label | Full, including native macOS; this overrides Draft and short-branch routing. |
| Ordinary PR or push targeting `refactor/minimal` | For mapped work only: Ruff and the four-module probes plus changed tests and affected consumers. Not a release gate. |
| Verified docs-only edits | Check changed pages, whitespace, local links, incoming links to deleted pages and the affected Skill metadata. Scope by actual diff; mixed product changes are engineering. |
| Other Draft | Reviewed feedback checks only. |
| Ready product PR targeting `main`, or product push to `main` | Full gate on the actual merge or landed tree, independent of previous results. |

Opening, synchronizing, reopening, marking Ready, labelling and retargeting can change the tested event and tree. Keep `ci:full` on this cross-module delivery. Verify the checks after Ready and after landing. Never manufacture a passing result by combining jobs from different attempts, by changing protections, or by treating cancellation as success.

## Full coverage and cancellation

Verify the reviewed portable paths of all four modules on Ubuntu. The single macOS job covers the base suite including real native isolation with the required DuckDB extensions; explicitly optional cases need their separate Linux ML4T environment. Check all three ML4T test files, editable **and** wheel imports outside the checkout, rejection of retired namespaces, and Ruff. Skill checks cover the registered source and distributable files, not the retired management installer. Each lane must execute its intended cases against the same tested checkout. Check package origin, worker startup, actual test IDs, setup/teardown status, optional skips and native test coverage. An unavailable native host or missing signed extension blocks that lane. Fast checks are not a substitute.

Same-PR newer work may cancel obsolete work. Never count a cancelled or partial run. Diagnose the actual failure; after a repair, recheck the candidate and collect the applicable full evidence. A target merge requires explicit authority and an unchanged expected head. Verify the push checks and landed tree separately. Repository merge does not install or deploy the package.

The [earlier scheduler](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/docs/agents/ci.md) records the previous two-package native-shard trials, timing and rollback evidence for that version; those measurements are not results for this workflow.
