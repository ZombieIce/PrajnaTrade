# Review and acceptance record

Keep the record on the PR and capability issue. Reference #218 for the
version roadmap and #414 for ETF acceptance. Reuse evidence links.

```text
Refs / capability / scope + data_kind / highest risk and why:
Producer → installed Skill or CLI → consumer; positive + negative expectations vs results:
Candidate and checks: PR / integration / frozen run links; discrepancies:
Independent report link(s) or role, SHA, findings → fix/recheck, verdict:
Implementation | offline entry | real local | network | external blockers | user verdict:
If applicable: controlled source/version ref, hits / gaps / actual transfer, organizer smoke:
Open gap → owner ticket, next acceptance step / decision:
```

Record each outcome separately. Not run, partial, blocked and not applicable
are not passes. A user verdict binds the reviewed SHA, sample scope, entry,
expected vs actual result and explicit decision with date. Silence is pending.

## What can carry forward?

Classify by **highest impact**, not extension. Risk is neither [CI execution
level L0–L3](ci.md) nor [research evidence E0–E4](../../GLOSSARY.md).
These are review targets under [#350](https://github.com/ZombieIce/PrajnaTrade/issues/350).
Keep all six checks, the [independent feature review](delivery.md) and
native approvals. Only an ordinary feature PR eligible under [#327](ci.md)
may use mapped tests. For R3, public contracts or semantic risk in any
mapped file, require full regression. Apply `ci:full` before the PR event
or request a complete replay of all three workflows. Check the actual
candidate and all three pytest `execute=full` receipts before accepting it.
Integration, stage and overall reviews always require full coverage.

| Risk | Impact | Review focus |
|---|---|---|
| R0 | Demonstrably inert prose only | Independent combined review and static checks |
| R1 | Proven local behavior | Independent combined review, fast and affected tests |
| R2 | Cross-module or contract | Independent combined review for bounded changes. Full tests for public contracts. Escalate high or uncertain impact to R3 |
| R3 | Permissions, isolation, timing, execution semantics, Validation, admission, CI or unknown | Full regression, independent dual review and targeted behavior checks |

- Check the actual checkout, not just the PR head. Reuse a successful
  [run](ci.md) only for identical tested SHA, base/head, workflow,
  environment, dependencies and coverage. Check the attempt and outcome;
  missing evidence, cancellations and skips are not passes.
  A green PR never overrides a red integration, even on the same tree.
  Stop affected merges (the whole dependent baseline if uncertain) until
  full regression passes on the reviewed repair.
- Blocker/Major stop acceptance; Minor/advice normally do not. Fix locally
  scoped findings in the same PR. Independently review each new head's
  delta, affected behavior and open findings; explain retained conclusions.
  On base drift, verify the actual merge and rerun affected tests. Reopen
  review for conflicts or changed behavior/evidence; widen it if risk grows.

High risk and formal candidates always require full CI and independent
Standards and Spec reviews on the same SHA. After a fix both reviewers
recheck the new candidate. Ordinary PRs use an independent combined review.
Preserve required repository approvals and document both engineering and
product findings.

## W4 · Data required for acceptance

[Product rules](https://github.com/ZombieIce/PrajnaTrade/issues/218)
apply to every installed path. Record source, authorized purpose, kind,
version, coverage, clock, gaps, entry, inputs, result, limitations and
user verdict separately. The organizer first runs the real workflow.
The user works independently in a clean workspace.

| Claim | Required evidence |
|---|---|
| Network retrieval | Actual provider response via the installed entry. Record the scope and summary of transfer. |
| Storage, recovery and reuse | Authorized real private version. Check an offline read, zero-transfer hit and actual gap-only update. |
| #247 data | Real 511260, 513300 and 518880 daily series, stable Build and one 70/30 split. Reveal only the held-out boundary. |
| #297 strategy | Same real Discovery window for 5%, 10%, 15%, 20% and monthly equal weights. Explain orders, costs, partial fills and drawdowns. |
| M1 · #414 | Real ETF allocation, expanded basket and new-session recovery with external Python. Retain passed scenarios and verify outstanding ones. |
| M2 · #414 | Full report, separately authorized real holdout and admitted simulation. Distinguish historical catch-up from actual forward observations. |
| M3 · #273 factors | Real single-asset and multi-asset samples, aligned histories, independently mature labels and sample losses. |
| M4 · #316 main board | Authorized historical universe, membership and capital as of each decision, multi-day cross-section and small-cap strategy. Test only new market adaptations. |
| Unit, integration, CI, exceptional cases and isolation | Synthetic fixtures and fault injection can prove behavior only. Never substitute them for any real claim. |

Use public daily prices for private exploration within the source's
allowed scope. For ordinary ETF price Discovery, record the close-based
assumption, limitations and L3 status when precise publication evidence
or full revision history is unavailable. Keep Shanghai D 15:31 signal
and next trading day open execution distinct from the actual receipt
clock. Preserve actual collection times, gaps and known late or invalid
observations. Reject future leakage. Never backdate or silently fill
missing real rows with synthetic data. L3 Discovery alone grants no replay, Validation or Shadow rights.
#417 specifies a separately authorized ordinary validation mode with explicit
assumptions. Require an implemented entry before using it. Preserve strict
evidence requirements for strict validation and actual clocks for forward use.

Record unavailable inputs and missing permissions as pending for the
affected result. Real acceptance requires real inputs even when a
product entry currently accepts synthetic inputs only. Never relabel
fixtures or bypass a guard. The requirement grants no access by itself.

## W5 · What was actually transferred?

PrajnaData manages shared private versions across independent workspaces.
Before any cache read,
verify current authority for the caller, workspace, purpose and source
license, including retention and reuse. Deny revoked or out-of-scope access
even on a fingerprint match. Verify range, semantics, units, availability cutoff,
version and integrity before use. New network activity or fees need coverage
by explicit authorization. Unknown rights or zero retention: persist no
market payload, normalized copy or recoverable derivative.

| Case | Evidence to check |
|---|---|
| Complete authorized hit | Zero market transfer. Record network use separately: an online permission check is not offline. Unknown transfer is not zero. |
| Partial coverage | Compare requested vs cached range, symbols and fields; fetch only authorized gaps. Report correction checks separately. |
| Revision | Preserve old versions and issue a new one. Replay the old Build unchanged with its frozen references, calendar and single 70/30 cut. |
| Missing or corrupt frozen reference | Error, not a cache miss. No silent refetch or fallback to latest. |

Research receives only the minimal authorized Discovery projection, not
the store or Validation data. Use only synthetic tests externally. In Git,
hosted CI, issues, PRs, attachments and Agent conversations allow only
redacted aggregates and opaque references for private evidence, never raw
market data, rows, caches, paths, raw logs or credentials.

## W7 · Release decisions by version

Use the [version roadmap](delivery.md#version-roadmap-and-native-dependencies).
#317 is historical. On the actual release candidate check the complete version
diff, isolation, rollback, outstanding work and unintended issue closures.
Record independent Standards and Spec reviews on the same SHA, full CI,
real evidence and the user's decision for the relevant milestone. Repeat
candidate review when the candidate changes and repeat affected user checks.
Verify the landed tree and main regression. Require separate authorization
for publication. No other version's final sign-off is required.
