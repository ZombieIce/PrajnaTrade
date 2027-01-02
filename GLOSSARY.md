# Glossary

See the [four-module architecture](docs/architecture/v2-overview.md#four-module-target)
and [workspace guide](docs/workspace-setup.md) for scope and examples.

| Term | Meaning |
|---|---|
| Study | A named research definition in a workspace. The same name and variant options identify the result to view or audit. |
| Snapshot | A published version of facts. The selected version and visible corrections determine which inputs may be used. |
| Warm-up | Prior observations needed for a decision. They precede the scored window and count toward the input boundary. |
| Development | Historical data admitted for exploration. App records what the researcher could observe. |
| Validation | An independent evaluation with frozen choices and separate usage records. Restoring account state cannot renew a sample. |
| Shadow | Independent simulated accounts advanced by session. A minute valuation cannot complete a daily close. |
| Factor | A fixed calculation over visible inputs. A future return label measures the outcome and cannot drive the decision. |
| Intent | A strategy's requested target. Engine applies execution rules and records fills separately. |
| Account | Cash, positions and obligations carried between sessions. Recovery preserves completed events and outstanding claims. |

## [V3 contract](docs/adr/0007-v3-unified-strategy.md)

- **Active batch** groups unfinished legs of one accepted target across openings.
  A replacement ends that batch. A day without a scheduled decision preserves it.
- **Decision head** identifies the latest decision record for an account.
  The next opening checks it alongside the immutable economic close.

## Earlier releases

Consult the [original glossary](https://github.com/ZombieIce/PrajnaTrade/blob/86de436d340a5fa01d1a86ab5e7bce239a87b88c/GLOSSARY.md) for V1 and V2 terms,
including price, execution and valuation policies. Check the
[decision index](docs/adr/README.md) for applicability to the installed release.
