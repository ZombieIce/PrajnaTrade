---
name: prajna-define
description: Preview a daily ETF Strategy Package and its optional single or monthly equal-weight benchmark, then create it only after explicit confirmation.
---

# Define a V2 Strategy Package

Use this skill when the researcher wants to define or start a strategy from an
ETF pool. Ask for **the pool and frequency**. Accept an explicit benchmark selection
when supplied. Otherwise one symbol means buy-and-hold, multiple symbols mean
monthly equal weight across the entire declared pool. Daily frequency defaults to
`1d`; other markets and frequencies are not supported by this first workflow.
Do not ask for historical dates, a warmup period, a hypothesis or a brief.

For the [native fixed three-ETF exercise](../../../examples/threshold/README.md)
only, pass `--threshold-example "$checkout/examples/threshold"` in preview
and confirmation. This pins the reviewed price strategy and monthly benchmark,
not arbitrary code, a new data grant or a new calendar.

## Preview, then confirm

预览时分开说明基准规则与策略代码。创建策略包不代表已经取得 Discovery 数据，
也不授权读取 Validation 数据。用 [术语表](../../../GLOSSARY.md) 解释旧字段，
不要改写旧策略、摘要或回执。

Use the configured workspace Python with PrajnaTrade installed (or `PYTHONPATH`
pointing to the platform's `src`). Define uses the Strategy Workspace recorded
by [setup](../../../docs/workspace-setup.md) when run from the outer research
workspace or one of its subdirectories. Use `--workspace` to select another
outer workspace. For a standalone external strategies directory, pass
`--strategies-root` or set `PRAJNA_STRATEGIES_DIR`. Keep private strategies
outside the public platform repository. Setup handles workspace initialization
and client skill registration.

Run the public command **without `--confirm` first**, substituting the confirmed
pool. This reproducible example is synthetic only, not market evidence;
`STRATEGIES_ROOT` denotes an existing external directory:

```sh
python -m prajna_core.registry.define \
  --strategies-root "$STRATEGIES_ROOT" \
  --pool SYNTHETIC_ETF_A SYNTHETIC_ETF_B --frequency 1d
```

The JSON preview is read-only, including in an empty data workspace. Explain:

- Coverage and available dates are **unknown**, not missing or verified.
  Define does not fetch, scan market evidence, or read research-run results.
- The manifest uses `history_range: auto`: acquisition must discover the widest
  evidenced history per symbol through the latest settled session and resolve
  the common research interval. Do not invent dates or silently replace an
  existing explicit range.
- Defaults are `strategy_id: etf_daily`, `observed_union`, unadjusted daily
  observations and whole-lot execution at the next observed open. The benchmark
  decides at the first observed close each month and trades at the next observed
  open for a monthly basket. Show this separately from strategy code, which
  controls its own schedule and starts with a **cash-only starter decision**, not a researched
  trading strategy. `warmup_sessions: 0` / `history_requirements: {}` mean the
  starter has no lookback, not that future strategy histories may be fabricated.

Use `--benchmark SYMBOL` to select a single member of the pool, or pass two or
more distinct pool symbols in the same flag for a monthly equal-weight basket.
A basket preview shows normalized members and frozen rule versions. An invalid
selection is an error, not a request to choose the first symbol. Define accepts
the configuration and does not run a benchmark or attest for research readiness.

Show the proposed manifest, defaults and file list. Ask for operator
confirmation **before any strategy artifact is written**. After confirmation,
rerun the same command with `--confirm`. If the operator changes the pool,
frequency, benchmark, name or brief, preview again before confirming. An existing package
is an error; never overwrite it or choose a new name silently. An optional
`--strategy-id lower_case_name` selects another package name.

Only if requested, include `--brief "editable research notes"` in the preview
and confirmed command to create `brief.md`. It may contain a hypothesis,
benchmark or cost assumptions and remains editable. Omitting it does not block
registration, data planning or Discovery. Existing Registry sealing includes
all package assets, so later edits change code identity; no brief freezing or
Formal Validation step is introduced here.

## Configuration

Show `effective_config` and `config_sources` from the preview. First set value
wins per field: explicit command flags, strategy (`--strategy-config FILE` when
creating), workspace (`.prajna/defaults.json`), then platform. Both files are
partial JSON objects, e.g. `{"transaction_cost_bps":0,"slippage_bps":0}`.
Supported keys are `initial_cash` (default CNY 1,000,000),
`transaction_cost_bps` and `slippage_bps` (5 each per side), `date_axis`
(`observed_union` or `authority`), `frequency` (`1d`) and `benchmark`
(one symbol string or an array of at least two distinct pool members).
Explicit zero costs are valid; do not use null for an unset key.
Use `--initial-cash`, `--transaction-cost-bps`, `--slippage-bps` and
`--date-axis` for direct selections. The platform uses a-stock-data and
100-unit lots for supported daily ETFs.

Creation saves the date axis, frequency and benchmark in the manifest.
Explicit strategy and creation-time cash/cost choices are stored in
`config/defaults.json` inside the sealed package; other money settings
remain inherited for new runs. Later plan, sync and Discovery overrides
do not rewrite these files. Existing receipts are not new requests:
never re-resolve workspace settings for archived evidence.

## Handoff

Verify the created package through the public metadata-only registry:
`python -m prajna_core.registry --strategies-root "$STRATEGIES_ROOT"`.
Hand the accepted `manifest.yaml` to `prajna-data`, not a separate list of
symbols or invented date parameters. Trusted tooling can load its validated
requirements with `prajna_core.registry.load_package(package_dir)`.

Automatic history is a request, not coverage evidence. Resolve it with
`python -m prajna_core.data plan|sync --strategy <id>`
(see [`prajna-data`](../prajna-data/SKILL.md)); the explicit-range
`sync_requirements` still refuses unresolved automatic history before data access.
Preserve any explicit dates, warmup and history requirements on existing
packages. During Discovery, declare any new lookback using genuine authorized
historical observations and request a materialized Discovery 数据 projection;
never read raw Builds, retained Validation 数据 or trusted stores.

The saved [synthetic package](../../../examples/define/etf_daily/manifest.yaml)
is reproduced by the example command plus `--confirm`. It needs no brief,
manual dates or manual warmup.

## Existing workspaces

Do not recreate an existing package to change its date axis. Use the reviewed
[upgrade procedure](../../../docs/workspace-setup.md) as the workspace operator:
preview `prajna-setup upgrade --revision <full-sha> --migrate-strategy <id>`,
show old and proposed settings, then add `--confirm` only after explicit approval.
Omitting the strategy flag leaves editable manifests unchanged; a temporary
request override does not migrate anything. Frozen packages and receipts keep
their original identities. Switch to the environment in the upgrade receipt.
