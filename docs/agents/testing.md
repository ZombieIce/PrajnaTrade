# Testing the single-package release

Follow the [test setup](../../tests/README.md). Use invented inputs and a disposable account, data owner and workspace. Test an installed wheel from outside the checkout: the worker and CLI must resolve the installed package, not local sources. Editable and wheel installations must import `prajna`; the two retired package names must not resolve. Keep the external strategy outside the repository and verify an in-repository strategy is rejected.

Run the actual Python 3.12 suite, Ruff and the [CI gate](ci.md). The Ubuntu fast job excludes tests marked `isolation`; only real macOS isolation counts for the native lane. Use the signed local DuckDB extensions required by the tested release. Verify the optional ML4T research stack separately, including a completed Development projection and its authority checks. Collection skips without extras do not prove that stack works.

The [four-module checklist](review-acceptance.md#four-module-review) covers the normal research entry, saved variants, restricted inputs, recovery, independent paired accounts and read-only views. Run long Development windows only through the designated integration lead. Never use private market data, accounts or Validation history as hosted fixtures.

## #430 ETF layout and installed scope acceptance

Prior layout and installed-scope tests apply to the release that produced them. Keep the old installation, its source rights, snapshots and recoverability distinct from the [new package's scope](../architecture/v2-overview.md#scope-and-transition). An accepted archived run cannot qualify a new build or authorize migration.
