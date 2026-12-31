# Testing

The suite uses synthetic fixtures and runs from the repository root. Provider integration tests use a local HTTP stub.

## Commands

```bash
# Fast mode skips tests marked "isolation".
scripts/test.sh fast

# Full mode: the entire suite, including real-sandbox tests.
scripts/test.sh full

# Anything else is passed to pytest.
scripts/test.sh tests/test_acceptance_cli.py -q
```

`scripts/test.sh` defaults `PYTHON` to `python`, sets `PYTHONPATH=src` and
`PYTHONDONTWRITEBYTECODE=1`, enables `pytest-xdist` (`-n auto --dist worksteal`)
when installed (set `PYTEST_WORKERS=0` for serial runs), and prints the mode
and command. Point it at a specific interpreter with
`PYTHON=/path/to/python scripts/test.sh fast`.

`tests/test_v2_etf_research.py` covers [portfolio Discovery](../../.github/skills/prajna-discovery/SKILL.md#etf-portfolio-preview).
Run installed commands against an external synthetic workspace. The native
macOS cases exercise isolated strategy replay, common dates, comparison,
failure retention and grant-bound recovery. These tests neither establish
real ETF coverage nor record the user's M1 decision.

`tests/test_v2_etf_momentum.py` exercises the installed standalone
[ETF study](../contracts/factor-fixed.md#standalone-etf-momentum-393),
including the native partition allowlist, independent fit authority,
calendar clipping, replay and a simulated L3 provider boundary. No real
personal data or separate strategy package is needed.
`tests/test_v2_etf_momentum_diagnostics.py` covers the distinct diagnostic
grant, legacy report replay, matched time-series association with ties and
constant values, rolling maturity, fixed non-overlap phase, reproducible
block intervals and bounded sample refusal.
`tests/test_v2_etf_trend_pair.py` checks the paired built-in pins, shared matured
cohort, direction disagreements, exact replay and mismatched-study refusals
using synthetic data.
`tests/test_v2_etf_close_extensions.py` covers the close-only breakout event
spacing and gap rules, causal prefixes, mature and clipped labels, fixed
volatility threshold, rejected missing/nonfinite threshold, and exact replay.
`tests/test_v2_etf_volume_study.py` exercises existing synthetic late-volume
exclusions and simulated personal one-day custody: exact narrow supplemental
field authority, original cycle identity, no protected objects, price-only
and overly wide grant refusal, arithmetic audit, replay, and revocation.

`tests/test_v2_etf_framework.py`, `tests/test_v2_etf_multi_study.py`,
`tests/test_v2_etf_board_ux.py` and `tests/test_v2_etf_multi_board.py` cover
synthetic #394 scoped expression evaluation, explicit common cohorts,
precise Build/snapshot grouping, single-group opening and legacy scoring
interval, collection/strategy handoff, private archive enumeration and
loopback session capability/Host/Origin/token rejection. The isolation HTTP
tests use only local loopback; real data and personal #273 experience remain
separate acceptance. The offline synthetic installer includes the declared
board HTML byte-for-byte so strict installed-runtime inventory proof stays
unchanged.


P1-T3 Development/Discovery coverage lives at the three public seams:
`tests/test_dev_projection.py` (full-Build single-cut floor arithmetic,
legacy `discovery_split` cross-check, Parquet/metadata invariance and A-share
precheck inputs), `tests/test_ml4t_research.py` (lagged features, integrity and
cross-cut/missing-session labels), and `tests/test_discovery_workspace.py`
(fail-closed launcher plus real macOS permission matrix and isolated-output
invariance, marked `isolation`). `tests/test_ml4t_research_extra.py` cleanly skips
without optional dependencies and constructs a native ML4T DataFeed when
`.[ml4t]` is installed. The [full workflow](../../.github/workflows/tests.yml) runs both extra modules
with `scripts/ci.py ml4t --extras-only` via the test shell with `.[test,ml4t]`; the existing base and macOS isolation
jobs cover the no-extra and real-kernel boundaries respectively.

For #220, `tests/test_workspace_setup.py` installs a synthetic offline wheel
with the project's console entry points. Check that `prajna-discovery runs`
reads an archived #202 comparison unchanged, rejects operator tasks and that
upgrading both clients preserves custom links. On a native macOS host also run
`tests/test_v2_scan_schedule.py -k discovery_resumes` for a two-variant
synthetic scan paused via the original command and resumed via Discovery.
A changed cost policy must fail before a successful retry schedules just one
remaining variant. No Validation access is required.

For #197, run the public `prajna-data discover` recovery checks on a supported
macOS host with `scripts/test.sh tests/test_v2_observed_discovery.py -k
'authorized_host or script_preflight or script_error'`. The synthetic loopback
fixture supplies the Discovery projection. A nested client refuses the second
OS sandbox; only the test caller retries the identical command on the host.
It checks distinct boundary diagnostics, empty-run cleanup, protected partial
outputs, and byte-identical monthly comparisons across authorized runs. Keep
the permission-matrix and trailing-perturbation checks above in the same gate.

For #202, the same file's `replays_legacy_policy` and `explicit_flat_fee`
tests compare old stdlib-only Discovery against explicit zero slippage and
check the new locked defaults separately. They reconcile both synthetic
ledgers against a CNY 20 minimum fee and a one-run flat zero override.
`tests/test_v2_legacy_discovery.py` checks the explicit-axis case against
`tests/fixtures/issue202/{base,comparison}.json` from `6d95dbf`. To regenerate
on that revision, use its Define with the test pool as both universe and
benchmark and `--frequency 1d`; append `date_axis: observed_union` to the
first requirement. Use the test's synthetic loopback, interval and collection
instant with `sync --date-axis observed_union`; run its original policy under
`discover --run base` on the reported projection. Keep the operator receipt
and comparison unedited. The test also checks that a normal new run remains
lock-bound and that divergent results do not publish.

A single test file, without the wrapper:

```bash
PYTHONPATH=src python -m pytest -q tests/test_acceptance_cli.py
```

[CI](../../.github/workflows/tests.yml) splits the suite across parallel jobs:
`pytest (fast, ubuntu)` runs `-m "not isolation"` with `pytest-xdist` on Linux,
`pytest (isolation, macos)` runs `-m isolation` with `pytest-xdist` on macOS,
and `ruff` runs on Linux. See the [impact selector and full fallback](ci.md)
for Draft and Ready PRs, the short branch’s four-module probes and main push
range verification. Run the relevant CLI tests first for local iteration.
If a provider test raises `PermissionError` while binding a loopback HTTP
server, run that test on the host or use the full CI result for the same commit.

## V2 import boundaries and packaging

V2 setup coverage lives in `tests/test_workspace_setup.py` at
`python -m prajna_core.workspace init|verify|repair|upgrade` (installed as `prajna-setup`).
Offline fixtures use a pinned local Git repository and a real synthetic
PEP 517 wheel with `uv sync --locked`; no market data or external network is
required. Cases cover fresh bootstrap, compatible private sentinels, root and
skill conflicts, revision mismatch, target environment corruption and read-only
JSON verification. A synthetic loopback covers first sync after tightening
existing 0755 storage, plus saved projection checks. Repair tests compare
permissions and file identities, and protect unrelated links and modified paths.
Upgrade covers allowlisted registrations, preservation of user links and old
locks, failed install and retry, and opt-in migration with registry identity
reproduction. Its `isolation` case uses two installed wheels to replay one
synthetic Discovery projection on a non-nested macOS host.
See [workspace setup](../workspace-setup.md) for root precedence, receipt semantics
and separate Codex/Copilot fresh-session discovery checks. `uv` is required for
these tests.

`tests/test_import_boundaries.py` runs in `scripts/test.sh fast` and CI. It
checks static `import` and `from ... import ...` statements in both source
packages without loading them. V1 cannot import V2; V2 can import V1 only
through `prajna_core.adapters.legacy_v1`. Imports between V2 modules must be
acyclic, including dependencies introduced by package re-exports.

The [full workflow’s package imports job](../../.github/workflows/tests.yml)
installs the project in fresh editable and wheel environments and imports
both packages and the bridge from outside the checkout, without `PYTHONPATH`.

## V2 Strategy Packages (#164)

`tests/test_v2_strategy_registry.py` covers external-root selection, manifest
validation, non-executing source/parameter identity, helper/config/rule candidate
invalidation, immutable package sealing, and bounded cold-start history.
Its `isolation` cases exercise the real macOS sandbox at module import,
parameter normalization, and decision time using multi-file synthetic probes.
They deny private Builds, credentials, trusted stores, other ledgers, knowledge
access, direct research writes, and networking; check read-only injected history;
and reject stale approval identities. The fast suite includes the Linux
fail-closed path. Run the file explicitly on macOS to include the OS probes.
See the [synthetic package guide](../../examples/strategies/demo_template/README.md)
for the public registry and restricted runner APIs.

## V2 Define skill (#173)

`tests/test_v2_define_cli.py` exercises the public
`python -m prajna_core.registry.define` process with synthetic ETF symbols:
read-only preview in an empty workspace, explicit confirmation, Registry
consumption without a brief, optional editable notes, no overwrite, invalid
input diagnostics, and rejection of the public repository as a workspace.
It replays the project skill's example from an unrelated working directory and
byte-compares the saved synthetic package. Compatibility checks retain dated
manifest fields and declared warmup, reject malformed history, and ensure the
existing provider sync refuses unresolved automatic history before data access.
No provider network, private research data or Formal Validation is involved.

## V2 automatic ETF history (#174)

`tests/test_v2_auto_history_cli.py` runs the public `python -m prajna_core.data`
process on a `prajna-define` package. Invented Tencent/Sina responses come from
a loopback HTTP fixture. The tests cover:

- read-only planning, then per-symbol histories with different listing dates
  and one 70/30 cut of the common interval;
- per-session retries for interior omissions and pending publication, read-only
  planning from archived coverage, zero-fetch reruns, and identical Build and
  snapshot IDs in a second data root with separate authority and replay receipts;
- late recovered quotes retain actual availability during archive replay; a
  later quote cannot supply an earlier session's previous close or provisional mark;
- quality classes and provisional marks;
- blocking conflicts and unrepresentable sessions;
- A-share replay of open fills, an opening halt and a suspension, plus marked
  unknown-session valuation;
- `discover` failing closed on an unknown, identity-mismatched, or modified
  snapshot or a reused run name.

The `isolation` case proves Discovery reads the projection and is denied
`market_data/` on macOS. The fresh Phase 2 acceptance also runs Setup, Define,
Sync, and native isolated Discovery consecutively in one synthetic workspace.
The target environment installs the actual platform modules and already
available runtime dependencies from a temporary offline wheelhouse; its
commands do not use the checkout's `PYTHONPATH`.

## V2 decision runtimes (#166)

`tests/test_v2_decision_runtime.py` checks the pure reducer against frozen V1
transitions, A-share monthly recovery at the actual next open, and unsupported
ML4T intents without optional dependencies. Its `isolation` case runs the
same demo package through both decision interfaces in the macOS sandbox.
`tests/test_ml4t_decision_runtime_extra.py` requires `[ml4t]`; it reconciles
synthetic #152 smoke 1 (daily `cn_etf` rebalance) by basket, ordered fills, and
daily ledgers. A whole-lot variant also compares the ordered lot legs; the
original fractional receipt has no per-leg submission tape. A gap-open
control distinguishes the next open from either close, and a missing-session
control prohibits late execution.

## V2 trusted governance (#165)

`tests/test_v2_governance.py` tests the public redaction and persistent quota
gate seams. It covers the seven-field summary, finite vocabularies, fixed
precision, leak-free rejections and reader exceptions, Phase 1 E4 restrictions,
cross-round overlapping-session exhaustion with zero additional reads,
independent directions, explicit manual admission, and snapshot binding.
Spawned-process tests exercise abrupt death after debit and a concurrent
last-slot race; all state and data are synthetic and owned by each test.

## V2 Formal Trailing Validation and Human Admission (#168)

`tests/test_v2_observed_validation.py` exercises #205's operator CLI on an
isolated synthetic three-ETF workspace. It covers metadata-only freeze, locked
prior-close warmup, expired legs, actual monthly rebalancing, incomplete
valuation after a six-session gap, a failed restricted worker and denial of
Discovery access to operator records. #206 adds interrupted-use recovery,
17-to-20-session cycle overlap, operator acknowledgment, admission of
a completed underperformer, refusal of incomplete evidence and an edited
strategy requiring separate Validation and approval. No real ETF archive or operator
Validation authorization is used.

`tests/test_v2_formal_validation.py` exercises the demo package through the
real macOS restricted runner and A-share replay. It verifies debit-before-read,
Development-only cold-start warmup, exact Trailing Day 1 scoring, E3 redaction,
receipt replay without rereads, and rejection of modified Trailing rows.
Human Admission tests prove a config-only change cannot reuse a receipt and
pause/retire leave the frozen release unchanged. Fast coverage rejects a stale
submission before any debit or Trailing read and denies admission without a
persisted receipt. Run this file explicitly on macOS for the isolation cases.

## V2 Research Knowledge Base (#167)

`tests/test_v2_knowledge.py` exercises authorized intake, closed read-only
Recall, and the `prajna-retro` proposal boundary. Synthetic cases cover
append-only SQL (including accidental replacement), owned artifact containment
and digest checks, exact partition/lineage checks, retained supporting and
contradicting evidence, stale revisions, concurrent retries, interrupted
publication recovery, and hidden drafts/withdrawals. E3/E4 tests authenticate
the trusted producer, reject forged summaries and Discovery/retro writes,
keep synthetic/replay E4 out of real queries, and verify raw trailing/ledger
perturbations and summary intake never republish or change E0–E2 Recall.
These tests do not replace the separate OS identity/mount boundary.

## Fixed-stock Discovery (#115)

`tests/test_stock_discovery_cli.py` seals two synthetic securities, registers a
local plugin, and reads the persisted Discovery receipt through the CLI. Run
with `PYTHONPATH=src PRAJNATRADE_TEST_CLI_SUBPROCESS=1 python -m pytest -qs
tests/test_stock_discovery_cli.py` (as one command) to print the receipt IDs
and fingerprints. Starting from 10,000 cash with 5 bps fees, the January 2
buy costs 400 × 12 + 2.40 (two 200-share lots), leaving 5,197.60 cash.
The January 3 sale adds 400 × 13 − 2.60, leaving 10,395.00 cash,
5.00 total fees, and zero shares of both stocks.

`tests/test_legacy_etf_artifacts_cli.py` is an opt-in cross-revision check:
point `PRAJNATRADE_TEST_LEGACY_ETF_SRC` at the `src` directory from `2bd3dcf`,
`bcf337f`, or its integration parent `c5c0517`, then run
`scripts/test.sh tests/test_legacy_etf_artifacts_cli.py -qs`. The test writes
the initial snapshot, Campaign, local plugin identity, Validation receipt and
first Shadow day with the historical CLI. It then verifies exact Discovery
replay, formal revalidation eligibility and an appended Shadow day with the
current CLI, without rewriting the existing ETF evidence.
Both strict-close and carry-forward variants run; the carry variant persists
actual whole-lot holdings before appending a multi-symbol suspended day and
preserves the legacy five-ETF symbol order as well as the frozen fingerprints.
`tests/test_plugin_progress.py` also checks that changing any guarded stock
source breaks ETF compatibility, with lot matching checked for lot-enabled
campaigns.

## Custom ETF Shadow mechanisms (#144)

`tests/test_etf_pool_cli.py` drives actual offline CLI subprocesses from invented
archived data through sealing, two locked/passed/approved `manual_tracking`
versions, a shared cash or verified-lot opening, update/tick/alerts/report/compare.
It covers scope/schema/basis and real A-share rejection, pre-close rejection,
timely persisted whole-lot actual-open fills, independent crash/retry commits,
missed deadlines without retrofills, ETF record-date cash without withholding,
confirmed suspended close carry-forward, monthly pause/recovery and historical
versus postapproval period labels. `cli_helpers.cli(clock_at=...)` patches clocks
only inside an isolated child process; production Shadow commands have no clock
override and ignore the research review test timestamp for their wall clock.
Invented `data_kind: real` fixtures test real-path mechanisms only: they never
supply real forward observation or satisfy production onboarding blockers.

Run the ETF CLI file alongside `test_shadow_opening_cli.py`,
`test_asset_class_runtime_compat.py`, and `test_plugin_progress.py`; then use the
opt-in legacy cross-revision check above. Changes to guarded source files require
new **exact** tuples in `runtime_compat.py`, not broad hash exceptions. The personal stock-history transition preserves the previous formal ETF and stock runtime tuples only for the exact reviewed source revisions; `test_asset_class_runtime_compat.py` checks both identities and rejects a changed hash for each guarded source.

## Custom ETF operator read model (#145)

`tests/test_operator_etf_cli.py` reuses #144's two-version workflow through actual
offline CLI subprocesses. It verifies both JSON report formats against committed
SQLite balances/fills/fees, worked prior-close whole-lot estimates, zero-day and
paused evidence versus explicit clean no-target signals, missed deadlines without
invented fill dates, custom-symbol suspension annotations, benchmark membership,
deterministic output and a pinned common interval despite unequal coverage and
benchmark changes. Returns/excess and wealth-ratio drawdowns are checked on a
deliberate mark-to-market dip. Reporting still works with a non-executable local
strategy file and leaves ledger bytes unchanged; a corrupted day in either
selected release rejects without replacing the existing output.

Run this file alongside `test_operator_report_cli.py`, `test_overview_report.py`,
and `test_etf_pool_cli.py`, then `scripts/test.sh fast`. These are invented
real-schema fixtures for synthetic mechanism verification, not production
acquisition or real forward evidence. No runtime-hashed execution source changes
are required for these reporting projections.

## Shadow Live HTML dashboard (#146)

`tests/test_tracking_dashboard_cli.py` uses #144/#145's two-version fixtures
through actual offline Operator CLI subprocesses. It covers both HTML entry
points, empty/single-day/scheduled/paused/clean-hold states, dynamic symbols,
inline JavaScript syntax (`node --check`), escaping, committed fills and costs,
read-only scheduler/dividend audit, and unequal committed coverage.
The funding regression reuses the supported synthetic stock-income policy
(ETF pools deliberately reject that A-share policy), admits two idle strategies
through CLI Validation/review, and checks both HTML entry points against
100000 → 200000 → 150000 raw NAV with flat flow-adjusted wealth and drawdown.
These invented real-schema fixtures verify synthetic mechanisms only.

For HTML interaction changes, also execute the actual offline Chromium smoke:

```sh
PYTHONPATH=src python -m pytest -q \
  tests/test_tracking_dashboard_cli.py::test_cli_dashboard_locked_calendar_and_escaped_review_for_browser \
  --basetemp=/operator/dashboard-tests
PRAJNATRADE_PLAYWRIGHT_MODULE=/operator/browser-tools/node_modules/playwright \
PLAYWRIGHT_BROWSERS_PATH=/operator/browser-tools/browsers \
node scripts/test-tracking-dashboard.cjs \
  /operator/dashboard-tests/test_cli_dashboard_locked_cale0/overview.html \
  /operator/dashboard-tests/test_cli_dashboard_locked_cale0/single.html
```

Use a persistent test-state directory **outside Git**: the trusted local-data
store rejects in-repository state. Supply an installed Playwright module and
its Chromium build compatible with the local Node version (Node 18 works with
Playwright 1.48.2). Browser tooling is separate from application dependencies.
The smoke opens CLI-generated `file://` pages with networking offline,
asserts zero outbound requests including attempted requests, and checks
HiDPI stores, crosshair synchronization from all three canvases, numerical
benchmark recalculation with locked dates, all horizon pills, keyboard
navigation, series toggles, ratio drawdown, both themes and the single report.
It prints bounded JSON evidence and fails on JavaScript errors.
Optionally supply the funding regression's `overview.html` and `single.html`
as the third/fourth paths to check flat return/drawdown metrics in Chromium
while switching to the distinct raw-NAV view.

## Frozen Shadow opening accounts (#122)

Run `scripts/test.sh tests/test_shadow_opening_cli.py -q`. Every operator
action uses a real offline CLI subprocess. The fixture seeds approved
synthetic manual tracking releases because the stock Formal Validation
producer is a separate ticket.

The cash-only account starts with 1,234 and no shares despite 400 shares
at the end of Discovery. Two versions reuse a frozen opening of 1,150
shares (950 core, 200 swing). With record-date proof for 300 shares at
2.00 per share, first-close NAV is `1,234 + 11,500 + 600 = 13,334`.
Without proof the same holdings give 12,734, no receivable and an explicit
evidence gap. After one version sells 200 at 10.00 and both evidenced versions
receive 600, their cash is respectively 3,834 and 1,834; the version without
proof still has 1,234. Retrying preserves each report and committed hash. The
test also checks a documented zero entitlement, an acquisition date that
cannot justify a sale and rejection of a bind after first-input freeze.
The combined stock income case opens with 200 shares, a 600 receivable and
a 400 deposit: first-close NAV is 4,234, but the investment base is 3,834.
A 100 withdrawal and a 200 market gain leave 200 investment P&L and a
return of `200 / 4,134`. Paying the dividend does not change NAV, and
aggregate entitlement evidence alone does not establish record-date tax lots.
For reconciled opening lots, 200 shares sold before payment with a CNY 2
dividend and a 20% simulated tax produce CNY 80 withholding in both
historical replay and Shadow. A separate public Shadow comparison charges
neither a CNY 400 deposit nor a CNY 800 withdrawal to investment performance.

`tests/test_stock_snapshot.py` uses only invented values, including a real-schema
fixture for local stock sealing and controlled formal replay. It also checks
that a dividend published on the final development day but first available
after the frozen cutoff does not change the development fingerprint.
`tests/test_stock_validation_cli.py` verifies the same frozen cutoff is used for
settlement and cash evidence and that a confirmed baseline needs its exact
operator-configured plugin revision before formal replay can count a use.

## Custom ETF pools (#142)

Share split/consolidation announcements on ETFs need an `ex_right_reference` equal to prior close / ratio (within two ticks); otherwise sync rejects or export blocks (`share_adjustment_reference_unverified`/`_mismatch`). `tests/test_asset_class_runtime_compat.py` pins the pre-asset_class A-share stock-universe runtime identity.

Run `scripts/test.sh tests/test_etf_pool_cli.py -q`. A `stock_pool` may declare
`"asset_class": "cn_etf"` (omitted means `cn_a_share_main_board`) with SSE
`51xxxx`/`56xxxx`/`588xxx` and SZSE `158xxx`/`159xxx` codes; mixed ETF and stock
pools, wrong-exchange codes and a `dividend_tax_policy` are rejected. The
checks live in `asset_class.py` so the legacy five-ETF runtime identities are
preserved (only the `snapshot.py` hash is registered in `runtime_compat.py`).
ETF pools replay as `cn-etf-market-replay-v1`: 0.001 ticks, daily bands from
the exchange `price_reference` with a source-attributed `price_limit_rate`
(0.10 or 0.20) in the listing profile, no dividend tax, and the documented
`actual-open-lot-v1` next-session open convention in `quality.etf_replay`.
Missing or conflicting calendar (SSE and SZSE), listing, bar, status or
dividend evidence becomes a `market_export_blockers` entry that fails
`data export-snapshot`. A `dividend_query` evidence file with
`status: "no_events"` covering the range is non-blocking; `error`, partial
coverage or no query is blocked unless a dated event-only implementation
passes the downstream economic/payment checks. Announcements never clear
explicit query failures or incomplete range coverage, and undated proposals
are insufficient. Per-session tests remove individual status records or only
their `status` field while retaining quotes/reference prices; each missing
session must remain blocked. Issuer ETF distributions cover gross CNY action
export, prospective late cash correction, research coverage, sealability and
rejection of mismatched security class, foreign currency and missing pay dates.
The formal acceptance test runs `data sync` through a
Formal trailing Validation with invented real-schema evidence (mechanics only).

## Incremental ETF pool sync (#143)

`tests/test_etf_sync_cli.py` exercises Route A incremental custom-ETF pool sync
(`data sync-pool`) and next-session Shadow feed export (`data export-shadow-feed`)
against an offline loopback HTTP stub (`PRAJNATRADE_TEST_PROVIDER_URL` +
`PRAJNATRADE_TEST_ISOLATED=1` + explicit `PRAJNATRADE_TEST_NOW`). Starting from a
local `exchange-records-v1` seed (annual SSE calendar and per-ETF
`security_profile` listing/price-limit rules), tests verify: Tencent unadjusted
daily bar 3-host rotation (`fqkline/get`), TDX post-close archive
(`g4day/{ymd}.zip` `.cod`/`.md1`) exact share volume, ex-dividend `price_reference`
(`0.001`-tick precision), and explicit whole-day suspension (`OHLC=0, volume=0`),
SZSE `CATALOGID=1798` paginated `partial_halt` / `suspended` statuses and `annList`
dividend disclosures, EastMoney `ann_type=FUND` paginated SSE notices with selective
halt/dividend PDF text extraction and fail-closed blocking on unparseable halt PDFs,
Sina `qfq.js`/`hfq.js` `s`/`u` factor invariants (`qfq.u + hfq.u` and
`qfq.s * hfq.s`) and fail-closed blocking on unverified dividend events, omitted-`--start`
automatic missed-day backfill after prior `current` sync, skipped-session refusal
on explicit `--start`, unpublished next-session calendar refusal, transport hardening
(`ssl.OP_IGNORE_UNEXPECTED_EOF`, `Connection: close`, retries, and serialized
EastMoney host throttling), and `data export-shadow-feed` consumption by
`shadow update` / Formal trailing Validation. Run alongside
`tests/test_etf_pool_cli.py` and `tests/test_issue128_market_cli.py`.

## Purpose-specific stock execution across Discovery and Shadow (#116)

Run the offline public-CLI reconciliation:

```bash
PYTHONPATH=src PRAJNATRADE_TEST_CLI_SUBPROCESS=1 python -m pytest -qs \
  tests/test_stock_discovery_cli.py -k purpose_stock_orders
```

Starting with 20,000 cash and a 10.00 unadjusted open, both stages record:

| Execution session | Order and acquired/consumed lot | Core | Swing | Fee | Closing cash |
| --- | --- | ---: | ---: | ---: | ---: |
| 2099-01-02 | Buy 900 core; create `600001:2099-01-02:core` | 900 | 0 | 4.50 | 10,995.50 |
| 2099-01-03 | Buy 100 swing; create `600001:2099-01-03:swing` | 900 | 100 | 0.50 | 9,995.00 |
| 2099-01-04 | Request 300 swing; sell 100 from `600001:2099-01-03:swing` | 900 | 0 | 0.50 | 10,994.50 |

The sale leaves 200 shares (2,000.00 gross) unfilled with
`purpose_quantity_limit`; the original core lot is unchanged. The test
prints both receipt locations and the reconciled fills and day records, checks
total fees of 5.50, and confirms that a repeat Shadow update does not replace
the committed day.

## Formal stock comparison (#123)

`scripts/test.sh tests/test_stock_validation_cli.py -q` uses real offline
subprocesses and trusted stores outside Git. It checks V1 identity and both
formal opening accounts (cash-only and evidenced lots/receivables), reset
after a Discovery order shortfall and persisted progress, first-trailing-day
execution with prior history, hand-reconciled fees and relative metrics,
operator-only plugin admission, quota/reuse and human review. Separate
receipts distinguish missing execution and dividend payment evidence from a
feature-only gap. Legacy ETF identity is covered by
`tests/test_legacy_etf_artifacts_cli.py`.

## Point-in-time dividend disclosures (#118)

`tests/test_dividend_facts.py` checks the Discovery plugin context and the
public `dividend_facts.for_decision` projection with offline synthetic
observations: proposals, implementations and corrections appear only after
their evidenced availability cutoff; source observations remain distinct;
per-ten-share amounts normalize to per-share amounts in the original currency;
and conflicts and missing fields are explicit. The corresponding
`test_discovery_seals_dividend_disclosures_at_their_publication_dates` case in
`tests/test_snapshot_cli.py` verifies immutable sealed reads across three
decision dates and keeps the original currencies and disclosed CNY payout
amount. `tests/test_real_snapshot.py` also seals a source-attributed fact in a
schema-2 real-shaped fixture; its evidence is synthetic and does not claim
real-market verification. Run these fast tests with:

```bash
scripts/test.sh tests/test_dividend_facts.py tests/test_snapshot_cli.py tests/test_real_snapshot.py -q
```

The public stock-path acceptance uses a frozen two-stock pool and registered
local plugin in real CLI subprocesses:

```bash
scripts/test.sh tests/test_stock_dividends_cli.py -qs
```

The fixture freezes a 15:30 Asia/Shanghai decision cutoff. The proposal is
first visible on January 3 and cannot supply a CNY cash yield. On January 5
the implementation supplies CNY 0.30 per share, giving `0.30 / 13.10` even
though the pay date is unknown. The January 8 correction arrives after the
cutoff and first changes the yield to `0.40 / 13.10` on January 9. The older
snapshot replays the original decisions and fingerprints. The test prints
the experiment, Campaign, snapshot, partition and receipt file identifiers.
It does not exercise dividend settlement (#119).

## Plugin progress and Shadow recovery (#121)

Run the offline stock acceptance through both public CLIs:

```bash
PRAJNATRADE_TEST_CLI_SUBPROCESS=1 scripts/test.sh tests/test_stock_progress_cli.py -qs
```

The registered plugin starts with 900 core and 100 swing shares acquired
through actual fills. A 3,000.00 swing sell request fills 100 shares at 10.00.
The plugin stores the remaining 2,000.00 and requests it on the next session,
which fills nothing. Cash remains 10,994.50, fees total 5.50, and the original
900-share core lot is untouched. Mutating the strategy context does not
change the trusted order evidence, cash, positions, or acquisition lots.
Two Discovery submissions produce identical results and fingerprints. A
second tracking version independently retains a 1,000.00 remainder.

The two failpoints interrupt the partial-fill day before commit and after
commit but before reporting. Both same-day retries match the uninterrupted
committed result and hash, with no second fill, order, or progress update.
The test verifies this using the public `shadow report` and prints both
tracking IDs and recovery statuses. `tests/test_plugin_progress.py` keeps
separate regression coverage for ETF strategy progress and compatibility.

## Isolation tests

Some tests exercise the real macOS `sandbox_init` boundary (isolation,
protected evaluation, release, and shadow paths). That requires the process to
be able to install a seatbelt profile, which fails when the suite itself is
already running inside the DSH sandbox — a nested sandbox cannot create its own
boundary. Those tests are marked with the `isolation` pytest marker (registered
in `pyproject.toml`):

```bash
python -m pytest -q -m isolation     # only the real-sandbox tests, on the host
python -m pytest -q -m "not isolation"
```

In a nested/agent session use `scripts/test.sh fast`; run `full` on the host or
let CI do it. A failure that names `sandbox_init`, `sandbox_install_failed`, or
an unavailable sandbox runtime is usually this boundary, not a product bug —
confirm on the host before changing code.

## Snapshot schema and execution-rule changes

For changes to the snapshot schema or matching rules, verify both the
acquisition conversion and direct `snapshot seal` with synthetic inputs.
Use the same cases to check the public manifest and the Formal Validation
preflight. A known blocking gap names its session and symbol and leaves the
allowance at zero before the trailing read. Use the matching tests to verify
fills and cash, including the effect of realized sell proceeds.

Check Protected Evaluation's supported versions at its public plan entry
point and the frozen runtime fingerprints for changes to shared execution
dependencies. Include these checks when the affected consumers are outside
the diff. The module and test entry points are in
[Architecture](architecture.md).

## Research Loop and Evidence Loop tests (#43)

`tests/test_operator_report_cli.py` exercises the operator-only single-release
handoff on offline synthetic fixtures, including committed-day order and account
reconciliation, pending and unfilled orders, an independently verified
historical preview, partial batches, trailing reuse, missing or tampered
bindings, frozen close and action-adjusted carry-forward valuation, read-only
databases and the agent disclosure boundary. Its schema-3
fixture is synthetic data labelled `real` to exercise the real-schema rules;
it is not real-market evidence.
It also protects the unchanged legacy-v1 JSON, compact-v1 omissions and
recomputable source hashes (including the original trusted approval decision),
deterministic path-free handoff, in-memory build without full-document
serialization, atomic output failure behavior, and controlled HTML's
`0600`/no-symlink boundary.

`tests/test_discovery_compare.py` exercises the shared comparison seam with
synthetic experiment and release subjects: independent same-cost excesses,
legacy evidence disclosures, baseline identity conflicts, frozen calendars
and metric-specific valuation coverage. Unequal valued dates alone do not
invalidate endpoint return or ending equity; different Sharpe return windows
limit Sharpe excess and strict ranking, while turnover uses traded notional
over initial cash rather than NAV coverage. `tests/test_overview_report.py`
checks the release-overview integration and suppresses conflicting excess in HTML.

`tests/test_preapproval_compare_cli.py` drives the operator-only pre-approval
comparison on synthetic Campaigns and recorded experiments. It checks strict
plugin/Python identity and runtime pairing, frozen basis and baseline conflicts,
absolute-drawdown rankings, reversals, ties, missing metrics and duplicate
matches; agent access, active SQLite logs, missing tables, output aliases and
partial atomic publication; frozen Candidate/Research Loop cross-checks and
path/source redaction; and offline cost-isolated, gap-aware HTML. Its optional
Validation comparison checks paired flags, `not_applicable`/`not_validated`/
`validated` states, current revalidation evidence, trusted-receipt tamper
rejection, quota/database/store immutability and omission of Validation curves.
Its large
receipt case measures the complete real CLI process peak RSS and JSON/HTML byte
counts for two versus four large decision-record inputs, asserts bounded memory,
and hashes `project.sqlite` before and after. Run it alone with:

```bash
scripts/test.sh tests/test_preapproval_compare_cli.py -q -s
```

`tests/test_large_overview_measurement.py` builds offline large synthetic
Discovery receipts and runs the real overview CLI for 1, 5 and 10 releases.
It checks repeatability, input immutability, the JSON size bound and process
RSS/timing measurement. Fixture shape, limits and a measured baseline are in
`docs/acceptance/issue-102-overview-baseline.md`.

`tests/test_experiment_cli.py` also checks that the exact report and cost-policy
experiment source revisions accept the previous declared-history runtime,
while changes to either the source or another runtime dependency invalidate it.

`tests/test_research_loop_cli.py` covers the round contract, locked versions and
Lightweight Validation; `tests/test_version_review_cli.py` covers approve/return/
end, manual simulated-tracking admission and platform-fix revalidation;
`tests/test_corrected_evidence_cli.py` covers corrected-successor evidence
(lineage, frozen interval/data-kind/prior history, recomputed Discovery runs
and the affected diff); `tests/test_evidence_loop_cli.py` covers the observation
recommendation, due/filled/unfilled opportunities, scoped pauses, review
triggers and dual-version tracking. All four are **fast**: they drive the
public CLI on synthetic sealed snapshots, Lightweight Validation runs
declarative strategies in the trusted controller, and the review/evidence tests
build `manual_tracking` artifacts and ledger fixtures directly instead of
running a protected evaluation. They are not marked `isolation`; see
[`tests/README.md`](../../tests/README.md) for the rule if that changes.

## Discovery split tests (#50-T1)

`tests/test_discovery_split_cli.py` covers the opt-in 70/30 split of a
Campaign's sealed Discovery interval. It drives `campaign create
--discovery-split 70/30` and the v2 `round open/submit/status` protocol through
the public CLI on synthetic snapshots, and recomputes the canonical slice
hashes independently (the 15-session fixture seals Discovery=9 and gives
development 6 / trailing 3, a session count not divisible by 10). It checks the
development-only Campaign copy and its stored bytes, runs the same strategy on
two snapshots whose development rows are identical but whose trailing rows
differ and asserts identical signals, fills, equity and metrics, asserts the
unchanged v1 kickoff/locked/receipt shape, and includes one direct unit test of
`snapshot.verify_discovery_split` for tampered descriptors and payloads. The
file is fast and not marked `isolation`.

## Dual-loop synthetic acceptance (#35)

`tests/test_issue35_synthetic_acceptance_cli.py` follows two locked versions
from one 70/30 Discovery split through formal Validation, manual
simulated-tracking approval and daily Shadow Live updates. It verifies the
orders against their next-session terminal states and recomputes the common
interval and both full histories from the verified ledger reports. The test
runs in fast mode. The [evidence index](../acceptance/issue-35-synthetic.md)
lists the replay command and retained artifacts.

`tests/test_operator_report_cli.py` also covers legacy-ledger read-only overview
and comparison, including a commit between report construction and comparison.
`tests/test_read_only.py` checks active writers, WAL and rollback diagnostics.

## Authorized full-history tests (#61)

`tests/test_full_history_cli.py` drives the public `snapshot seal --full-history`,
`campaign create --discovery-split 70/30` and `round open` commands using
synthetic-only fixtures, including schema-2/3 inputs marked as real to exercise
real provenance without using market data. It asserts the 1,094-session 765/329 split, content
fingerprints, warm-up versus actual scoring days, authorization binding, and
disclosure of prior feedback for a successor snapshot with overlapping dates.
The test also confirms that this mode does not turn its research Validation
segment into protected-partition access.

## Actual daily open tests (#56)

`tests/test_actual_open_cli.py` covers the schema-3 real contract and the
`actual-open-v1` execution rule. It owns the reusable synthetic schema-3 fixture
builders (`schema_v3_fixture`, `seal_v3`, `day_at` and the halt/suspension/
conflict mutators); #58 and #59 import them instead of copying them. It seals a
schema-3 manifest and asserts the `execution_evidence` policy block, one row per
non-trading sealed session/symbol, and the `actual_open_after_halt` /
`confirmed_no_trade` / `missing_required_open` / `source_conflict` /
`unknown_status` counts, plus that the historical `gaps` shape is unchanged and
an evidenced actual open is no longer a raw-bar gap. The `execution_evidence`
block carries exactly `policy`, `rows` and `counts` (the manifest's own
`schema_version` gates it; there is no unread inner copy) and it carries
references only: a Final Holdout halted-at-open row (actual open `12.34`) and a
source conflict (`12.34`/`12.39`) must not put either quote into
`snapshot manifest`, no evidence row has an `open` or `open_conflict` key, a
conflict exposes the two sources as `conflict_sources`, and the sealed
Discovery payload still returns its prices. Negative seal cases reject a
missing or unsealed price source, a resumption-status notice reused as the
price source and a price archive reused as the status notice (the evidence role
kinds), a missing `status_evidence_id`, an undeclared `raw_price_basis`, an
actual open whose halt window covers the whole session or whose `volume` is
zero (a hand-built row also checks `is_executable_open` and `unfilled_reason`
directly), a null `open_conflict` that would otherwise hide a trading row's
missing open, and every malformed `open_conflict` (an executable open, fewer
than two sources, duplicate sources, unsealed evidence, non-positive or
identical opens, including on a `trading` row that keeps its other OHLCV
fields, and on a `suspended` row where a no-trade day has no open to dispute)
and a schema-2 row carrying any of the three schema-3 keys. A valid trading row
carrying `open_conflict: null` seals with no execution-evidence row (an explicit
null is absent, not a conflict). The public-CLI
price test runs the same target on a normal-open sample, a resumed-halt sample
with the same daily open and a variant whose execution-day close differs: both
the candidate and the benchmark must produce the same fill date, base price,
quantity, fee, ending cash and sealed `open_evidence`, the close variant may
change only that day's valuation, and a `next-open-v1` control cannot fill the
halted day. A non-zero `--slippage-bps` case repeats the normal-open/resumed-halt
pair and recomputes every fill price as the sealed actual open moved by that
rate, asserts the recorded slippage cost is identical and reconciles the
post-fill cash against the same fee/slippage formulas. A v1 `round validate`
receipt on a schema-3 `actual-open-v1` Campaign asserts the additive provenance
identity. A public-seam check fixes the retrospective rule: a `trading` row
whose actual open is published at 15:05 is executable under `actual-open-v1`
(positive volume still required) while `next-open-v1`/`retry-initial-v1` and
the synthetic `available_at` seam keep their exact 09:30 gates. The file is
fast and not marked `isolation`.

`tests/test_execution_rules_cli.py` owns the matching behaviour of the frozen
execution rules and imports those schema-3 builders. For #58 it drives
schema-3 Campaigns through the public CLI and asserts:

- **Five-ETF basket.** On the entry day one symbol is a confirmed whole-day
  suspension, one resumed with a trusted actual open and three trade normally.
  Four symbols fill at their own actual opens, the suspended one is recorded
  unfilled with `confirmed_no_trade`, and cash, fees, holdings and the reliable
  close valuation are recomputed from the fill rows. The attempt is
  `partially_filled` with `basket_complete: false`, `metrics.orders_partially_filled`
  is one, and `position_evidence` reports the partial build. The equal-weight
  candidate and the frozen benchmark agree on attempts, fills, equity, metrics
  and position evidence. Changing only the suspended symbol's tradability makes
  it fill and the account delta is recomputed from the new fill and the
  proportional scale.
- **Retrospective matching.** The reviewer's repro: five ETFs are ordered
  before the open and one symbol's actual open is 10 in both samples while its
  quote is published only at 15:05. Marked normal and marked resumed-halt, both
  samples fill 5/5 with the same fill date, base price, quantity, fee and cash
  for the candidate and the benchmark; a `next-open-v1` control keeps the 09:30
  gate and records the late symbol as a missing open.
- **Sell then buy.** A declarative `momentum` strategy (`lookback: 2`,
  `top_k: 1`, `cash_if_negative: false`) over engineered per-symbol closes
  starts fully invested in A, then targets B with no original cash. The fills
  are sell A then buy B, B's debit equals A's realized sell net, and quantities,
  fees, cash and the attempt terminal state are hand-recomputed. When A is a
  confirmed whole-day suspension at the switch, the held symbol has no
  trustworthy open: B does not fill, A's shares are retained at the next
  confirmed mark, fees and cash are unchanged, the attempt is `not_filled`, A's
  unfilled reason is `confirmed_no_trade` and the priced buyer is listed with
  `equity_basis_unknown`.
- **Explicit exit vs unknown equity.** With two holdings whose target weights
  are both zero, a confirmed suspension of A leaves the day's equity basis
  unknown but B's exit is sized independently: B sells in full at its trusted
  open, cash equals the realized sell net, A keeps every share and is recorded
  `confirmed_no_trade`, and the attempt is `partially_filled` with
  `filled_symbols: [B]`. The reviewer's suspended-seller sample and the
  weight-positive freeze sample (`equity_basis_unknown` for every
  equity-dependent order) are both covered.
- **Held no-trade equity basis.** With two holdings and a target that asks for
  a positive weight on one of them, a confirmed whole-day halt on the other
  holding leaves equity unknown: no buy or retargeting fill, the priced
  equity-dependent order is `equity_basis_unknown`, while the priced holding
  whose target is zero is an explicit exit and sells in full for its realized
  net. The halted holding keeps its parcel and confirmed-close mark, NAV drops
  only by the exit fee, and the next priced decision sizes and rebalances
  normally. This is the case that used to retarget the priced holdings against
  a reduced open equity and sell them.
- **Build state.** The last positive-target attempt drives
  `position_evidence.basket_build_state`: the five-ETF entry basket is
  `partial`, a completed target is `completed`, and a blocked attempt that
  produced no fill at all is `unfilled` (the blocked switch and the submit-once
  benchmark cover it); no positive target is `none`.
- **Unfilled accounting and no retry.** A day whose five required symbols are a
  whole-day halt, a missing required open, an unknown status and two confirmed
  suspensions records every sealed-row reason, keeps the 100000 cash, and is
  never retried automatically under `actual-open-v1`: the next attempt comes
  from a new strategy decision. The submit-once benchmark records only the
  blocked attempt and never moves cash. The same payload under
  `retry-initial-v1` reuses the blocked signal on the next open and keeps its
  exact legacy attempt shape and legacy metrics/position-evidence key sets.

`tests/test_acquisition_conversion_cli.py` covers the #57 acquisition
conversion without any network or real artifact. It imports the checked-in
`scripts/acquire_real_etf_snapshot.py` by path (its `main` is guarded), feeds
synthetic Tencent-shaped vendor bars and synthetic `open_halt` /
`full_halt_until` notices with synthetic `price_archive`/`halt` evidence items,
and calls the pure `build_snapshot_input` (which delegates to
`convert_raw_bars`). It asserts schema 3, a normal row's vendor open and price
source, the halted row's actual open `10.5` with the vendor `open_source` and a
distinct halt-notice `status_evidence_id`, and the whole-day row's null prices
with its halt notice. A `full_halt_until` notice with a same-day resume keeps
its actual open (the real 2026-11-20 case), while one whose resume is on a later
session covers the day and becomes `suspended`. The same converted document is sealed through the public
CLI and scored under `actual-open-v1`: the `execution_evidence` classifications
are `actual_open_after_halt` / `confirmed_no_trade`, the equal-weight Discovery
fill on the halt day uses base price `10.5` and echoes the sealed
`open_evidence`, and the confirmed no-trade symbol never fills (4/5). The real
45-row verification belongs to actual use. This file runs in fast mode.

## Formal trailing Validation tests (#50-T2)

`tests/test_formal_validation_cli.py` covers protocol-v2 `round validate` and
`round revalidate`. It drives the public CLI on synthetic sealed snapshots with
a 70/30 split Campaign (the 15-session fixture gives development 6 / trailing 3)
and asserts: the receipt's candidate and benchmark are accounted on the trailing
real dates only from the trailing first session with the frozen initial cash
(the trusted receipt carries per-session curves; the published projection does
not), a whole-interval v1 replay is distinguishable, a declared trailing gap
blocks before the read with zero uses, the first read counts exactly once across
a failpoint interruption, resume, terminal-receipt recovery, replay and
failed/insufficient verdicts, an exhausted allowance refuses before the read,
two subprocesses racing the last automatic slot yield exactly one read, a
compliant prehistory scores every trailing session while a short one reports
`SCORING_START_INSUFFICIENT` and keeps its use, later trailing data does not
change the first decision, `round status` audits the allowance counters,
lifecycle and per-version protocol/scoring/warmup/usage, and a trailing-only
corrected successor produces a formal revalidation epoch with the prior receipt
and affected diff while a changed development slice is refused with
`EVIDENCE_DEVELOPMENT_MISMATCH`. The file is fast and not marked `isolation`.

The #81-C cases freeze per-account `position_policy` through the public
`round open`/`round validate` CLI. They reconcile the actual daily cash, NAV and
holdings timeline through a four-to-five-to-four ETF basket, verify independent
candidate/benchmark hold-date counts and intentional-cash permission, and
compare default partial-target disclosure with an explicitly strict end target.
They also check that a completed whole-lot batch satisfies the strict rule,
known Discovery blockers use no read, a valid read counts once, and replay does
not count it again.

## Formal Validation pre-read execution gate and 329-day receipt tests (#59)

`tests/test_formal_validation_cli.py` also owns the end-to-end #56/#59 acceptance
surface. It imports the schema-3 builders from `test_actual_open_cli.py`
(`schema_v3_fixture`, `day_at`, `raw_row`, `make_actual_open_halt`,
`make_confirmed_suspension`, `make_missing_required_open`, `make_open_conflict`,
`OPEN_SOURCE`) and extends the shared builders without changing existing callers:
`split_campaign` and `formal_scenario` take an optional
`execution_rules: str | None = None` that appends `--execution-rules` only when
given (the default keeps every existing record at `next-open-v1`).

- **Pre-read gate.** A schema-3 `actual-open-v1` scenario with a
  `confirmed_no_trade` suspension inside the trailing segment is not a
  `VALIDATION_DATA_GAP`: the read proceeds, records exactly one automatic use,
  and still ends `insufficient_evidence`/`COVERAGE_INSUFFICIENT` because the
  held suspended close is a valuation gap. Evidence explains only the gap kinds
  it proves: keeping a trailing `actual_open_after_halt` row but removing that
  ETF's derived `available_at` on the same day rejects `VALIDATION_DATA_GAP`
  with `counted: false`, 0/1 uses, the `availability` gap naming the
  date/symbol and no receipt/use (`actual_open_after_halt` explains `raw_bars`
  only). A trailing `availability` gap that no `execution_evidence` row
  explains is still unexplained and rejects with `counted: false`,
  `execution_evidence: []` and the per-kind `gaps`. An explicit
  `open_conflict: null` on a valid trailing trading row is not a conflict: the
  manifest has no row for it and the read passes and counts one use.
- **329-day positive.** The fixture is `schema_v3_fixture(1824)` with
  `corporate_actions` cleared and a deterministic `1 + 0.005 * index` drift on
  raw OHLC and derived values, so the momentum candidate buys the alphabetically
  first symbol on the first trailing session. Before sealing, 45
  `make_actual_open_halt` rows are placed on 44 distinct trailing sessions (the
  first trailing session carries two halted symbols, including the candidate's
  symbol) and each row keeps its own drifted actual open. 1824 sessions give a
  1094-session sealed Discovery interval, development 765 and trailing 329.
  `round validate` must return `passed` with `scoring` and both runs at 329
  sessions/329 valued sessions ending on the trailing end, 329-point trusted
  curves per side, `usage.kind: automatic`/`sequence: 1`, exactly one
  `research_loop_validation_uses` row, a candidate and a benchmark fill on a
  halted session whose `open_evidence` equals the sealed `open_source`, and the
  receipt `provenance` carrying `snapshot_schema_version: 3`,
  `execution_rule_version: "actual-open-v1"` and
  `price_basis: "unadjusted_open"`. Replaying the same command returns the same
  `validation_id` with `reused: true` and still one use row (and
  `round status` shows one use).
- **Zero-use negatives.** The same 1824-session recipe with one trailing halt
  row replaced by `make_missing_required_open` (seal stays valid) or by
  `make_open_conflict` rejects `VALIDATION_DATA_GAP` at the gate with
  `counted: false`, `allowance.automatic_used == 0` of 1, the blocking
  `execution_evidence` row naming the date/symbol/classification and reason in
  the message, `gaps: {}`, no terminal receipt, no
  `research-loop-validations` directory, zero use/attempt rows, and
  `round status` still `research` with version validation `not_run`.
- **Receipt identity and legacy readability.** The v2 `provenance` gains the
  three flat keys; a legacy schema-1 `next-open-v1` v1 receipt has no
  `provenance` and its `checks.data_availability.snapshot` keeps the exact
  pre-#56 keys (no `schema_version` leak). A schema-1 formal trailing receipt
  publishes the same pre-#56 availability `snapshot` block, while its
  `provenance` carries `snapshot_schema_version: 1` and the legacy rule; the
  formal identity is read from the sealed read receipt, never from the
  availability block.
- **Discovery/formal identity.** One split schema-3 `actual-open-v1` Campaign
  carries an evidenced halt in the development segment and one in the trailing
  segment. The Campaign evaluation, round kickoff/locked version and formal
  receipt provenance name `actual-open-v1`, snapshot schema 3 and
  `unadjusted_open`, and the Discovery candidate's development fill and the
  formal candidate's trailing fill carry the same sealed `open_evidence` shape
  and the same fee/slippage formula (`price == raw_open`, fee on that price).
- **Formal position prerequisite.** One split schema-3 `actual-open-v1`
  Campaign carries a confirmed suspended symbol on the benchmark's entry day
  (the first trailing session); the pre-read gate accepts it as benign. The run
  proceeds and consumes exactly one counted use, but the benchmark filled only
  4/5 required symbols, so the receipt is
  `insufficient_evidence`/`POSITION_EVIDENCE_INSUFFICIENT` with
  `checks.position.ok` false, both sides' `basket_build_state` published
  (`partial` for the benchmark, `completed` for the candidate), the benchmark's
  four fills and `fill_count` recorded, and the #56 `provenance` identity
  intact.

The 329-day tests are subprocess-heavy (about 8-11 CLI calls each, a ~4.4 MB
payload, ~10 s per test) but not marked `isolation`; the file is still fast
compared with the full suite.

## Manual Validation admission tests (#50-T3)

`tests/test_validation_admission_cli.py` covers the protocol-v2 pause after the
automatic Validation limit and the researcher's manual admission. It drives the
public CLI on the same synthetic 70/30 split Campaigns as #50-T2 (the 15-session
fixture gives development 6 / trailing 3) and asserts: the exhausted limit
refuses before the read while `lifecycle` is `awaiting_validation_admission` and
Discovery experiments/`round submit` keep working, `round admit` records one
write-once content-addressed admission (reviewer, reason, comparison,
selection impact) with no counter change, replays identical content, converges
a trusted-only crash leftover, and refuses conflicting/closed/ended/approved/
unknown/already-counted versions plus v1 rounds, the admitted version's next
validate inserts exactly one `manual` use reflected in the receipt `usage`,
another version cannot consume it, two subprocesses consuming the same
admission or racing the last slot yield one counted read, an interrupted manual
read keeps its use and resume converges, close-at-limit records
`selected_validation`/`validation_allowance`, early no-candidate close with
Campaign budget remaining still works, and a protocol-v1 round keeps its legacy
status/closure/receipt shapes. The file is fast and not marked `isolation`.

## Validation feedback, detail and cross-round reuse tests (#50-T4)

`tests/test_validation_feedback_cli.py` covers the T4 traceability surface. It
drives the agent and operator CLI on the same synthetic 70/30 split Campaigns as
#50-T2/T3 and imports the formal-validation, split, review, admission and
research-loop builders. It asserts: the v2 receipt `summary` (return, drawdown,
costs, fills, verdict reason) reaches `round status` and the agent view while
`equity_curve`/`curves`, ledger/paths, `query_debited`/
`opened_protected_source` internals and review reviewer/reason stay hidden, and
a legacy summary keeps its v1 shape; `round detail` records the question and
normalized records, returns only the requested published blocks, replays without
a new row or Validation use, and rejects unknown/unavailable records and a
version without a receipt; `round feedback` links a detail access and the next
Campaign experiment, replays by content and never consumes a use, and
`revision_of`/`feedback_ids` are validated provenance outside `version_id`, with
V2 re-scored on the same protocol, trailing segment, benchmark cash, costs and
thresholds; a returned V1 is re-approved on its stored formal receipt while a
`failed` or `insufficient_evidence` formal receipt cannot be approved; a v2
`round open` discloses the prior round's used interval, overlap and Validation
use history plus its feedback on the same snapshot (or on a corrected successor
with the same frozen development content hash) and reuses the stored disclosure
across the trusted-write crash window while the old receipt keeps reading under
`discovery-replay`; and a
synthetic #35 chain links snapshot, round, version, experiment, real development
and scoring dates, warmup source, allowance usage (including a manual admission
read), feedback, review state and tracking. The file is fast and not marked
`isolation`.

## Docker tests

`tests/test_container_executor.py` exercises the real Docker/Colima boundary for
generated Python and is marked `docker`. It skips cleanly when the Docker CLI,
the daemon or the runner image is unavailable, so the default suite does not
require Docker. To run it, first build the runner image and point Docker at
Colima:

```bash
DOCKER_HOST=unix://$HOME/.colima/default/docker.sock \
  scripts/issue27-runner/build.sh
DOCKER_HOST=unix://$HOME/.colima/default/docker.sock \
  PYTHONPATH=src python -m pytest -q -m docker tests/test_container_executor.py
```

`PRAJNA_ISSUE27_IMAGE` overrides the image tag (default
`prajnatrade-issue27-runner:local`); `PRAJNA_DOCKER_HOST` overrides
`DOCKER_HOST`. The image build needs network for the pinned wheels; the tests
run it with `--network none`.

## venv and pip inside the sandbox

Inside the DSH sandbox, `python -m venv` and `pip install` can fail because
`platform.mac_ver()` comes back empty. Do not try to bootstrap a venv there.
Use an already-created venv outside the sandbox, for example the known working
one on this machine:

```bash
PYTHON=/Users/yibinzhang/go/src/copilot-worktrees/PrajnaTrade/zombieice-fluffy-giggle/.venv/bin/python \
  scripts/test.sh fast
```

That path is machine-local; it exists so a sandboxed session does not have to
create an environment. Do not copy it into committed code or generated
artifacts.

## Checked-in artifacts

Reports and other generated artifacts that are committed (acceptance evidence,
experiment receipts, fixtures) must not contain machine-specific paths. Use
repository-relative paths or placeholders such as `$PYTHON`, never absolute
home-directory or venv paths. A leaked absolute path makes the artifact
unreproducible on another machine and has had to be fixed before.

## Discovery quarterly summaries (#62)

`tests/test_discovery_summary.py` checks synthetic continuous-ledger quarter
arithmetic, including a next-quarter first-day loss, drawdown from the previous
quarter close, missing end/prior NAV boundaries, and retained actual dates.
`tests/test_experiment_cli.py` verifies that a completed experiment's receipt
and later `experiment status` expose the same identity-bound summary, and that
daily-return coverage counts only truly adjacent valued trading sessions.

## Discovery evidence precheck (#63)

`tests/test_formal_validation_cli.py` drives the public `round validate` seam
with synthetic receipts to verify identity binding and pre-read hard-condition
and common-scoring checks. A failed hard condition, unavailable required metric,
unmet scoring prerequisite or mismatched summary leaves the trailing payload
unread and the Validation allowance unchanged; a missing disclosure-only metric
and one-quarter performance disclosure may proceed. Counted Validation replay
and interruption recovery keep #50's existing semantics.

## Frozen decision-pause audit (#82)

`tests/test_formal_validation_cli.py` drives public `round validate` with
synthetic schema-3 snapshots under a frozen 15:30 cutoff. It contrasts timely
confirmed suspensions, post-cutoff evidence, and unexplained/independent
valuation gaps; verifies per-account pause counts, consecutive decision days,
monthly deferral outcomes, no new target, prior-order settlement and daily NAV
reconciliation; and checks default disclosure versus a frozen per-account pause
cap. Invalid evidence and exceeded pre-read caps consume zero Validation uses,
while a legal first read and replay consume one in total. The formal receipt
also publishes the trailing segment's separate pause audit.

## Suspended holding carry-forward valuation (#68: #69, #70, #71)

Three fast, non-`isolation` public-CLI suites cover Spec #68 (ADR 0003) on
synthetic fixtures (including schema-3 `data_kind: "real"` fixtures used
strictly for provenance and evidence semantics, plus schema-1/schema-2
controls):

- `tests/test_suspended_valuation_cli.py` (#69 / #68-A): drives `snapshot seal`,
  `campaign create --valuation-policy carry-forward-suspended-v1`,
  `experiment submit`, `candidate freeze` and `evaluation plan`. Verifies frozen
  valuation policy identity and Protected Evaluation rejection, the zero-cost
  100@10 -> 1,000 suspended -> 900 resumed -> -10% drawdown arithmetic with
  source-close/evidence/carried-session audit trails and `strict-close-v1`
  legacy control, candidate/benchmark parity and differing holdings, staggered
  multi-ETF halts and unheld-symbol gap isolation, continuous multi-day
  suspensions across weekends, calendar quarters and `--full-history`
  authorized/scoring end boundaries (plus negative tail-unknown rejection and
  schema-2 real suspended-tail boundary alignment) with quarterly summary
  reconciliation and end-of-period carry-forward disclosure, every failure and
  recovery path (missing authorized prior close, unknown gap, late notice after
  cutoff, conflicting status/trade evidence including whole-session
  `partial_halt` with zero/null volume and a contradictory close, mid-chain
  break, resumed open without close), 61-observation warmup and order-sizing
  independence from carried prices, no lookahead and account isolation, and
  fail-closed unexplained corporate actions during suspension.
- `tests/test_suspended_corporate_actions_cli.py` (#70 / #68-B): verifies
  `snapshot seal` validation and canonical sorting of corporate-action
  `sequence` numbers, evidenced ex-dividend adjustment (`valuation_price` minus
  `cash_per_share`, dividend receivable on ex-date, cash transfer on pay-date
  while still suspended) and share-split adjustment (`shares * ratio`,
  `valuation_price / ratio`) with preserved `source_close_*` and `adjustments`
  trails, same-day sequenced ordering (`div->split` vs `split->div`) and
  resumption without double-adjustment, fail-closed atomic rejection on
  ambiguous order, missing/late terms, `pay_date < ex_date`, and non-positive
  adjusted carried prices, persistence of unresolved corporate-action gaps even
  after exiting the position, per-account isolation, replay idempotency, and
  `strict-close-v1` legacy controls.
- `tests/test_formal_suspended_valuation_cli.py` (#71 / #68-C): drives the full
  70/30 split Campaign -> Discovery -> `round open`/`submit`/`validate`/
  `status`/`detail` flow under `carry-forward-suspended-v1`. Verifies frozen
  policy identity across Campaign, Round, Locked Version, Discovery summary, and
  formal/v1 receipt `provenance.valuation_policy_version`, additive
  `runs.<side>.valuation_summary` (including `ending_carried_forward`) and
  quarterly/trailing ledger reconciliation, distinct drawdown hard-condition
  outcomes (pass within cap, fail violating cap, insufficient evidence),
  zero-use Discovery precheck and sealed-manifest pre-read rejections vs
  one-use post-read holdings-dependent trailing valuation gaps, replay without
  double-debit, legacy `strict-close-v1` receipt readability, and research-side
  agent visibility boundaries.

## Local plugins, after-close decisions, whole-lot settlement & stateful E2E (#74: #75–#79)

Six fast, non-`isolation` public-CLI suites cover Spec #74 on offline synthetic fixtures while preserving all legacy semantics and #35 regressions:

- `tests/test_local_plugins_cli.py` (#75 / #74-A): explicit `--plugin-config` / `--plugin` / `PRAJNATRADE_PLUGIN_CONFIG` registration (`plugin register`, operator-only), AST transitive local dependency closure and SHA-256 fingerprinting (including thin-wrapper imported helpers), rejection of unbindable dependencies / family conflicts / unregistered families / Protected Evaluation plugin attempts, cross-stage verification across Discovery / Formal Validation / Shadow (`PLUGIN_CONTENT_CHANGED` preserving committed Shadow days), and platform-fix revalidation eligibility (`REVALIDATION_INELIGIBLE` when plugin/rules change vs zero-allowance revalidation when identical).
- `tests/test_shadow_feed_v3_valuation_cli.py` (#76 / #74-B): schema-3 Shadow feed validation (evidence roles, conflicts, corporate-action `sequence` sorting), no-lookahead `shadow export-feed`, and Shadow `carry-forward-suspended-v1` valuation (ex-dividend receivable/pay-date transfers, share splits, resumption without double-adjustment, and fail-closed gap/conflict/late-notice blockers).
- `tests/test_decision_timing_observations_cli.py` (#77 / #74-C): frozen `after-close-common-v1` cutoff/timezone and `history_requirements` propagation, common-valid-close selection with whole-day suspension backfill, single-day signal pause on missing/late/conflicting data while prior orders settle independently, and pre-enablement warmup isolation.
- `tests/test_open_lot_settlement_cli.py` (#78 / #74-D, #81-B / #83): frozen `actual-open-lot-v1` and `--lot-size`/`--lot-sizes`, pre-open `open_weight`/`fixed_amount` order freezing, open-time whole-lot matching with sells-first realized proceeds, proportional scaling, `lot_rounding_residual` vs `cash_constrained`, `equity_basis_unknown` with explicit exits & fixed-amount orders still executing, and `daily_simulation_assumptions` disclosure. Public-CLI synthetic cases reconcile pre-allocation target lots, allocated amounts, actual fills, shortfall and completion metrics for $2,050/$3,000 targets against $2,000 cash, non-zero costs across multiple symbols, zero-trade targets and a missing-open reason; Discovery, Formal Validation and Shadow expose matching order evidence, and anchors advance only for complete or zero-trade-satisfied targets.
- The same file covers #117's frozen `dated-trading-cost-v1` schedule: minimum commission, side-specific synthetic taxes and transfer fees change at an effective date; historical replay and Shadow fills share the policy ID and fee breakdown, while unconfigured legacy fills keep the original flat basis-point calculation. Rates in fixtures are synthetic, not current-market claims.
- `tests/test_stateful_rebalance_cli.py` (#79 / #74-E): all 8 strategy state fields and `prior_close_weights` contract across Discovery/Validation/Shadow, zero-trade satisfied target anchor updates (200 held vs 205 target @ lot=100), non-advancement on `cash_constrained`/suspended/partial fills, cross-month signal attribution, non-monthly `risk_control` isolation from `last_monthly_filled_target`, intra-month deferral recovery / whole-month `not_executed` / no auto-resend of submitted partial orders, own initial account startup (`initial_cash`/`initial_positions`) & warmup, restart/replay idempotency, and `shadow migrate-state` for both uniquely reconstructible and `STATE_NOT_UNIQUELY_RECONSTRUCTIBLE` ledgers.
- `tests/test_issue74_e2e_synthetic_acceptance_cli.py` (#79 / #74): full public-CLI E2E synthetic acceptance reusing #35 helpers across seal → plugin register → campaign → Discovery → Formal Validation → platform-fix revalidate → manual approval → `shadow export-feed`/`update`/`report`/`compare` + replay, with exact day-by-day expected/actual reconciliation and single-mutation negative counterexamples. The [evidence index](../acceptance/issue-74-synthetic.md) documents the replay commands, daily ledger table, counterexamples and artifact keys.

## Stock dividend account (#119)

`tests/test_stock_dividend_account_cli.py` uses offline subprocesses to seal a
two-stock snapshot and reconcile the Discovery equity curve against the Shadow
report. The account buys 200 shares on record day, sells before the ex-date,
books 400 CNY pending payment verification, then records a 100 CNY receivable
correction. With only 200 CNY cash, the pay-day open cannot fill a 500 CNY
order. The 500 CNY receipt funds a next-open 100-share buy; an after-cutoff
notice later credits only its 100 CNY cash difference. Sources, unlinked cash
actions, missing CNY evidence, NAV and same-day replay are checked explicitly.

## Stock dividend tax and funding (#120)

Run `scripts/test.sh tests/test_stock_income_cli.py -q` for the offline
Discovery and Shadow CLI reconciliation. Starting with 3,000 CNY, two
100-share purchases at 10 leave cash of 1,000. A 400 deposit and gross dividend
of 400 bring spendable cash to 1,800. The newer (core) lot incurs 40 tax after
three days; selling it for 1,000 and reinvesting 500 leaves 2,260 cash and 100
shares of each security. Withdrawing 100 and selling the older (swing) lot for
1,000, less its 20 tax after 43 days, leaves 3,140 cash and 100 reinvested
shares. A later correction adds 100 gross and 15 tax, yielding 3,225 cash,
3,725 NAV, 500 gross dividend, 75 withholding, and 425 net dividends and
investment P&L (`3,725 − 3,000 − 300`). The unverified dividend is still
pending; test failpoints verify that each day, transfer, tax movement and
plugin progress commits once. Bad inputs, overdrafts and reused transfer IDs
are rejected without new ledger rows.

## Two-stock end-to-end acceptance (#124)

`tests/test_issue124_stock_golden_cli.py` uses subprocesses and a hand-calculated
six-day ledger to reconcile Discovery, formal trailing Validation against the
frozen Dividend Baseline V1, and manually approved Shadow tracking. It checks
independent openings, order and lot settlement, point-in-time visibility,
dividends and tax, private state, and commit recovery. See the [synthetic
acceptance record](../acceptance/issue-124-synthetic.md) for the calculation,
replay commands and scope of the result.

## Discovery scans (#210)

`tests/test_v2_discovery_scan.py` uses public commands, loopback synthetic
ETF bars and native isolated workers. It covers 10 values, a 27-point grid,
the four threshold ledgers, one failed sibling, incomplete marks, selected
parameter freezing and exact reuse versus tampered evidence or changed fees.

## Discovery scheduling (#211)

`tests/test_v2_scan_schedule.py` uses only synthetic public CLI flows on
the native isolation host. It compares byte-identical daily ledgers from
independent serial/parallel workspaces, exercises live progress and cancellation,
resumes 70/100 with exactly 30 new launches, and rejects policy drift, a
damaged ledger and impossible memory admission.

## Observed simulated accounts (#213)

`tests/test_v2_shadow_account.py` runs the operator CLI with loopback synthetic
data, two separately approved versions, and actual restricted workers. It
checks denied starts, flat funding, independent benchmark and strategy lots,
old code restoration, replay provenance, undated pending intent and committed
state. `tests/test_v2_observed_daily.py` covers an unauthorized prior close.
These are not real forward performance or real ETF acceptance.

## Observed daily catch-up (#214)

Run `scripts/test.sh tests/test_v2_shadow_update.py -q` on a native isolation
host. Synthetic 511260 / 513300 / 518880 start in a November-only workspace.
A simulated 2026-11-30 admission precedes nine daily observation releases
through December 11. December 12 repeats without an invented session. Compare
both account ledgers with missed-run catch-up. Two identical state-budget
faults after two partial openings must leave exactly one A5 retry and pending
intent; recovery must match the uninterrupted ledger digest. Also check stale
Builds, missing common coverage, historical cutoffs, provider retries and
the unchanged research cycle. No real market or forward evidence is produced.

## #218 integration workflow

See [CI selection, replay and release gates](ci.md) for the #327 rollout state,
local preflight, the six stable checks and the evidence required at merge time.

### #430 ETF layout and installed-scope acceptance

These are engineering checks using invented inputs and disposable owners. From the
repository root, use a CPython 3.12 environment with the project and test dependencies
installed and `uv` available. Never point these commands at a research workspace.

* The default test collection includes `test_layout_install.py`, `test_etf_layout_binding.py`
  and `test_etf_upgrade_layout.py`. On the supported macOS host they exercise the
  real bundled writer, shared immutable objects and the full installed upgrade/reopen/
  rollback flow. On other platforms they exercise refusal: no new member/index is
  published; a real managed CLI upgrade still preserves the old freeze, ten invented
  sealed reports and the daily projection. These tests use synthetic releases, not
  a real vendor dataset or an actual previous production wheel. The operator CLI
  exposes a generic intake error on unsupported platforms, not a specific repair diagnosis.
* **Native writer acceptance** (macOS 26+ arm64, CPython 3.12, matching Arrow):
  `python -m pytest -q tests/test_layout_install.py tests/test_etf_layout_binding.py tests/test_etf_upgrade_layout.py tests/acceptance_etf_layout_native.py`.
  The final file checks the native layout on the supported host.
  Its two cases exercise contiguous range reads, integrity and recovery without a
  second transfer. Calling it on an unsupported host fails; that is not a native pass.
* **Installed lock/withdrawal acceptance**:
  `python -m pytest -q tests/acceptance_etf_named_scope.py`. This boots a clean
  installation and checks an actual two-process withdrawal against open and closed views.
  Neither explicit file is collected by the default `test_*.py` pattern. A fast
  run, a skip, or a collection-only run is not proof either acceptance ran.
  Record the matching host, actual command and result separately. No changes to
  standard CI selectors, macOS isolation assignment or receipt allowlists.

### Personal historical stock research

`tests/test_stock_personal_history.py` uses invented daily response records. It checks the original strict coverage versus the separate personal after-close view, explicit late observations, pre-close refusal, missing prices, full-day suspension bridge with explicit-late status contrast, the same verified account loop and future-opening-price perturbation, and refusal to seal a personal projection. Run with the existing stock coverage/snapshot suites. The same test covers independent daily stock selection across confirmed suspension and risk-warning sessions, held restrictions and valuation-only marks, existing account-loop cash and fills, missing held valuation versus independent fixed amounts, future status invariance, after-close status/mark perturbations leaving prior-order opening basis and independent cash fills unchanged, verified known-at-open frozen marks, late explicit price-reference alternatives (including both selections, same-as-prior reference and a near-limit opening), late rights/dividend disputes through 23:59:59 and separate decision-versus-day-end NAV, incomplete mixed weight/cash targets when equity is unknown, no-candidate calendar continuity, and daily/common all-normal economic equivalence. No live provider or account is used.
