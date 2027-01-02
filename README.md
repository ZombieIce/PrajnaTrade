# PrajnaTrade

[简体中文](README.zh-CN.md) · [Workspace setup](docs/workspace-setup.md) · [Capability guide](docs/CAPABILITIES.md) · [Tests](tests/README.md)

PrajnaTrade runs local stock and ETF research. Compare factors, simulate a strategy over an approved historical window, inspect daily account results and audit the inputs.

Since [#478](https://github.com/ZombieIce/PrajnaTrade/pull/478), main ships one Python package, `prajna`, with one command, `prajna-discovery`. **Already using a previous release?** Keep its installation for historical reports, unsettled items and scheduled jobs. Merging code does not upgrade a workspace or transfer accounts.

[ADR 0007](docs/adr/0007-v3-unified-strategy.md) covers future strategy contracts. The commands below remain current.

## Check the environment

Use Python 3.12 and uv in a fresh, separate checkout to install the locked dependencies and check the command.

```sh
uv sync --locked --no-editable --python 3.12
. .venv/bin/activate
prajna-discovery --help
```

Installation provides the program. Research also needs local DuckDB extensions, a trusted directory, a declared study and admitted Development data. ETF strategy packages and stock runs driven by a fixed factor also require working native macOS isolation. See [workspace prerequisites](docs/workspace-setup.md#single-package-workspace) before first use. If your workspace is already prepared, start below.

## Run a named study

The variables below stand for configured absolute paths. Choose one workspace and a separate account directory per invocation. The examples assume studies named `three` and `history-a`. Their data is not bundled.

```sh
# Stocks
prajna-discovery --root "$STOCK_ACCOUNT" run three --stock-workspace "$STOCK"

# ETF portfolio
prajna-discovery --root "$ETF_ACCOUNT" run history-a --etf-workspace "$ETF"
```

Keep the account, study name, workspace and study options together. Change the operation to match the task.

| Task | Operation | Result |
|---|---|---|
| Start or resume | `run` | Process the required warm-up and study interval and save account results |
| Read a saved result | `show` | Check scope and binding without recalculating or reading market payloads |
| Verify saved inputs | `audit` | Check the ledger chain and inputs and report verified phases, snapshot and sessions |

Use `compare` separately for factor comparisons. See [named research](docs/workspace-setup.md#named-research) for narrower pools, dates and parameter changes. Reuse existing coverage without manually repackaging data.

## How the four modules work together

| Module | Responsibility |
|---|---|
| [Data](src/prajna/data/) | Check and version admitted local inputs, then supply scoped market facts and events |
| [Factor](src/prajna/factor.py) | Compute factors from information visible at decision time and separate research statistics from decision inputs |
| [Engine](src/prajna/engine.py) | Apply daily execution, fees, positions, dividends and unit conversions to independent accounts |
| [App](src/prajna/app.py) | Run commands, record Development exposure and Validation use, present reports and coordinate tracking |

Stock and ETF backtests have run on real historical Development windows. Raw price returns exclude dividend income. **Validation, paired Shadow tracking and the local web board have synthetic acceptance only.** See [scope and transition](docs/architecture/v2-overview.md#scope-and-transition) for deployment boundaries.
