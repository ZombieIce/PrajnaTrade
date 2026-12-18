---
name: prajna-validation
description: Operator-only V2 workflow for freezing a selected Discovery candidate and verifying Validation evidence before human release admission.
---

# V2 Validation

冻结前核对所选 Discovery 数据投影、策略代码和实际运行配置。只有获授权的
操作者可读取 Validation 数据和完整报告。观测路径按重叠警告及确认处理，
不沿用 `authority` 的额度；跑输基准不是准入否决条件。
见 [ADR 0005](../../../docs/adr/0005-v2-observed-daily.md)。

Use the active workspace environment from the [setup receipt](../../../docs/workspace-setup.md).
Check `prajna-setup verify --require-isolation` first. A successful setup check
is not a Validation run. If this pin has no matching operator command, stop and
report the missing capability. Never substitute V1 Campaign or a Discovery run.

- Confirm the chosen strategy code, parameters, runtime lock, Build, split,
  date axis, benchmark and execution rules. Resolve ambiguity before freezing.
  Preserve the previous frozen identity when any of these change.
- Only the authorized operator may open Validation data and full receipts.
  Never copy them into Discovery, a strategy process or the knowledge base.
  Preserve usage and overlap history. Resume the same interrupted attempt
  rather than charging it twice.
- Require both complete, explainable strategy and benchmark curves and a
  durable receipt. Missing valuation evidence or execution errors block
  completion. Performance alone does not establish release authority.
- Obtain human admission for the exact validated candidate before handing an
  immutable release ID to [Shadow Live](../prajna-shadow/SKILL.md).

## Native ETF portfolio Validation

For a completed and selected `prajna-discovery etf` run, use the same
installed Validation commands. Keep the original research grant current for
source rights and give a **separate, explicit approval** for each exact
operator use. Freeze reads the selected Development receipt and the existing
cycle, never the held-out market rows. It preserves a legitimately inherited
boundary rather than recomputing 70/30. Restore the original package and
compute environment if the Discovery identity no longer matches. Use the
original existing `--compute-lock` if your current dependency set differs;
never substitute a new identity. Older native trials without recorded
installed-runtime evidence remain readable in Discovery, but cannot be
promoted; choose an already compatible run or, within the user's permissions,
rerun the same Discovery configuration on the original cut instead of
claiming that today's executable produced the historical receipt.
Runtime proof covers the original installed project trees, interpreter, and
wheel-recorded dependency payloads. Missing or changed dependency bytes stop
a new use before reservation; do not resolve a replacement for a frozen lock.
Select an unreviewed price-only run. A run with reviewed dividend evidence
remains readable in Discovery, even if its incomplete coverage reports only
price return; this price-only Validation cannot freeze that run. A dividend
execution model requires separate, version-pinned Validation evidence.

```bash
prajna-validation freeze --strategy <strategy-id> --run <exact-run> --etf-cycle <cycle-id> --research-grant <original-grant> --mode ordinary
prajna-validation authorize --candidate <candidate-digest> --authorization-id <operator-use-id> --confirm
prajna-validation history --candidate <candidate-digest>
prajna-validation run --candidate <candidate-digest> --authorization-id <operator-use-id>
prajna-validation report --receipt <validation-receipt-id-or-blocked-report-id>
```

The ordinary path is explicitly L3: 15:31 Shanghai decision assumption and
next unadjusted opening-price proxy, not actual fills, no dividend income,
no claim that the original release/revision chain is known. The full private
report gives usable actual source timestamps, gaps, candidate and benchmark
accounts, and prior Discovery context. Do not feed this report back to the
Discovery process. Only pass a summarized diagnostic downstream where the
operator explicitly permits it and label the research as feedback-informed.

`--mode strict` binds a different candidate. With the current native ETF
source path it blocks for absent strict opening/release evidence, without
reading held-out prices or falling back to ordinary Validation. The legacy
Validation paths are not changed.

For a batch, repeat paired `--candidate` and `--authorization-id` arguments in
matching order. Use a distinct approval per item. The command checks every frozen
identity, data kind, and approval before protected execution; a mixed real and
synthetic batch is rejected without executing any item. Submit the two kinds separately.
Execution is independent, not an all-or-nothing transaction. Each item rechecks
its own current operator and source rights. Expiry, revocation, or isolation
failure does not undo a settled peer or prevent later eligible items from running.
Read `data_kind`, `counts`, and each ordered `outcome` (`success`, `failed`, or
`not_executed`). Preflight rejection exits 2; a batch with any incomplete item
after preflight exits 3 (`partial` or `blocked`). Only all-success exits 0.
Use `--acknowledge-overlap` only after the operator reviews the disclosed
overlap or unknown history coverage. Reusing the same approved use ID on
retry or reread does not add a use. Revoke an exact approval with
`prajna-validation revoke-authorization --authorization-id <operator-use-id> --confirm`.
The receipt remains privately recorded but further execution and reads under
that authorization are denied. A saved receipt does not need replay or current
isolation, but both the original and any inherited source rights and evidence
must still be current to read it. Synthetic verification does not authorize any
identifiable real holdout or constitute M2 user acceptance. A completed
ordinary result retains the existing explicit human admission step for
its exact receipt; no native ETF Shadow account is opened by this flow.

## Observed daily Validation

In the external workspace, select an exact completed Discovery run with a
research cycle and compute lock. Use the operator entry point from the
pinned environment (`python -m prajna_core.governance.cli` also works):

```bash
prajna-discovery runs --strategy etf_daily --variant pct5_rebalance
prajna-validation freeze --strategy etf_daily --run <exact-run>
prajna-validation run --candidate <candidate-digest> --authorization-id <operator-use-id>
prajna-validation report --receipt <validation-receipt-id-or-blocked-report-id>
```

Repeating the same freeze is safe. If an equivalent candidate is already
bound to a different run, freeze stops (exit 2). Check the reported original
run, variant and comparison digest against `prajna-discovery runs`. Do not treat
the selected run as frozen or silently substitute the earlier one.

Stop after freeze unless the operator explicitly authorized Validation.
Check the selected cycle, first scoring day, inputs, costs, clock, package
identity and environment. A pre-cycle or unlocked Discovery run needs a
fresh locked run. Never submit a Discovery 数据 projection as a full Build.
An older `formal_validation_eligible: false` refers to the **authority**
pipeline. Observed Validation is a distinct policy, not an upgrade of
price evidence or a claim of exchange eligibility.

Use one operator authorization ID per use; reuse it on retry. A normal
unfilled or partial opening does not itself block completion. Inspect
`order_attempts` (including expired legs, fills and remaining cash) and
`equity_curve` on **both** accounts. A blocked report (run exit 3) is
diagnostic only; it is not a Validation receipt. Execution failures (exit
2) cannot authorize release. Restore original inputs or retry on an
authorized host with isolation enabled; never relax the sandbox.

A `worker_limit` names the phase, resource, ceiling and measured usage.
After authorization, a retry may adjust just the operator budget with
`run --worker-limits '{"init_seconds":150}'` and the **same** candidate and
authorization ID. Never allocate another use to work around an overrun.
See [worker budgets](../../../docs/contracts/strategy-compute.md#one-restricted-process-per-independent-replay).

### Repeated uses and Human Admission

Before a new observed run, inspect the operator history:

```bash
prajna-validation history --candidate <candidate-digest>
```

Review each prior use, including interrupted ones. Explain which earlier
Validation sessions overlap this Validation (`dates`) or are now in
Discovery (`now_in_discovery`). They are not independent evidence.
For a new use with overlap, the initial `run` returns `warning` (exit 3)
without charging or opening the Build. Only after the operator accepts
the overlap, repeat that command with `--acknowledge-overlap`. Reuse a
reserved ID after an interruption. Never invent permission or silently
allocate a new authorization ID to retry an existing run.

Review the full report with the operator. A completed candidate may
underperform the benchmark. Completion is **not** approval. Only after
the human explicitly admits that exact candidate and receipt for
simulation, record their decision and verify the resulting release:

```bash
prajna-validation admit --candidate <candidate-digest> --receipt <validation-receipt-id> --admission-id <approval-id> --approved-by <operator> --confirm
prajna-validation release --release <release-id>
```

Keep these records private. A repeat of the same approval returns the
original release. Changed strategy code, parameters, dependencies, data
cut or execution rules require a new freeze, Validation and approval.
Never transfer an approval to a strategy by name or use it for real orders.
