---
name: prajna-define
description: Confirm an ETF pool and daily frequency, preview feasibility without writes, then create a Registry-valid V2 Strategy Package with automatic history and an optional editable brief.
---

# Define a V2 Strategy Package

Use this skill when the researcher wants to define or start a strategy from an
ETF pool. Ask only for **the pool and frequency**. Normalize daily frequency to
`1d`; other markets and frequencies are not supported by this first workflow.
Do not ask for historical dates, a warmup period, a hypothesis or a brief.

## Preview, then confirm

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
- Defaults are `strategy_id: etf_daily`, first pool symbol as benchmark,
  unadjusted daily bars/status/corporate actions, whole-lot actual-open policy,
  no schedule override, and a **cash-only starter decision**, not a researched
  trading strategy. `warmup_sessions: 0` / `history_requirements: {}` mean the
  starter has no lookback, not that future strategy histories may be fabricated.

Show the proposed manifest, defaults and file list. Ask for operator
confirmation **before any strategy artifact is written**. After confirmation,
rerun the same command with `--confirm`. If the operator changes the pool,
frequency, name or brief, preview again before confirming. An existing package
is an error; never overwrite it or choose a new name silently. An optional
`--strategy-id lower_case_name` selects another package name.

Only if requested, include `--brief "editable research notes"` in the preview
and confirmed command to create `brief.md`. It may contain a hypothesis,
benchmark or cost assumptions and remains editable. Omitting it does not block
registration, data planning or Discovery. Existing Registry sealing includes
all package assets, so later edits change code identity; no brief freezing or
Formal Validation step is introduced here.

## Handoff

Verify the created package through the public metadata-only registry:
`python -m prajna_core.registry --strategies-root "$STRATEGIES_ROOT"`.
Hand the accepted `manifest.yaml` to `prajna-data`, not a separate list of
symbols or invented date parameters. Trusted tooling can load its validated
requirements with `prajna_core.registry.load_package(package_dir)`.

Automatic history is a request, not coverage evidence. Resolve it with
`python -m prajna_core.data plan|sync --strategy <id> --supporting-archive ...`
(see [`prajna-data`](../prajna-data/SKILL.md)); the explicit-range
`sync_requirements` still refuses unresolved automatic history before data access.
Preserve any explicit dates, warmup and history requirements on existing
packages. During Discovery, declare any new lookback using genuine authorized
historical observations and request a materialized Development projection;
never read raw Builds, retained Trailing data or trusted stores.

The saved [synthetic package](../../../examples/define/etf_daily/manifest.yaml)
is reproduced by the example command plus `--confirm`. It needs no brief,
manual dates or manual warmup.
