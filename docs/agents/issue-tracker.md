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
environment. From the checkout, verify the base and run affected tests, for example:

```sh
git rev-parse HEAD
git status --short
.venv/bin/ruff check .
.venv/bin/python -B -m pytest -q -n auto tests/single_engine/test_visibility.py
```

Use disposable synthetic stores. Match tests to the actual change. For documents
check changed links and whitespace. [CI](ci.md) handles the applicable installation,
ML4T and native macOS checks. A Linux run cannot certify native isolation.

**Mac.** The existing operator handles authorized market intake, private strategies,
real backtests, protected Validation, installation, rollback and live Shadow work.
Keep private records, paths, credentials, strategies, positions and raw logs local.
Never sync the parent research workspace. Return only a sanitized conclusion,
tested revision, scope, discrepancy and next action. If the cloud cannot access a
local input, continue with a synthetic case and leave the real check to its owner.
Do not duplicate a collection or a schedule.

**Release.** Verify the reviewed commit and CI against the actual target. Record
the merged revision and regression separately. Ready, merge, release and activation
each need explicit coverage in the user's authorization. A deployment decision
does not follow from passing CI. Active research keeps its original entry points
and rollback until an authorized change.
