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
- `prajna-data discover --strategy <id>` prepares platform-only resolutions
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
