# Cloud and Mac handoff

## Pick up work from GitHub

Read [#218](https://github.com/ZombieIce/PrajnaTrade/issues/218) for order,
[#414](https://github.com/ZombieIce/PrajnaTrade/issues/414) for business rules,
[#350](https://github.com/ZombieIce/PrajnaTrade/issues/350) for delivery and
the [capability guide](../CAPABILITIES.md) for shipped behavior. Check current
main, the owning issue, dependencies and open PRs. Ask for a decision only
where scope or authority remains unclear.

Use the owning issue body for current state. Before starting, check the owner,
permitted actions and conflicting edits. Distinguish proposed work from an
accepted assignment. Preserve history, acceptance criteria and native
dependencies. A label, an old comment or a previous approval cannot assign
the next task. Link a PR with `Refs`. Only create an issue for a distinct,
authorized need. Do not mirror the queue in another tracker.

Use the GitHub connector or `gh issue view NUMBER -R ZombieIce/PrajnaTrade`.
For authorized updates, use the connector or `gh issue edit` after rechecking
the current body. Without read access, work from the user's sanitized brief,
mark live state unverified and defer actions that require current ownership
or base verification. Without write access, put the following sanitized record
in the PR description if possible and at the end of the reply. The authorized
writer reconciles it with the live issue before posting. Mark it pending until verified.

## One handoff on the owning issue

Apply the [eight checks](delivery.md#assignment-checklist) at each assignment,
handoff, resumption and acceptance. Reuse the same issue record and update
only what changed.

- **Scope and owner** — user outcome, current owner and work location, exact
  base, reusable evidence, affected files, permitted actions and stopping point.
- **Result** — PR or commit, tested revision, checks and failures, timing where
  relevant. Distinguish hosted checks, installed build, real acceptance and activation.
- **Next** — remaining gap, responsible person, trigger and pass condition.
  For **个人研究**, state any change in steps or waiting, ingestion versus run
  work and what remains unverified.

## Where to run

**Cloud.** Use the selected PrajnaTrade checkout for public research, planning,
code, documentation, reviews and synthetic tests. The project lead handles
documentation and Dot coordinates product work under [delivery rules](delivery.md).
Use the existing [delivery instructions](../../.agents/skills/prajna-deliver/SKILL.md)
directly when automatic discovery is unavailable. Keep setup in the named
environment. Reuse its installed tools. On a clean writable Linux checkout
without a virtual environment, run `python3.12 -m venv .venv` followed by
`.venv/bin/python -m pip install -e '.[test]'`. Verify the base and run the
affected portable tests. This example checks visibility.

```sh
git rev-parse HEAD
git status --short
.venv/bin/ruff check .
.venv/bin/python -B -m pytest -q -n auto -m 'not isolation' tests/single_engine/test_visibility.py
```

Use disposable synthetic stores. If `ducklake` or `sqlite_scanner` is missing,
run `.venv/bin/python -I scripts/ci_daily.py` where download and installation
are allowed. Otherwise report affected cases as untested and continue independent
checks. Verify those cases in a full [CI run](ci.md), including the native
`pytest (isolation, macos)` lane for isolation tests. Check links and whitespace
for documentation-only edits.

**Mac.** The existing operator handles authorized market intake, private strategies,
real backtests, protected Validation, installation, rollback and live Shadow work.
Keep private records, paths, credentials, strategies, positions and raw logs local.
Never sync the parent research workspace. Return only a sanitized conclusion,
tested revision, scope, discrepancy and next action. If the cloud cannot access a
local input, continue with a synthetic case and leave the real check to its owner.
Do not duplicate a collection or a schedule.

For a Mac report to Cloud, replace real tickers, parameters and paths with
synthetic examples. Omit private strategy details, net asset values and raw logs.

```text
Command and flags (sanitized)
Smallest synthetic inputs and sequence
Observed behavior or sanitized error
Expected result and pass condition
```

**Release.** Verify the reviewed commit and CI against the actual target. Record
the merged revision and regression separately. Ready, merge, release and activation
each need explicit coverage in the user's authorization. A deployment decision
does not follow from passing CI. Active research keeps its original entry points
and rollback until an authorized change.
