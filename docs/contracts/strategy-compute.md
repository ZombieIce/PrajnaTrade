# V2 strategy compute environment

Use the pinned workspace interpreter. Project installation includes NumPy,
Pandas, Polars, SciPy and scikit-learn. The trusted operator command
`prajna-data prepare --strategy <id>` reads the sealed package (without
importing it), resolves the dependency closure, installs a read-only copy
under `.prajna/environments/<environment_lock>/lib`, and reports the lock,
resolved versions and lock-bound strategy identity. This is configuration
metadata, not market evidence or proof of executable isolation.

- A Strategy Package may add a UTF-8 `requirements.txt` at its root. Use
  distribution names with optional version constraints, one per line. Blank
  lines and whole-line comments are ignored. Installer flags, references,
  URLs, extras and conditional markers are not accepted.
- Default resolution uses only platform distributions, not arbitrary
  site-packages. For other dependencies the operator supplies
  `prepare --strategy <id> --wheelhouse <approved-directory>`. Provide only
  trusted, compatible binary wheels there, including transitive requirements
  absent from the platform stack. The installer runs offline in a disposable
  target, without an index, source builds or changes to the workspace Python.
  No distribution is imported in order to resolve or seal it.
- The key covers the interpreter binary, version, implementation, ABI and
  platform, normalized declarations, all resolved versions and the digest of
  relative paths and installed payload bytes. Scripts outside the library,
  interpreter caches, installer provenance and startup hooks are not exposed.
  The private cache publishes whole environments atomically. A second run
  with the same lock shares only read-only files, never process memory.
  Keep the lock directory (including `lock.json`) and original interpreter
  when upgrading or backing up a workspace.
- `prajna-discovery run --strategy <id>` prepares platform-only resolutions
  automatically. When using external wheels, pass the supplied
  `--environment-lock <sha256>`. This option also works on `prepare` to
  verify an old lock without resolving dependencies. A missing, writable,
  changed or incompatible environment fails explicitly; a new resolution
  never substitutes for a requested lock. Only after the OS isolation probe
  succeeds is the selected library added to the restricted interpreter. No
  general site-packages, installation, networking or child processes are
  granted.
- For trusted Python orchestration, pass the package returned by
  `prajna_core.registry.compute.prepare_environment(root, package, environment_lock=key)`
  (first element of the returned package/receipt pair) to the adapters and
  Formal Validation. Its `StrategyCodeIdentity.dependencies_hash` binds the
  source closure and lock. Formal freeze verifies the lock before reservation
  and records it in the runtime identity. A declaration without a prepared
  environment cannot execute or freeze. Old stdlib-only packages without a
  bound lock retain the prior identity for historical replay.

Synthetic coverage: `tests/test_v2_compute_environment.py` exercises the
external CLI, offline wheel installation, exact restoration, tamper rejection
and real macOS isolation with the five compute libraries. No market data,
account, private package or validation allowance is required.

## One restricted process per independent replay

A bound `PackageDecision` can be used as
`with decision.replay() as step:` for one account, one stage and one parameter
set. Strategy Discovery and Validation use this boundary. A standalone
`decision(context, state, history=...)` remains a one-shot reference. An OS
probe is not a strategy invocation. A replay verifies its library once on
entry and imports and normalizes the package **after** the same OS preflight.
No further file permission is granted: replay responses use bounded pipes
instead of a writable response file. Each request carries only the current
context, the authorized slice of declared history and explicit JSON state.
The orchestrator validates intents and owns the returned state. The worker
never receives a future queue or a path to the data lake.

Keep decisions pure. Module globals, hidden random generators and wall clocks
are not supported state. Rebuild with the original package, lock, inputs and
starting account; a failed process is killed and reaped, never reused or
resumed halfway through a decision. Starting another replay always starts a
new worker, even for identical inputs. Built-in benchmarks do not execute
strategy code. Only the operator receipt records `worker` statistics (strategy
process starts, decision count, initialization, cumulative decisions,
slowest day and total elapsed seconds, CPU, sampled peak RSS and budgets).
Do not mix local timings into the comparison, research identity or frozen
Validation evidence.

Configure optional operator limits on `prajna-discovery run --strategy` or
`prajna-validation run` with
`--worker-limits '{"init_seconds":150,"wall_seconds":15,"total_seconds":900}'`.
The same field names are available on `RunnerLimits` in trusted Python.
All limits must be positive; time limits are in seconds (at most 86400).

| Field | Default | Measurement |
| --- | ---: | --- |
| `init_seconds` / `init_cpu_seconds` | 120 / 12 | Startup including lock check, preflight, imports and normalization; CPU is worker-only |
| `wall_seconds` / `cpu_seconds` | 10 / 5 stdlib, 100 / 12 locked | Per signal date, cumulative across eligible groups; lazy imports inside decide count here |
| `total_seconds` | 1800 | Elapsed time from worker setup through replay, including time spent between decisions |
| `memory_bytes` | 1073741824 | Worker RSS sampled by the macOS host at frame boundaries and every 20 ms while awaiting I/O |
| `state_bytes` | 65536 | Serialized state per worker, including the combined state of all decision groups |
| `input_bytes` / `output_bytes` | 4194304 / 131072 | Serialized request and response per frame |

The operator enforces sampled RSS, not an address-space reservation. Total
time is checked during worker I/O, between decisions and before accepting a
completed replay. On a measured overrun inspect `worker_limit.stage`,
`resource`, `limit`, `used` and `next_action`. Reduce the workload or change
only the relevant budget and rerun. After a Validation reservation retry
with the **same** authorization ID. No budget permits added history, network,
subprocesses or writes. These limits are distinct from the research script
`--timeout`. See `tests/test_v2_replay_worker.py` for synthetic operator
acceptance, including a comparison with individual daily calls.
