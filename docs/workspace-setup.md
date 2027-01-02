# Single-package workspace

[English quick start](../README.md) · [中文快速开始](../README.zh-CN.md) · [Scope and transition](architecture/v2-overview.md#scope-and-transition)

Use this section for the `prajna` package shipped by [#478](https://github.com/ZombieIce/PrajnaTrade/pull/478).
For a pinned V2 installation, keep its original environment and use the
[archived setup instructions](https://github.com/ZombieIce/PrajnaTrade/blob/86de436d340a5fa01d1a86ab5e7bce239a87b88c/docs/workspace-setup.md#v2-workspace-setup-172) only with that release.

[ADR 0007](adr/0007-v3-unified-strategy.md) requires no workspace migration or new setup for Step 1.

## Before the first run

1. Install in a separate checkout using the [quick start](../README.md#check-the-environment).
   The distribution is `prajnatrade`, the import is `prajna`, and the only console
   script is `prajna-discovery`. Check the active executable with
   `command -v prajna-discovery` and `prajna-discovery --help`.
2. For lake-backed research the operator provisions the signed DuckLake and
   SQLite Scanner extensions for DuckDB 2.0.1 on the host. The lake loads
   them locally with automatic installation disabled. The help screen
   alone cannot verify them. See the [installation tests](../tests/README.md).
3. ETF strategy execution and stock decisions driven by a fixed factor
   require native macOS sandbox support. Running inside another sandbox
   can prevent worker startup. Stop if isolation is unavailable. A successful
   help command or built-in stock Discovery run does not test this boundary.
4. Use an approved study with a declared strategy or research settings,
   an admitted date range, symbols and warm-up. The workspace must already
   have the named window or its approved local intake plan and inputs.
   Installing the package does not supply market data or contact a provider.

| Shell variable in the examples | What it points to |
|---|---|
| `PRAJNA_DATA_DIR` | Existing, private, owner-controlled directory. Export this variable for the command. It holds `owner.sqlite` for scope, usage and revocation records. |
| `STOCK` or `ETF` | Prepared stock or ETF workspace. Pass exactly one with its matching option. |
| `STOCK_ACCOUNT` or `ETF_ACCOUNT` | Separate output path for the study. For a first named run, choose an unused path under an existing parent. Let the command create the account directory. A pre-created empty directory lacks the required database. A returning user selects the same root containing `state.sqlite`. |

Use direct absolute paths without symlinks. Keep the account outside the
workspace and the trusted directory. Neither may be nested under the account.
The trusted and account directories must be private to their owner. The
variable names for workspace and account are shell examples. Only
`PRAJNA_DATA_DIR` is read from the environment in this table.

## Named research

With a stock study named `three`, use the same binding for all three commands.

```sh
prajna-discovery --root "$STOCK_ACCOUNT" run three --stock-workspace "$STOCK"
prajna-discovery --root "$STOCK_ACCOUNT" show three --stock-workspace "$STOCK"
prajna-discovery --root "$STOCK_ACCOUNT" audit three --stock-workspace "$STOCK"
```

For the ETF example, keep the ETF workspace and its own account together.

```sh
prajna-discovery --root "$ETF_ACCOUNT" run history-a --etf-workspace "$ETF"
prajna-discovery --root "$ETF_ACCOUNT" show history-a --etf-workspace "$ETF"
prajna-discovery --root "$ETF_ACCOUNT" audit history-a --etf-workspace "$ETF"
```

- **Reuse a window.** Keep the study name and supply the same variant
  options for later views. Within Discovery, `--start` and `--end` select
  admitted sessions, `--symbols` selects a subset, and `--period` must fit
  the approved warm-up. For an ETF strategy, the data requirement must
  explicitly allow a smaller pool (`allow_subset`). Keep the required
  strategy history and at least two study sessions after warm-up within
  the package's date range.
  Reuse admitted versions without downloading or packaging them again.
- **Preview a named ETF study.** `prajna-discovery --root "$ETF_ACCOUNT" preview history-a --etf-workspace "$ETF"` reports the selected window, strategy parameters, pricing and reviewed/unknown income coverage. Apply the same subset, date and parameter flags as `run`. Preview requires an existing frozen named Data window. If absent, it refuses instead of preparing or importing it. It does not open a research account, write Data or execute trades. The receipt includes scope and data kind; reviewed coverage alone is not a strict execution approval.
- **Read ETF income results.** Raw-price studies do not include dividends.
  For a named ETF Discovery study explicitly declared with
  `pricing: income_trial` and `time_basis: historical_replay`, use the
  same `run`, `show` and `audit` commands and account binding. It requires
  reviewed distribution coverage and retains costs, lot sizes and suspensions,
  but simulates no opening price limits on any scored day. All three accounts'
  simulated fills and resulting balances are affected. Check
  `price_limits_simulated: false` and `execution_note` on the saved report.
  This is not evidence of executable trades. Strict (`standard`) studies
  still require limit evidence; a trial cannot substitute for one or run in
  Validation or Shadow. There is no automatic fallback from strict to trial.
  An approved offline intake plan may refer to already reviewed local issuer notice rows through `terms.reviews` and their SHA-256 evidence. Extend a named prior terms version with `terms.base`; preserve explicit coverage (including known-zero), retain old versions, and stop on unknown, incompatible or withdrawn terms. Only an explicit empty list declares zero notices. Reviewed historical intake may retain an announced future record date without locking entitlements before that date. On extension, each announced record or ex-date that enters the reviewed window must be an actual session. Entitlements lock from the actual record-date holdings, not before that date. Amount-only revisions retain their original dates; date-changing revisions remain unsupported. Historical intake does not supersede strict forward terms. This does not fetch or parse arbitrary issuer PDFs.
- **Read multiple Shadow pairs.** With the existing board entry, `board track0 --paired-with ref0 --also track1 ref1 --mode shadow` selects distinct track/reference pairs in that order. Compare at the common settled day; no common day is pending, not zero. Ordinary refresh reads committed account data only. For a named ETF workspace, add `--etf-workspace "$ETF" --estimate` to the same board command to request one explicit, read-only intraday valuation round rather than start the board. Use existing account controls for pause/resume; an unavailable valuation is not a settled account balance.
- **Compare factors.** Use `compare` on a Development workspace. By default
  it uses saved definitions or starts with momentum and reversal. It reads
  the scoped inputs. Use `show` for a saved account result.
- **Use an external ETF strategy.** Keep its package outside the checkout.
  The default location is `PrajnaStrategies` in the workspace. An operator
  can set `PRAJNA_STRATEGIES_DIR` instead. Select an existing package with
  `--strategy` and pass declared parameters as a JSON object with
  `--parameters`. Use [prajna.contracts](../src/prajna/contracts/).
- **Investigate a refusal.** Check the selected executable, root, study,
  workspace type and current scope. If a delivery or declaration is missing,
  stop and check the original intake. Do not create a new owner directory
  to bypass the failure. Restoring an account cannot reset usage.

### Backup scope

The `backup` and `restore` operations cover the data lake only. Preserve
`state.sqlite` and the trusted `owner.sqlite` separately. For active WAL
databases use SQLite online backup. Copying only the database file can
omit committed changes still in the write-ahead log.

## Existing installations

Keep old accounts, jobs, reports and their recovery instructions with the
matching installation. See the [release references](CAPABILITIES.md#历史安装与证据).
A checkout or install does not migrate an account or reset research history.
