# Review and acceptance record

Keep the record on the PR and capability issue. Reference #218 for the
overall audit and #317 for the first ETF candidate. Reuse evidence links.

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

## Four-module review

Apply [#350](https://github.com/ZombieIce/PrajnaTrade/issues/350#架构精简与等价验收)
in the existing review above.

- For each new check or lock, name the ordinary failure and why existing
  transactions or isolation cannot handle it. Exclude deliberate writes
  bypassing SQLite locks. Test ordinary concurrency, recovery and isolation.
- Keep sample names and parameters in configuration. Exercise a second
  configuration without changing the shared path. Reuse ingestion checks.
- Test business outcomes and actual reads. Check runtime callers, packaging
  and recovery. Move useful assertions and remove obsolete code with its
  exclusive tests. A test alone does not justify retaining a retired path.
- Probe removal of both legacy packages and layout430 in a disposable clone.
  Record the first failure. Count only delivered deletions. Remove unused groups
  immediately. For live capabilities, name the last consumer, verify its
  replacement, then remove the old path in the same batch.
- Install the wheel offline in a clean environment outside the repository.
  Check static and lazy imports, worker startup, external strategy execution
  and rejection of in-repository strategies. Neither legacy package may resolve.
  Exercise ingestion, month consolidation, event and minute reads, restore and
  append, Validation usage, Web refresh and idempotent paired account recovery.
- Use small cases during development. Do not run the long portfolio windows
  in individual workstreams or at intermediate integration points. After the
  batch is frozen, the lead verifies the complete flow once. For each window,
  cite prior results and their original version if inputs and relevant behavior
  are demonstrably unchanged. Run affected or uncertain windows once each,
  including changes to signals, timing or accounting. After a fix, check only
  the affected cases. Keep release CI and native isolation checks separate.

For [single-package acceptance](https://github.com/ZombieIce/PrajnaTrade/issues/414#单包业务接管验收),
use the same evidence record and distinguish the installed system from the candidate.

- Round registered ETF units once per account. At a ratio of 0.36555 rounded
  up, 4,000 plus 6,000 becomes 3,656. Conserve lots and suspended NAV through
  the close and resumption. Compare targets, costs, benchmark and fills under
  the same frozen strategy, including an all-negative ranking.
- Apply limits, dividends and corrections as known at the relevant time.
  Never use final daily volume to size opening fills. Label price-only trials.
  Track stable security and field usage plus frozen requests across recovery.
- Start from an empty workspace via normal commands. Replay admitted inputs
  through existing source adapters. Check increments, missing status, corrected
  cash distributions and restart. Compare stock and ETF factors across horizons,
  reopen saved variants and evaluate fixed definitions in the strategy. Reuse
  the optional Polars comparison where applicable. Freeze a candidate, validate
  on synthetic holdout data and start a separate tracking account explicitly
  in the isolated workspace. Sample fallbacks do not qualify.
- Keep HTTP reads local. Share quotes for valuation only. Check independent
  failures and separate daily close evidence. Exercise the scheduler entry
  offline with persisted retry and concurrent restarts. Check one update per book.
  Keep external strategies and Validation restricted. No live cutover.

## What can carry forward?

Classify by **highest impact**, not extension. Risk is neither [CI execution
level L0–L3](ci.md) nor [research evidence E0–E4](../../GLOSSARY.md).
These are review targets under [#350](https://github.com/ZombieIce/PrajnaTrade/issues/350).
Use the [current routing rules](ci.md) for documentation and Draft feedback.
Require all six checks for product acceptance, independent review and native
approvals. Apply `ci:full` to trigger full coverage on a Draft or documentation
change. Verify the latest merge tree, run and attempt, full base and macOS
results and the complete ML4T research lane. Never reuse a cancelled run or count a
skipped job as executed. Stage and overall reviews require full coverage.
Stage and final acceptance also require independent wheel and editable installation checks.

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
| #273 factors | Real single-asset and multi-asset samples, aligned histories, independently mature labels and sample losses. |
| #316 lifecycle | Separately authorized real held-out input, actual account records and receipts, real historical main-board universe and multi-day research. Distinguish replay from actual forward observations. |
| Unit, integration, CI, exceptional cases and isolation | Synthetic fixtures and fault injection can prove behavior only. Never substitute them for any real claim. |

Use public daily prices for private exploration within the source's
allowed scope. For ordinary ETF price Discovery, record the close-based
assumption, limitations and L3 status when precise publication evidence
or full revision history is unavailable. Keep Shanghai D 15:31 signal
and next trading day open execution distinct from the actual receipt
clock. Preserve actual collection times, gaps and known late or invalid
observations. Reject future leakage. Never backdate or silently fill
missing real rows with synthetic data. L3 does not qualify a system
replay, Validation or Shadow. Use #218 F9 for those decisions.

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

## W7 · First integration and final clearance

Keep #317 in Draft until #247 and #297 pass, the user accepts the exact
candidate and explicitly authorizes both Ready and merge.
Independently check the entire diff against current
main, regressions, isolation of unfinished work, rollback and historical
closing directives including 9162af92c. Require both axes and full CI.
For every changed candidate repeat both independent reviews and full CI,
retest affected behavior and confirm the user's approval for that candidate.
Verify the actual merge tree and main regression. Publishing requires
separate explicit permission.

For final clearance record an independent two-axis review on #218 covering
the entire diff from pre-ETF main
`4d9a6f36a144ab1498a11dca634980b1d1b4e756` through the final candidate,
all A–I evidence and the continuing validity of #247, #297 and #273.
Repeat the final review and #316 if the final candidate changes.
Only the user can clear #316. Reconcile the actual deliveries to main
before closing #218.
