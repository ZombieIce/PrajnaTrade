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
