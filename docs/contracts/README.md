# Single-package contracts

Use [prajna.contracts](../../src/prajna/contracts/__init__.py) for the public
Python names. Keep external strategy packages outside the checkout.
See the [workspace guide](../workspace-setup.md#named-research) for selection.

| Contract | Source and responsibility |
|---|---|
| Inputs | [DataRequirement and DateRange](../../src/prajna/contracts/data.py) declare the required data and range. A declaration alone cannot grant access. |
| Strategy | [StrategyManifest and StrategyCodeIdentity](../../src/prajna/contracts/strategy.py) describe the package and identify its implementation. |
| Decision | [DecisionContext and DecisionIntent](../../src/prajna/contracts/decision.py) delimit visible inputs and requested targets. Engine applies matching, fees and settlement. |
| Storage | [Daily and minute data](daily-lake.md) belong to Data. Strategies do not open the catalog. |

[Stage rules](../architecture/v2-overview.md#rules-shared-across-stages)
cover reuse, independent accounts and sample history. For older installations
use the [pinned contracts](../CAPABILITIES.md#历史安装与证据).
