---
name: prajna-validation
description: Operator-only V2 workflow for freezing a selected Discovery candidate and verifying Validation evidence before human release admission.
---

# V2 Validation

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
prajna-data runs --strategy etf_daily --variant pct5_rebalance
prajna-validation freeze --strategy etf_daily --run <exact-run>
prajna-validation run --candidate <candidate-digest> --authorization-id <operator-use-id>
prajna-validation report --receipt <validation-receipt-id-or-blocked-report-id>
```

Stop after freeze unless the operator explicitly authorized Validation.
Check the selected cycle, first scoring day, inputs, costs, clock, package
identity and environment. A pre-cycle or unlocked Discovery run needs a
fresh locked run. Never submit a Development projection as a full Build.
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
