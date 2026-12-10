# Synthetic Strategy Package template

**scope: synthetic; data_kind: synthetic.** This package is a contract example,
not a validated strategy or market evidence. Its default decision is 100% CASH.
It never fetches data, reads a ledger, or submits broker orders.

Copy this directory into an **external** Strategy Workspace before developing a
private strategy. Never put private strategies, data, or research in this repo.

```bash
python -m prajna_core.registry --strategies-root /external/PrajnaStrategies
# Alternatively set PRAJNA_STRATEGIES_DIR; no workspace default exists.
```

The metadata-only CLI validates manifests and prints Discovery-safe code
identities. It does not import strategy code. `load_package(path)` also accepts
an explicit template path for synthetic tests; `scan_packages()` refuses the
public repository and its descendants as a Strategy Workspace.

## Package and parameter identity

`manifest.yaml` implements `StrategyManifest`. Dates must be quoted strings.
Parameter values live in `config/parameters.json`; the manifest's JSON Schema
(Draft 2020-12, object type, no schema references) validates them. Missing
top-level properties receive declared defaults. Explicit parameter overrides
are merged over that file, without coercion or executing Python.

`load_package()` reads a bounded, symlink-free snapshot, parses every Python file
with AST, and checks the declared top-level decision function. `package.identity()`
uses the existing `StrategyCodeIdentity` contract: entrypoint, sorted file-byte
hashes, and canonical parameter digest. All package assets are sealed, a
conservative superset of the local import closure; changing helpers, config,
manifest rules, or other sealed assets invalidates the identity and therefore
the bound `CandidateDigest`. `.git/`, `__pycache__/`, and lightweight `releases/`
pointers are excluded. Reload to identify edits; an already loaded package
continues to execute its immutable sealed bytes, not newly edited disk files.

## Restricted execution

Use `RestrictedRunner` from `prajna_core.registry`, never import the strategy in
the orchestrator. Both `normalize_plugin_parameters(package)` and
`decide(package, context, strategy_state, parameters=None, history=...)` load the
multi-file sealed package in a fresh restricted child. Each child installs the
macOS OS sandbox and verifies denied reads, writes, network, and process creation
**before** any package import or normalizer call. Linux and unavailable/failed
sandbox installations raise `IsolationUnavailable`; there is no in-process
fallback. The child has a clean environment, only its own response file is
writable, and only the sealed package, trusted contracts, and standard runtime
files are readable. Third-party Python packages are not granted access.

An optional plugin `normalize_plugin_parameters(parameters)` hook may validate
but must preserve the declarative canonical values. Move custom defaults and
normalization into the manifest schema; hooks cannot define the identity.
Plugin logs/exception text are never forwarded; errors use fixed failure codes.
CPU, wall-time, input-size, output-file-size, and descriptor limits are enforced.
The backend does not claim an OS memory quota.

For approval-bound execution, pass the frozen `expected_identity` to either
runner method; a different identity is rejected before loading package code.
Discovery may omit this argument. Admission, receipts, and release governance
remain the caller's responsibility.

The orchestrator supplies authorized historical rows by declared window name,
for example:

```python
history = {"bars": [
    {"session": "2020-01-02", "close": 1},
    {"session": "2020-01-03", "close": 2},
]}
intent, next_state = runner.decide(
    package, context, None, history=history, expected_identity=package.identity(),
)
```

`history_requirements` sets each window length; `warmup_sessions` also requires a
`bars` window of at least that length. The runner slices the last declared
sessions, requires enough ordered, unique rows strictly before `signal_date`,
and freezes them into `DecisionContext.history_windows` and `warmup_windows`.
Pre-populated windows are rejected: history must enter through this bounded
injection seam. No lake paths are exposed. These are warmup inputs only; runtime
adapters own scoring and settlement.
