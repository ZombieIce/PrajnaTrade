# PrajnaTrade architecture

The single-package repository implements Data, Factor, Engine and App under [`prajna`](../../src/prajna/). For the operator path use the [current README](../../README.md). Existing V1/V2 installations and the independent daily catalog remain separate. The design and pinned-installation descriptions below do not authorize migration, a provider call, new exposure or a live account.

## Scope and transition

- **v3 design.** [ADR 0007](../adr/0007-v3-unified-strategy.md) defines a
  shared decision protocol for stocks, ETFs and mixed pools. Step 1 tests
  the contract. The four-module implementation below remains current.

- **Installed workflows.** Check the [capability guide](../CAPABILITIES.md) and
  the installed version. [#430](https://github.com/ZombieIce/PrajnaTrade/issues/430)
  covers maintenance and recovery of existing ETF storage only. Existing grants, fixed cycles, reports
  and accounts stay with their original environment.
- **Independent daily catalog.** [#471](https://github.com/ZombieIce/PrajnaTrade/issues/471)
  uses TDX daily packages for incremental updates and Quark for history and
  independent reconciliation. Stock layout B uses monthly files with daily
  row groups and shared exact reads for small pools. This does not switch the
  existing ETF, minute or dashboard paths.
- **Ordinary dashboard.** [#454](https://github.com/ZombieIce/PrajnaTrade/issues/454)
  and [#418](https://github.com/ZombieIce/PrajnaTrade/issues/418) specify Tencent
  intraday marks and Tencent / Tonghuashun close checks. No new BaoStock
  requests, calendars, retries or fallback. Reuse authorized archives only.
  Local price tracking cannot establish formal Shadow qualification.

### Four-module target

[Spec #414](https://github.com/ZombieIce/PrajnaTrade/issues/414#四模块最小架构)
defines the business boundary. [#478](https://github.com/ZombieIce/PrajnaTrade/pull/478)
delivered one package for the four responsibilities. The
[workspace guide](../workspace-setup.md#single-package-workspace) describes
the installed entry point.

| Responsibility | Main implementation | What crosses the boundary |
|---|---|---|
| Data | [Intake](../../src/prajna/data/maintenance.py), [stock](../../src/prajna/stock_window.py) and [ETF](../../src/prajna/etf_window.py) windows | Versioned facts restricted to the selected dates, warm-up, symbols and fields |
| Factor | [Scores](../../src/prajna/factor.py) and [comparisons](../../src/prajna/features/comparison.py) | Visible values and fixed definitions. Future returns used for evaluation stay out of decisions |
| Engine | [Daily accounts](../../src/prajna/engine.py) and [execution](../../src/prajna/execution.py) | Fills, costs, positions, claims and closing balances for each account |
| App | [CLI and account state](../../src/prajna/app.py), [Validation](../../src/prajna/validation/) and [Shadow](../../src/prajna/shadow/) | Named operations, exposure records, restricted summaries and read-only board views |

For a named Development run the App resolves the study and checks its
current scope. Data reuses the admitted snapshot. Factor or the selected
strategy consumes the visible inputs. Engine applies the daily rules.
The App saves account progress separately from owner usage. A normal
`show` checks the binding and reads stored results. An explicit `audit`
also verifies history and inputs.

The [capability guide](../CAPABILITIES.md) separates real historical
Development runs from synthetic Validation and Shadow checks. A cutover
requires a separate decision. Preserve active accounts and unsettled items.
Prefer an explicit new account with an independent performance history.

#### Rules shared across stages

- Limit physical reads to admitted fields, symbols and sessions, including
  warm-up. Preserve missing values, field provenance and availability.
- Share fixed definitions. Reuse values within a stage only when inputs,
  revisions, timing, preprocessing and prior state match. A changed universe
  requires a new rank. Exclude labels and evaluation scores from decisions.
- Use one set of daily economic rules with independent accounts. Commit each
  open and close once. Check the prior state, reject conflicts and resume
  from a checkpoint. Settling a late order must not trigger another decision.
- Record Development exposure before publishing a slice. Apply business-date
  and visibility cutoffs. Record Validation usage separately before reading.
  Validation strategies receive restricted daily inputs without disk or network
  access. A renamed study, deleted report or restored account cannot renew
  first-use eligibility. Unknown exposure stays unknown.

## Named ETF data reuse

The [workspace guide](../workspace-setup.md#named-research) describes the
named study and subset rules. Reuse admitted versions and ingest only
missing coverage. A change in strategy parameters alone requires no
new data package. Preserve the warm-up and the strategy's declared range.
Keep intake checks at publication and check current access, availability
and the selected version at use.

For a previous installation, consult its [recorded design](https://github.com/ZombieIce/PrajnaTrade/blob/86de436d340a5fa01d1a86ab5e7bce239a87b88c/docs/architecture/v2-overview.md#archived-v2-architecture)
and matching recovery instructions.
