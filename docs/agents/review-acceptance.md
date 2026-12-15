# Review and acceptance record

Keep one record per capability on its feature PR. Link it from the stage
ticket and #317 when authorized. Reuse PR, review and run links instead
of copying automatic fields. Add only decisions, gaps and missing facts.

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
| R0 | Demonstrably inert prose only, not a Skill behavior change | Static checks |
| R1 | Proven local behavior | Independent light review, fast and affected tests |
| R2 | Cross-module or contract | Independent dual review, fast, integration and isolation tests; full for public contracts |
| R3 | Permissions, isolation, timing, Validation, admission, CI or unknown | Full regression, independent dual review and targeted behavior checks |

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
- At each stage and overall, freeze the integration SHA for full CI and
  two fresh, independent non-implementers in parallel: Standards (engineering
  and safety) and Spec (requirements and user path). Keep both verdicts
  distinct. Missing, failed or stale axis: hold affected successors. After
  a repair PR, repeat both on the same new SHA. Agent review is not GitHub
  approval.

## W4 · Can the user reach the result?

At #246 follow offline synthetic source-format inputs through the installed
`prajna-data` production adapter, authorized version, fixed Build and
`prajna-universe` pool/query. Reject a missing producer, preview, hand-made
catalog or preselected answers. Check the guide and preparation plan;
offline success says nothing about real availability.

At #247, require the complete licensed two-date B sample and organizer's
real smoke through both entries on the reviewed isolated version. The user
then initiates real acquisition through PrajnaData in a separate clean
workspace and judges the result. Record reuse separately from fresh retrieval.
A cache hit does not establish first acquisition; link separate evidence or
mark that capability unverified.
Classify feedback: repair defects and add regression tests; take new requests
or changed semantics to the user. Recheck affected stages and experiences.

Evidence owners, not new dependencies or completion claims: #228 must
demonstrate Standard publication and recovery; #226 must consume exact
references in Build; #229 must show authorized gap repair and revisions;
#320 must trace point-in-time share capital through the historical pool
and rank query. Never transfer a missing product step to the user.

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

## W7 · Who can release?

Stage reviews check cross-module behavior. #315 checks the entire
`main`-to-final diff, each A–I result and continuing validity of #247,
#273 and #297. Passing #315 opens **only** #316. A changed final SHA
requires new overall dual review and final user experience. Keep #317
Draft and #218 open pending explicit user clearance. Ready, merging to
`main` and publishing each need separate authorization. No experience
grants Formal Validation or simulation admission.
