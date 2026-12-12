# V2 workspace setup (#172)

Setup is an operator command, not a Discovery tool. It does not acquire market
data, define a strategy, upgrade a checkout, or run research. V1 is unchanged.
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
  .venv/                         # actual locked runtime, including the ml4t extra
  .agents/skills/<skill>/         # Codex project skill links
  .github/skills/<skill>/         # Copilot project skill links
  .prajna/workspace.json          # roots, repository/SHA, installation evidence
```

Setup actually executes `uv sync --locked --no-default-groups --no-editable
--extra ml4t`, explicitly selecting the outer `.venv` instead of an active
environment or `PrajnaTrade/.venv`. It then invokes that Python with `-I` to check
its prefix, package location, Python version and installed distribution inventory.
It records lock/project hashes and the successful installation's inventory.
Test tooling is not installed into the research environment.

For an existing workspace, supply `--strategies-root` and `--data-root` on first
initialization to reuse compatible assets. Relative overrides are relative to
the outer root; absolute external roots are supported. `--platform-root`
selects an existing compatible checkout. Roots cannot overlap, escape through
user symlinks, or put private assets inside the platform. Setup refuses
unmanaged `.venv` directories, path/skill conflicts, dirty checkouts and
revision/repository mismatches without overwriting user files. Revision
diagnostics show the required and actual commits. Switching versions is manual.

Run `prajna-setup init` again to fill missing infrastructure and resynchronize
the locked environment. It uses recorded roots and pins and preserves strategy,
data and unrelated user files. It never replaces conflicting skill directories.
All project skills in the pinned checkout are registered, including
`prajna-define` where present. Native `ml4t-*` and `a-stock-data` skills remain
environment-provided. Setup does not define strategies or acquire data.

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
# Use the target environment's command, without PYTHONPATH overrides.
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

1. In a new **Codex** session opened at the outer root, confirm `prajna-data`,
   `prajna-research`, `prajna-retro` and `prajna-define` (if present in the pinned
   checkout) are listed from `.agents/skills`. Invoke `prajna-data` asking only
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
