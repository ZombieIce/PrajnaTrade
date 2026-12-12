---
name: prajna-shadow
description: Operator-only V2 simulated account and benchmark tracking for an explicitly admitted release, separate from historical replay.
---

# V2 Shadow Live

只按人工准入的发布版本运行冻结的策略代码，不再划分 Discovery 数据和
Validation 数据。向操作者标明实际记账日、来源和模式：历史回放不计入
前向业绩。若三资产示例的 `candidate.alerts` 出现 `retry_limit_exhausted`，
报告暂停调仓及日期，不要自动清仓或重置参考价。

Use the environment from the [setup receipt](../../../docs/workspace-setup.md).
Check `prajna-setup verify --require-isolation` and confirm that the selected
pin exposes the required operator command. If unavailable, report the blocker;
do not fall back to V1, a broker or a best-effort local script.

1. Check the exact immutable release and its human admission from
   [Validation](../prajna-validation/SKILL.md). Never start from a mutable
   package, a Discovery ID, or a receipt alone.
2. Use a separate simulated ledger per release and mode. Explicitly distinguish
   historical replay, synthetic tests and live forward observations. Never use
   account credentials, transmit real orders or count replay as forward returns.
3. Resume at the last committed observation. Preserve pending intent and
   strategy state, skip committed days and report missing data before advancing.
   Infrastructure retries are not trade retries.
4. Report the as-of session, execution status, simulated cash, holdings, orders,
   strategy and benchmark NAV only to the operator. Keep private ledgers and
   Validation details out of Discovery.

### Operator commands for a checked observed Build

Run in the external workspace. `BUILD` is the immutable **market** Build for
the same ordered pool, spanning the original final session through the desired
update. Do not replace the research cycle to get new quotes.

```sh
prajna-shadow step --release "$RELEASE" --mode replay --build "$BUILD" --through 2026-12-01
prajna-shadow report --release "$RELEASE" --mode replay
```

Each step commits at most one new observed date. Check `advanced` and the
actual `as_of_session`, not the requested date. Replay assumes admission at
the frozen final signal cutoff. It never counts as forward performance. For
an explicitly admitted real release and real Build, select `--mode forward`
**without** a simulated clock. No approval at the prior close means no
submission at that close, for either side. Do not change a release ID to a
strategy name or a receipt. If the frozen lock or OS isolation is unavailable,
restore it or retry on the authorized host; never run strategy code here.

See the [account contract](../../../docs/contracts/observed-shadow.md) for
ledger boundaries and interpretation of pending intent versus actual fills.

### Daily update or catch-up

For approved **simulated forward** tracking only, use one external scheduled
invocation per release, after both market settlement and the configured
Shanghai decision clock. Use the verified workspace executable:

```sh
prajna-shadow update --workspace "$WORKSPACE" --release "$RELEASE" --mode forward --sync
```

This runs once, with no resident service. It reuses market windows and
catches up in order without changing the frozen research split. For offline
historical replay in a separate workspace, use `--mode replay --build "$BUILD"
--through YYYY-MM-DD` instead of `--mode forward --sync`. Never supply
a historical clock for forward updates. A replay sync is for isolated
synthetic loopback tests only.

Report `update_status`, actual `as_of_session`, and `advanced`. Do not call
`market_incomplete` (exit 3) or `no_timely_signal_input` an empty trading
day. Inspect coverage and `prajna-data progress --task ID` for a sync. After
a failure, inspect `report`, fix the data or environment and rerun the same
update. Leave committed days and retry counters intact. No new research
cycle, Validation or admission is needed to recover.
