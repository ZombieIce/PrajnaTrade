# #346 macOS isolation timing experiment (not deployed)

This engineering tool does not change live Actions, the existing
`pytest (isolation, macos)` check, sandbox/timeout/permission behavior, or the
#329 L1 switch. Do not make a sharded run a required check on first success.
The starting point for the test inventory is
`4ca5b7c5c579a63b033ca5ca3c8856d6b45c4ee9` (tree
`c4cd7f5845770e61f1646ee68dd2002d1c5de0e3`). The actual benchmark checkout
also contains the independently reviewed instrumentation and isolated workflow.
Compare arms only at their common tested SHA/tree and environment.

## Native phases, identity and coverage

Use an exact, clean checkout; install the regular `.[test]` environment. Choose
fresh output paths **outside** the checkout. These commands never turn on L1.
The held-stock invocation runs the entire isolation marker with the stock xdist
worker cap of four and work-stealing; paired jobs apply the same marker and
worker parameters and then filter by one of two precomputed ID sets.

```sh
python -I scripts/ci_isolation.py collect /external/plan.json
python -I scripts/ci_isolation.py run /external/plan.json full /external/full.json
python -I scripts/ci_isolation.py run /external/plan.json 0 /external/zero.json
python -I scripts/ci_isolation.py run /external/plan.json 1 /external/one.json
python -I scripts/ci_isolation.py compare /external/plan.json \
  /external/full.json /external/zero.json /external/one.json /external/compare.json
```

`collect` launches a separate pytest process; it is not the inventory reported
by one of the execution arms. Each xdist worker's collection and actual
setup/call/teardown events are reconciled against that independent collection;
the two actual ID multisets must be a disjoint exhaustive partition of the
single arm, with the same normalized phase outcomes and skip classifications.
Setup skip/error has no call; teardown is still required. Every arm must run at
least one passing call; full and the designated shard must completely pass the
existing native Discovery permission-matrix sentinel. The macOS runtime item
skip allowlist starts empty, independently of optional collection skips.
A failed process,
worker loss, malformed/duplicate ID or phase, unknown skip, timeout, cancellation,
missing shard or changed runtime cannot produce a successful aggregate. The two
existing optional ML4T **collection** skips are recorded separately and exactly,
not multiplied by the number of workers or shards. A report that contains a
failure may be retained for diagnosis, not as a usable success receipt.

The CLI reuses #329's exact checkout and environment verification, SHA-256
digest format and reviewed skip taxonomy. Parameter and exception text never
appear in the JSON evidence. All collected and observed IDs are exact SHA-256
tokens; the display label never includes parameter text. Timing is not a
coverage assertion. Exact process identity, collected/observed fingerprint,
phase durations in integer microseconds, and top 20 by sum of baseline phase
durations are reproducible from redacted inputs. `--engine-fixture` is local
synthetic-only and cannot certify a native run. `local-macos`, `local-engine`
and even `hosted-macos-unverified` are structural reports, not hosted verdicts.
The CLI never attests to external runner identity and deliberately rejects
`--require-hosted`. Acceptance needs a separate trusted provenance check against
actual GitHub job/attempt/conclusion/checkout/image/artifact and runner timeline;
edited receipt JSON or an install-profile string cannot authorize that verdict.

Use `collect --history /external/previous.json --history-sha256 DIGEST` to
freeze previously observed per-ID weights. Use a prior structural local
summary or a typed, bounded `local-calibration` input. The latter supplies
cost estimates only, and does not attest to its upstream runner. Legacy or
self-declared hosted histories are refused even with a matching file digest.
The plan discloses its weight hash
and number of current IDs with a known weight. Unknown or changed IDs start at
the known-weight median (or one second with no history); ties use the exact ID
token, never selection order. Freeze the same history before opening the
experiment; do not fit weights anew to each filmed round.

## Hosted procedure and decision

- Hold three matched pairs before making a rollout decision. The first is a
  feasibility check only; schedule at most one pair at a time. Counterbalance
  arm order (single→dual, dual→single, single→dual), without overlapping single
  and dual arms. Within dual, both standard macOS jobs must actually overlap
  during their pytest steps. Use identical image/build/architecture, Python,
  packages and install arguments with cold preparation. One observed result on
  the user's Mac (or a Linux simulation) cannot establish hosted performance.
- Use only a disposable Draft on a pinned disposable base, with a distinct
  workflow and distinct check names; no branch protection, main, #317, business
  CI, labels, secrets, provider access, or Formal/debit changes. The stock
  workflow exclusions belong only to the disposable base and must scope to
  its exact base ref, with main and production PR behavior unchanged.
- Confirm available capacity and zero competing business macOS jobs before
  each arm; record reservation limits, actual hosted times and any relevant
  contention. Reject if the environment changes, the actual test steps do not
  overlap, or the scheduled arm cannot run without affecting business.
- Include action run/attempt/job identity; aggregation must compare the complete
  artifact set from its allowed run, attempt and round, and follow native
  dependency conclusions. A failed/skipped/canceled/timed-out job is not green
  even if an earlier artifact exists. A fixed rerun starts only when authorized,
  uses the same original source identity and fresh artifacts for **all** jobs;
  do not promote a successful rerun or parser report into proof of scheduling.
- Report initial queue, Python setup and dependency install separately, actual
  pytest and aggregation, and total raw runner minutes. Compare each arm from
  its actual eligibility, not from the original PR event if the arm waited for
  an earlier arm. Separately compute common production event→macOS aggregate
  and event→last required check on any platform. If ML4T or another job
  becomes critical after a faster Mac, report it; do not add unrelated work
  to this experiment. Record each raw job duration and separate rounded
  usage/billing minutes (rounded per job), timing noise, and runner overlap.
- Phase timing identifies candidates, not the cause of slowness. Inspect
  repeated fixtures and subprocess invocations in the slow test bodies and
  compare runner-level contention across rounds; describe any unmeasured cause
  as a hypothesis. Do not move native assertions or replace them with Linux.
  Avoid using an isolated top-20 sample to estimate total workload.
- Later rollout is independent. Preserve the stable required job name, a
  fail-closed final job, original full fallback, cross-PR cancellation isolation,
  and recoverable fixed exact inputs; run unchanged full CI and independent
  Standards + Spec review. If the measured benefit or spare slots are
  inadequate, retain or restore the current single full lane. For now rollback
  is a no-op: deployed workflows never invoke this tool.
