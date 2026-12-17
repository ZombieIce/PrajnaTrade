# External strategy fixture: equally mixed inverse volatility / ERC

This synthetic acceptance example is not an installed PrajnaTrade template. In
a temporary external five-ETF research package generated from the ERC starter,
rename its editable `strategy/decision.py` to `strategy/risk_base.py`. Copy
this example's `decision.py` into its place. Keep the starter's NumPy/SciPy
requirements. The helper is part of the **external package's** code identity.
The package emits targets only; the installed Discovery product owns everything
from the next opening-price execution through the report.

Preview and run the **existing** package by its strategy ID, without
`--template`. Set `window` to 20, 60 or 120 and `frequency` to `monthly` or
`quarterly`. Use one frozen 120-session warmup and the same scoring interval,
effective costs, five-ETF monthly equal-weight benchmark (20% each; no CASH
leg), and product version in all comparisons. Do not edit a historical package
in place to represent a previously recorded strategy.

Remove the starter's `template` and `cash_weight` properties from the editable
manifest's parameter schema and defaults; require only `window` and `frequency`
(monthly or quarterly). Set its history requirement and warmup to the largest
window (120). Each report then records the actual source identity and controls,
rather than mislabelling a custom blend as ERC. The synthetic setup in
`tests/test_v2_etf_external_strategy.py` demonstrates the exact package edit.

The **primary** strategy comparator is a separately identified permanent
portfolio: five ETFs at 20% targets, no CASH target, using its own recorded
band-trigger rule. This is not the monthly control and is not three ETFs and
CASH at 25% with two zero-weight ETFs appended. Confirm the original receipt's
band and effective fees for the real study; do not infer them from this fixture.

For an operator's local comparison, use the candidate daily equity curves
from the restored reports in their common scoring interval. Where Sharpe is
not a report field, label it **derived**: successive daily close-to-close NAV
returns, arithmetic mean divided by sample standard deviation (ddof=1),
annualized by sqrt(252), zero risk-free rate. Omit it for partial/missing NAV,
fewer than two returns, or zero volatility. This is the convention used by
the existing monthly benchmark; it is not an extra trading rule. Source
return, drawdown, annualized volatility, turnover and fees/slippage from
the same ledger. Synthetic results do not support choosing a real strategy.

## Reproduce engineering evidence (synthetic only)

Use a non-editable install of this checkout with its numeric dependencies,
and its interpreter/CLI on PATH. The default tests run fast deterministic
allocation and derived-Sharpe gold cases. On macOS, the **opt-in** execution
matrix uses the installed isolated runner, all three accounts, 18 risk-model
variants, one separately identified permanent strategy, and one exact replay:

```sh
scratch=$(mktemp -d)
python -m pytest -qs -m isolation tests/acceptance_external_etf_matrix.py --basetemp="$scratch/pytest"
```

The fixture uses five invented price series over 120 warmup + 28 scored
sessions. It is **not** five-symbol acquisition, a real Discovery receipt or
human acceptance. For the *installed CLI* use three ETFs: the existing
synthetic native field-evidence publisher allows only those three. Never
broaden its permissions or label synthetic prices as a real capture.

To prepare a disposable, authorized **synthetic** workspace separately:
```sh
scratch=$(mktemp -d)
python -m pytest -qs tests/acceptance_external_etf_installed.py -k prepare_disposable --basetemp="$scratch/pytest"
```
Set `W` to the workspace printed by that command. **Never** point pytest's
`--basetemp` at an existing workspace, worktree, or another process's scratch
directory: pytest replaces its contents. Run this diagnostic only in that
synthetic workspace; the official risk worker/CLI limits still apply:
```sh
etf() { prajna-discovery etf --workspace "$W" "$@"; }
preview=$(etf preview --name custom --symbols 511260 513300 518880 --strategy external_mix --warmup 6)
id=$(printf '%s' "$preview" | python -c 'import json,sys; print(json.load(sys.stdin)["preview_id"])')
etf run --name custom --symbols 511260 513300 518880 --strategy external_mix --warmup 6 --preview-id "$id" --run synthetic_mix > "$scratch/run.json"
etf resume --name custom --symbols 511260 513300 518880 --run synthetic_mix > "$scratch/resume.json"
cmp "$scratch/run.json" "$scratch/resume.json"
```
Confirm `status=completed`, `data_kind=synthetic`, the source/parameter
identity, execution dates, fees and a signal tagged `external_half_iv_half_erc`
before considering the receipt valid; two identical errors are not evidence.
Resume reads a receipt and must not run current Python. Without the original
source, keep the receipt readable but do not substitute new Python for replay.

Two opt-in diagnostics use the same test module and require a **new** scratch.
Select `-k 'preview_run_and_restore and prepared'` for an offline prepared
environment, or `-k 'preview_run_and_restore and cold'` for the cold diagnostic.
The prepared path also exercises reporting and a fresh variant after a
legacy workspace upgrade without asking for a replacement grant. In the
development-machine check the existing 60-second CLI test timeout was
reached on a cold run, including dependency verification and loading native
modules in the isolated worker. On an already prepared synthetic environment,
the same candidate completed, produced simulated fills, and restored an
identical report even after moving its external source; a new preview then
refused to run. Cold timing remains an open performance observation; this is
not a new CI gate. The prepared diagnostic allows a longer outer process
deadline on busy Macs without changing the default test or worker timeout.
