# #196 / #216: synthetic verification map

**Scope: synthetic fixtures and historical replay only.** This is a map of
checks, not a passing verdict, a real ETF run or forward performance. Record
the reviewed SHA, actual results, skips, blockers and both review axes on
the integration PR. No private workspace, live providers or Validation
allowance are needed.

Use a host with the supported OS isolation and the locked test dependencies.
Run `scripts/test.sh full` or target a row, for example
`scripts/test.sh -q tests/test_v2_shadow_update.py`. The fast suite skips
isolation checks; it cannot establish the complete workflow. For the public
entry points see [the five skills](../architecture/v2-overview.md#3-six-core-modules--skills-boundary)
and [workspace setup](../workspace-setup.md).

| [#196](https://github.com/ZombieIce/PrajnaTrade/issues/196) check | Observable behavior | Synthetic suites under `tests/` |
| --- | --- | --- |
| 1 | Clean and 0755 setup, single/basket defaults, no default disclosures, repeated acquisition | `test_workspace_setup.py`, `test_v2_define_cli.py`, `test_v2_observed_history_cli.py` |
| 2 | Full-pool November snapshot before December exists; not a shared-only refresh | `test_v2_shadow_update.py` |
| 3 | Four threshold variants, original opening anchors, partial fills and retries, strategy vs benchmark | `test_v2_threshold.py`, `test_v2_discovery_scan.py` |
| 4 | Isolation denial and host retry, independent workers, measured replay | `test_v2_observed_discovery.py`, `test_discovery_workspace.py`, `test_v2_replay_worker.py` |
| 5 | Freeze and authorize; overlapping use, visibility, incomplete marks, underperformer admission | `test_v2_observed_validation.py`, `test_v2_shadow_account.py` |
| 6 | Release Dec 1–11 observations gradually, repeat Dec 12; catch up without duplicate fills, never forward | `test_v2_shadow_update.py`, `test_v2_shadow_account.py` |
| 7 | Override precedence and zero costs, lots, archive reuse, cycle overlap, names and old replay | `test_v2_define_cli.py`, `test_v2_observed_history_cli.py`, `test_v2_observed_discovery.py`, `test_v2_research_cycles.py`, `test_v2_legacy_discovery.py` |
| 8 | 10- and 27-variant grids, serial/parallel parity, independent failures and reuse | `test_v2_discovery_scan.py`, `test_v2_scan_schedule.py` |
| 9 | Offline locks and added dependencies, resource diagnostics and state isolation | `test_v2_compute_environment.py`, `test_v2_replay_worker.py` |
| 10 | Resume 30 of 100; acquisition cancellation, Validation recovery, idempotent Shadow updates | `test_v2_scan_schedule.py`, `test_v2_observed_history_cli.py`, `test_v2_observed_validation.py`, `test_v2_shadow_update.py` |
| 11 | Read-only verification, repair, staged upgrade and rollback, previous identity | `test_workspace_setup.py`, `test_v2_legacy_discovery.py` |

The November fixture for 511260, 513300 and 518880 uses invented prices.
December is introduced only after the cut and simulated admission. Replay
assumes the release was admitted at the frozen final signal cutoff. See
the [Shadow contract](../contracts/observed-shadow.md) and [policy
conflicts](../adr/README.md) before interpreting a reported result.
