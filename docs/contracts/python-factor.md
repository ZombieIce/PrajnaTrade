# Restricted Python factor sample (#251)

Use the **trusted operator** entry with the installed workspace interpreter
on a native macOS host. This offline, **synthetic** walkthrough starts at
the checkout and needs no Strategy Package. It is a one-asset calculation
at the last supplied close, not a research cycle, market result, forward
observation or Validation. No allowance, account or market archive is used.

```sh
ws=$(mktemp -d)
factor_cli() { action=$1; shift; prajna-factor "$action" --workspace "$ws" "$@"; }
spec=$(python - <<'PY'
import json
from importlib.metadata import version
from pathlib import Path
spec = json.loads(Path("examples/factor-synthetic.json").read_text())
spec.update(
    kind="python", history=2, display_name="Synthetic two-close deviation",
    parameters={"scale": {"type": "number", "default": 1}},
    dependencies={"upstream": {}, "compute": {"numpy": version("numpy")}},
    formula="""import numpy as np
def compute(window, params):
    x = window['fields']['close']
    return float(x[-1] / np.mean(x) - 1) * params['scale']
""")
print(json.dumps(spec))
PY
)
factor_cli register --factor deviation --definition "$spec" >"$ws/registered"
factor_cli prepare-python --factor deviation >"$ws/prepared"
pin=$(python -c 'import json,sys; print(json.load(sys.stdin)["version"])' <"$ws/prepared")
lock=$(python -c 'import json,sys; print(json.load(sys.stdin)["environment_lock"])' <"$ws/prepared")
factor_cli python --factor deviation --version "$pin" --environment-lock "$lock" \
    --parameters '{"scale":3}' \
    --sample '{"scope":"synthetic","sessions":["2025-09-01","2025-09-02","2025-09-03"],"fields":{"close":[100,2,6]}}'
```

The last two closes are 2 and 6. The value is (6 / 4 − 1) × 3 = **1.5**.
The first value does not enter the worker or window digest. To reproduce,
keep the same sample, parameters, exact definition version, lock directory
and interpreter. An alias or newer registration is not permission to run
new code. Parameter overrides change the calculation and execution IDs,
not the reusable library lock.

## Replaying a multi-field sample

Read the receipt's `protocol` together with the definition's input count.
For multiple inputs, `python-factor-v2` sends `window["fields"]` in ascending
field-name order, matching the key-sorted window digest. For example,
`open: [3, 4]` and `close: [4, 6]` always iterate as `close`, then `open`,
regardless of JSON key order. Prefer explicit field names in formulas.
Reordering keys changes neither the result of a deterministic formula nor
its receipt. Changing a value in the selected window changes `window_digest`,
not the code and environment identity.

Old multi-input `python-factor-v1` receipts record the original run only:
their digest cannot recover caller key order. Do not relabel or reuse them
as v2 results. To investigate an order-sensitive old run you need its exact
ordered sample and original runner. For a new calculation, run
`prepare-python --version "$pin"` with the same selection and parameters,
then use the returned lock as above. The library lock can be reused, but v2
gets a new `execution_id`. Single-input factors retain v1 and their existing IDs.

## What is pinned and what can run

- Use the [registry](factor-registry.md) for scopes, aliases, versions and
  parameter constraints. Registering, resolving, starting a study and
  preparing never import this source. The explicit `python` action requires
  both `--version` and `--environment-lock`. Its protocol calls only
  `compute(window, params)` in a fresh restricted worker. Return one
  declared JSON scalar (convert NumPy scalars to Python first). The host
  checks its type and rejects nonfinite numbers, nulls and malformed output.
  Correct units, purity and the economic meaning of arbitrary code still
  require review.
- Use a positive integer `history` including the requested session, raw
  close timing, Asset output, `missing_with_reason` and decision-eligible
  catalog fields. No upstream factors or adjusted series in this preview.
  Use exactly `scope: synthetic`, 1–4096 strictly increasing ISO session
  dates and one equally long typed array per input field. For example,
  change 2 to null above: the command blocks with the missing field. A
  short sample reports required history. No carry-forward, raw path,
  undeclared field, future queue or implicit plugin state is provided.
- Pin direct platform distributions by exact version: numpy, pandas,
  polars, scipy or scikit-learn. Use an empty compute object for stdlib only.
  Preparation seals only those roots and their transitive dependencies.
  This is a separate lock scope in the [existing environment store](strategy-compute.md),
  not a Strategy Package lock. Unavailable pins, damaged bytes, wrong
  dependency closure or changed runtime block execution without re-resolving.
  The execution ID binds the parameterized calculation ID, protocol and lock.
- Preparation is not an isolation check. The shared bounded replay channel
  verifies the environment and requires successful OS preflight before
  importing user code. Reads outside approved roots, writes, networking and
  subprocesses (including package installation) are denied. There is no
  fallback to host execution. Use an authorized native host if a nested
  sandbox cannot establish isolation.
- No added dependencies. The existing strategy worker emits account
  intents, not a typed scalar, and strategy environments include all five
  libraries. A factor-specific call and declared-only lock reuse the same
  OS probe, limits, transport, file seals and offline dependency resolver
  without inventing a strategy, benchmark or account.

Offline checks: `pytest -q tests/test_v2_python_factor.py tests/test_v2_factor_registry.py tests/test_v2_compute_environment.py tests/test_v2_replay_worker.py`.
The positive calculation, denial probes and response checks require native
macOS isolation. A non-isolation subset alone cannot establish execution.
