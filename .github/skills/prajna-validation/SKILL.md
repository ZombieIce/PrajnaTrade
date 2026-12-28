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

For a personal named ETF candidate, use the same `report --receipt` command
to view the saved result. It checks current source registrations and the
original freeze without opening market payloads or recording a use.
A report view cannot establish that the archive is replayable. Retrying
the run requires the original source and grant checks.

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
