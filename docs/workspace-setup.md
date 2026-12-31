# Single-package workspace

[English quick start](../README.md) · [中文快速开始](../README.zh-CN.md) · [Scope and transition](architecture/v2-overview.md#scope-and-transition)

Use this section for the `prajna` package shipped by [#478](https://github.com/ZombieIce/PrajnaTrade/pull/478).
For a pinned V2 installation, keep its original environment and use the
[archived setup instructions](#v2-workspace-setup-172) only with that release.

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

Keep historical reports, old strategies, active accounts and scheduled jobs
with their original installation. The following V2 commands, including
`prajna-setup`, are **archived instructions**. They are unavailable in a fresh
single-package install. A checkout change does not migrate a workspace.

---

# V2 workspace setup (#172)

Setup is an operator command, not a Discovery tool. It does not acquire market
data, define a strategy, switch an existing checkout, or run research. V1 is unchanged.
Prerequisites are Git, `uv` with `sync --locked` support, and Python 3.12+.

## Bootstrap and reuse

Start from a reviewed platform checkout containing `uv.lock` and the setup
command. Resolve the desired revision to its full commit SHA before starting:

```bash
# Run from that reviewed checkout. Bootstrap tooling stays in its own environment.
REVISION=$(git rev-parse HEAD)
uv run --locked prajna-setup init \
  --workspace "$HOME/PrajnaResearch" \
  --repository https://github.com/ZombieIce/PrajnaTrade.git \
  --revision "$REVISION"

cd "$HOME/PrajnaResearch"
source .venv/bin/activate
prajna-setup verify
```

The first initialization requires an immutable, lowercase 40-character commit
SHA, not a branch, tag or implicit `HEAD`. The repository defaults to the URL
above. Local Git repositories also work, including fully offline synthetic
fixtures. The selected revision must contain the setup implementation and lock.

Default placement:

```text
outer workspace/                 # outside Git; never initialize Git here
  PrajnaTrade/                   # pinned public platform checkout
  PrajnaStrategies/              # external Strategy Packages; private Git is OK
  PrajnaData/                     # trusted data root, outside Git
    market_data/
    trusted_store/
    shadow_ledgers/
    dev_snapshots/
    research_runs/
    research_receipts/
    knowledge/store/
    knowledge/published/
  .venv/                         # locked runtime and managed extras
  .agents/skills/<skill>/         # Codex project skill links
  .github/skills/<skill>/         # Copilot project skill links
  .prajna/workspace.json          # roots, repository/SHA, installation evidence
```

Managed setup runs `uv sync --locked --no-default-groups --no-editable` into
the managed `.venv`, not an arbitrary active environment or `PrajnaTrade/.venv`.
Fresh installations and explicitly staged upgrades include the `ml4t` extra
and also `source` if the pinned target declares it. The current source extra
installs BaoStock 0.9.4; installing the client does not fetch or authorize market
data. Setup invokes the installed Python with `-I` to check its prefix, package
location, version and distribution inventory. It records the selected extras,
lock/project hashes and exact installed inventory. It does not install test tools.

For an existing workspace, supply `--strategies-root` and `--data-root` on first
initialization to reuse compatible assets. Relative overrides are relative to
the outer root; absolute external roots are supported. `--platform-root`
selects an existing compatible checkout. Roots cannot overlap, escape through
user symlinks, or put private assets inside the platform. Setup refuses
unmanaged `.venv` directories, path/skill conflicts, dirty checkouts and
revision/repository mismatches without overwriting user files. Revision
diagnostics show both commits. Only an explicit upgrade activates a new pin.

Run `prajna-setup init` again to fill missing infrastructure and resynchronize
the locked environment. It uses recorded roots and pins and preserves strategy,
data and unrelated user files. Repeating init at the same recorded pin preserves
its existing extras, including older `ml4t`-only installations whose platform
already declares `source`. Do not manually add packages to that installation.
It never replaces conflicting skill directories.
Current V2 releases register only `prajna-define`, `prajna-data`, `prajna-universe`, `prajna-factor`, `prajna-discovery`,
`prajna-validation` and `prajna-shadow` in both clients. Pass `--with-retro` to
include `prajna-retro`. Older pins may predate both operator skills. Native
`ml4t-*` and `a-stock-data` skills remain environment-provided. The standalone
V1 entry remains in the platform checkout, not in the V2 defaults.

[Independent universes](contracts/universe.md) create a private
`PrajnaUniverse/` registry in the outer workspace on first publication.
Back it up separately from the market library. Existing pins predating
the skill keep their registrations until an explicit upgrade.

[Independent factors](contracts/factor-registry.md) add `PrajnaFactors/` on
first workspace publication. Keep that registry, strategy-local definitions
and `PrajnaData/factor_studies/` in your private backup. No new root setting
or automatic migration of existing packages is required.

## Explicit release upgrade (#215)

Stop active workspace jobs first. Run from a **reviewed checkout that supports
upgrade**, outside the private workspace. To install the managed source extra
on the new generation, the upgrade runner itself must include the source-extra
setup support, not merely point an older runner at a newer target.
Supply the full target SHA and the
existing outer workspace. Preview does not clone, sync, write, or contact the
repository; it describes the intended activation, not proof of target availability.

```sh
ROOT="$HOME/PrajnaResearch"
SHA=$(git rev-parse HEAD)
uv run --locked prajna-setup upgrade --workspace "$ROOT" --revision "$SHA"
# Only if migrating a specific editable legacy ETF package as well:
uv run --locked prajna-setup upgrade --workspace "$ROOT" --revision "$SHA" --migrate-strategy etf_daily
# Repeat the chosen invocation with --confirm after reviewing its changes.
uv run --locked prajna-setup upgrade --workspace "$ROOT" --revision "$SHA" --confirm
```

The last example upgrades **only** the platform, environment and registrations.
Without the repeatable `--migrate-strategy ID` flag no manifest is changed, even
on confirmation. For single-requirement ETF packages missing a date axis,
`strategies` shows the historical `authority` interpretation, proposed effective
axis (workspace default or `observed_union`), explicit benchmark and selection.
A selected migration writes only the omitted field. A temporary CLI override
never changes a package. Existing explicit choices, immutable releases and
old receipts are not migrated. A changed axis may need a new Build and freeze;
it never reinterprets an archived split or merges incompatible caches.

Confirmation pairs a new checkout and predecessor receipt under
`.prajna/releases/<sha>-<generation>/` with a new owner-only environment under
`.prajna-runtimes/<sha>-<generation>/.venv`, using the recorded repository and
locked dependencies. Run confirmation with the reviewed setup runner that
supports this layout. The split keeps the installed Python and source SDK
outside protected setup metadata and market data; it does not change source
worker isolation. Existing generations that recorded both checkout and
environment under `.prajna/releases/` remain readable and are not relocated.
The original checkout, Python scripts with their absolute prefixes, uv.lock,
strategy compute locks, Builds and trusted receipts stay in place. A previously
managed retro registration is retained. In the preview, `discovery.current`
identifies the pinned Skill and `discovery.target` the intended one. Older pins
may still have `prajna-research`; verify/repair follow that pin, not the latest
checkout. Upgrade replaces that route with `prajna-discovery`. The frozen V1
`prajnatrade-research` remains in the checkout for legacy use (`bcc2c87:docs/legacy-v1-cli.md`)
only. The `remove` list contains only exact setup-managed relative links for
these two old names. Review `discovery.preserved_custom_links` separately; setup
never overwrites those user registrations. A collision at a new V2 destination
blocks activation. Missing private directories
and mode repairs are listed in preview and applied additively as in repair.

After activation, `.prajna/workspace.json` is authoritative. Do **not** assume
the initial `.venv` or `PrajnaTrade` is current. Use the returned `python` and
`roots.platform`, or reopen a shell as follows:

```sh
cd "$ROOT"
ACTIVE=$(python3 -c 'import json; print(json.load(open(".prajna/workspace.json"))["roots"]["environment"])')
source "$ACTIVE/bin/activate"
env -u PYTHONPATH "$ACTIVE/bin/prajna-setup" verify --require-isolation
```

Reopen both clients. To resume strategy exploration in the same workspace,
substitute the original strategy ID and inspect the operator index first:

```sh
prajna-discovery runs --strategy etf_daily
prajna-discovery progress --batches
```

Use `prajna-discovery run` with the same arguments as the earlier
`prajna-data discover` (still available for existing callers). For interrupted
[scans](contracts/discovery-scans.md#bounded-scheduling-progress-and-recovery)
append `--resume` to the original grid request, keeping its cycle, package,
costs, environment and policy. A different plan is rejected. For a completed
run, inspect its original receipt; do not overwrite it or invent a cycle for
a pre-cycle archive. Neither lookup nor resume authorizes Validation or Shadow.

Follow `previous_state` in the checkout generation for the old full revision, runtime and
data roots. It points to the original metadata bytes (including earlier links
to preceding generations). `previous_strategies`, when present, is a private
registry root with sealed pre-edit sources for the selected packages. Use
`python -m prajna_core.registry --strategies-root <previous_strategies>` with
the previous interpreter to compare identities, and replay the recorded
snapshot with the original lock, not newly resolved defaults. To verify a
strategy compute lock, run the original environment’s `prajna-data prepare
--strategy <id> --environment-lock <key>` on the original package. If the
interpreter changed, use the previous runtime; do not replace or alter
`.prajna/environments/<key>`. Never move
these archives into Discovery, a public checkout or a new active data root.

A failed checkout or locked install never switches the active metadata.
Registration and manifest errors unwind completed edits before returning;
the metadata file is replaced atomically last. Fix the reported conflict and
retry the reviewed command; each attempt uses a fresh generation. An unused
generation is not an active result. If the process was forcibly killed during
activation, compare the active pin with the generation's `previous.json` before
retrying. For an uncommitted generation restore any selected manifests from
`previous_strategies` after checking for user edits and move aside only links
pointing into that generation. Run `repair` and `verify` at the recorded pin.
Never delete old generations or overwrite privately modified files.

## Storage drift and repair (#198)

Use `prajna-setup verify --workspace "$PWD"` to inspect an initialized
workspace. If a private storage directory is missing or still uses 0755,
run `prajna-setup repair --workspace "$PWD"`. Repair checks the recorded pin
and skill conflicts first, fills missing directories and skill links, then
verifies again. It does **not** install packages, rewrite the pin or repair
strategy code and snapshots. A second repair of a healthy workspace leaves
files and permissions untouched. Use `init` for the first installation.

Both init and repair create missing private directories and tighten current-user
owned, direct directories to 0700. Only `.prajna`, the designated strategy and
data roots, and the listed storage directories (including `knowledge`) are
managed. They do not recursively chmod contents, custom parent directories or
the outer workspace. Use dedicated private roots, never a general home or
documents directory. Ownership conflicts, special or restricted owner modes,
symlinks and path collisions require operator review at the reported location:
restore the intended direct directory as its owner, or move a conflicting
registration aside yourself. Unrelated links and files are never replaced.
New installation records include a root digest to detect accidental edits;
older records remain readable. Permissions do not replace OS isolation.

## Shared root contract for V2 commands

`from prajna_core.workspace import resolve_workspace` returns immutable
`WorkspaceRoots` with `root`, `platform`, `strategies`, `data`, `environment`,
`python` and `state_path`. This is the shared seam for subsequent operator
commands, including `python -m prajna_core.registry.define`. The existing
Registry scan command retains its explicit root contract.

The outer root resolves in this order: explicit `workspace` argument /
`--workspace`, `PRAJNA_WORKSPACE_DIR`, nearest ancestor containing
`.prajna/workspace.json`, then current directory. Thus a session started inside
the platform checkout still finds the outer workspace. First-init asset
defaults also honor `PRAJNA_STRATEGIES_DIR` and `PRAJNA_DATA_DIR`. Recorded roots
win on subsequent invocations, and conflicting explicit overrides are refused.
Pass `roots.strategies` explicitly to the existing Strategy Registry.

Do not grant Discovery the outer root, `.venv` or setup metadata. They are
operator infrastructure, not an isolation boundary. Discovery still requires
the existing restricted launcher and separately materialized Development view.

## Verification receipt and host check

```bash
# Initial layout only; after upgrade use the active environment above.
env -u PYTHONPATH .venv/bin/prajna-setup verify --workspace "$PWD"

# On a supported, non-nested macOS host (also exercised by isolation CI):
env -u PYTHONPATH .venv/bin/prajna-setup verify \
  --workspace "$PWD" --require-isolation
```

Verification emits JSON with individual `platform`, `python`, `dependencies`,
`storage`, `snapshots`, `skills`, `strategies` and `isolation` checks. It is read-only with respect to the
workspace: no repair, installation, metadata refresh or research execution.
Only metadata/source scanning is used for Strategy Packages; plugins are not
imported or executed. Dependency verification compares the current target
inventory and lock/project hashes with the successful locked installation.
The operator checks saved authority and observed split receipts and verifies
the content identity of their Discovery projections and other content-addressed
projections in `dev_snapshots`. Zero verified snapshots is normal before first
sync. This does not re-acquire evidence, replay a Build or validate a strategy.

The isolation check uses disposable, explicitly synthetic canaries, never real
workspace data. It exercises the existing Discovery and plugin boundaries:
Development/Recall reads and own-run writes, protected raw/Build/Trailing/
knowledge/credential/other-run denial, read-only grants, symlink escape and
network/process denial. Its receipt names the probing interpreter. Run the
installed target command as above when qualifying that environment.

`status: ready` means the available setup checks passed, **not** permission to
run Discovery. Unavailable OS checks remain `unavailable`, with
`discovery_ready: false` and a host-check action. Ordinary verification exits
zero in that case; `--require-isolation` returns `status: blocked` and exits
nonzero. Any failed prerequisite exits nonzero. Neither an unsupported host nor
a nested sandbox is treated as proof of isolation.

## Fresh-session discovery checklist (synthetic workspace only)

1. In a new **Codex** session opened at the outer root, confirm the five V2
   defaults (plus retro if selected) are listed from `.agents/skills` for a
   current checkout. Invoke `prajna-data` asking only
   for its data-requirement instructions.
2. Separately, in a new **Copilot** session at the same root, confirm those
   skills are listed from `.github/skills`, then invoke `prajna-data` with the
   same read-only request.
3. Confirm each client resolves the pinned checkout's `SKILL.md`, not a stale
   global copy. Do not fetch data or run research during this check. Record
   client discovery separately from the machine receipt: link verification
   cannot establish that an already-running client refreshed its skill cache.

Offline acceptance uses a local pinned synthetic repository and a real
dependency-free wheel build/install. Run
`PYTHONPATH=src python -m pytest -q tests/test_workspace_setup.py -m "not isolation"`.
The separately marked host test requires the real macOS boundaries and must
not be counted as passed from inside a nested agent sandbox.

### Local ETF layout compatibility

On the [supported platform](https://github.com/ZombieIce/PrajnaTrade/blob/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344/native/layout430/README.md), the normal locked
workspace installation includes the native writer. Check the target Python
before activation. Preserve the previous checkout, environment and setup
snapshot. The recorded repository must contain both target revisions.
A failed activation restores the original managed links and state.
To return to a compatible prior revision, use the standard upgrade preview
and confirmation targeting its full revision in a fresh staged generation.
Verify that revision can register the required skills and reopen the original
sources before relying on this route. Repair does not switch releases.
The [offline organization step](contracts/etf-history.md#offline-organization-of-one-existing-named-freeze)
is separate from activation. It cannot change a cut.
