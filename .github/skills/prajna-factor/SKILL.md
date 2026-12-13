---
name: prajna-factor
description: Register, inspect, version and pin reusable factor declarations for independent research without a strategy.
---

Use the installed `prajna-factor` command in the private outer workspace on the
trusted host. See [factor declarations](../../../docs/contracts/factor-registry.md)
for the JSON schema, examples and limitations. Do not run submitted code.

1. Use `versions --factor NAME` and `resolve --factor NAME`. Show the
   canonical name, selected scope, shadowed names, version, calculation ID,
   history, input/output types and units, dependencies and actual parameters.
   Use `--scope builtin|workspace|strategy` for explicit selection. Include
   `--for-strategy ID` only for the requested package context.
2. To create/import, use `register --factor NAME --definition JSON`. Default
   publication is to PrajnaFactors. Only an explicit private edit uses both
   `--scope strategy --for-strategy ID`: this changes the package seal.
   `alias --factor NAME --alias SHORT` creates an additional local name.
   `upgrade --factor NAME --previous SHA --definition JSON` and
   `deprecate --factor NAME --version SHA` never rewrite old definitions.
3. `start --factor NAME [--version SHA] [--parameters JSON] [--hypothesis TEXT]`
   pins a definition-only study. Save the study ID. Use `resume --study SHA`
   (and the same strategy context, if any), not a fresh latest resolution.
   An explicitly selected deprecated version is historical reuse, not a recommendation.

4. `expression --factor NAME [--version SHA] [--parameters JSON]` plans
   [Expression v1](../../../docs/contracts/factor-expression.md). Report
   the bound operators and inclusive history. Only use `--sample JSON`
   for the synthetic preview. Keep its null reasons and synthetic label;
   never present it as research evidence or a change to a pinned study.

Report `definition_pinned` as **not computed / Untested**. Pinning does not
open a data cycle, run a formula, verify dependency availability, access
Validation, authorize a decision or simulate an account. Do not expose the
registry, private sources, workspace or study archive to research processes.
