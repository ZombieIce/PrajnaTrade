# Large synthetic receipt overview baseline

This is an offline, single-run observation, **not** a production capacity or
latency guarantee. The CLI reads 1, 5 and 10 distinct approved releases from
the same synthetic project. Each of the 10 disposable SQLite `result_json`
records is 1,595,054–1,595,354 bytes. The fixture starts from real synthetic
Discovery results with the after-close decision policy, then expands the
existing `observation_dates` lists to 30,000 dates in each of two candidate
and two same-cost baseline decision records. These deliberately repetitive
payloads stress parsing and omission, not realistic market behavior. No
production receipt writer or format is changed. Each release has zero
committed Shadow days, so this is not a large-ledger benchmark.

Fixture creation, validation and approval are outside the timed interval. Each
measurement starts a new `python -m prajnatrade release overview` process and
includes interpreter startup, evidence verification, comparison, and atomic
JSON and HTML writes. Wall time is `perf_counter`; peak RSS is the individual
process's `wait4` `ru_maxrss` (bytes on macOS, KiB converted to bytes on
Linux). It is not Python `tracemalloc` or the fixture-builder's peak. A second
untimed invocation checks both output files byte-for-byte; the script records
their SHA-256, verifies no decision arrays or local fixture paths leak, checks
JSON below 10,000,000 bytes, and hashes every project, trusted store and
ledger file before and after each pair of invocations. Thus database bytes,
schema, committed ledger, and Validation allowance are unchanged.

The checked-in table below is a **captured measurement record**, not a
generated or rendered artifact: these host conditions and measured wall
seconds, byte counts, and peak RSS are the observations required by issue #102,
and are intentionally specific to this run. They are not regeneration targets
or reproducibility claims. The benchmark script writes its fresh measurements
only to the caller-selected `--output` JSON file and writes fixture/CLI outputs
under the caller-selected work directory; it does not edit this Markdown
record. Determinism applies to repeated CLI outputs from the same unchanged
fixture, not to the captured host measurements.

Measured on macOS 26.7.3 arm64, Apple M1 (8 logical CPUs, 16 GiB RAM),
Python 3.15.2:

| Receipts | Input result_json bytes | JSON bytes | HTML bytes | Wall seconds | Peak RSS bytes |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1,595,054 | 37,517 | 5,662 | 0.378405 | 125,321,216 |
| 5 | 7,976,470 | 238,518 | 53,366 | 0.551468 | 126,156,800 |
| 10 | 15,953,240 | 604,158 | 181,270 | 0.809680 | 126,451,712 |

**Extrapolation only:** ten 100,000,000-byte receipts would contain
1,000,000,000 input bytes, approximately 62.7 times the 10-receipt sample.
No wall time, RSS, or output size is extrapolated: parsing costs, receipt
shapes, pairwise comparisons and ledgers need not scale linearly.

From the checkout, with project dependencies and test dependencies installed:

```sh
mkdir -p .benchmark-root
GIT_CEILING_DIRECTORIES="$PWD/.benchmark-root" PYTHONPATH=src \
  python scripts/measure_large_overview.py \
  --work-dir .benchmark-root/fixture --output .benchmark-root/result.json
```

Use a new empty fixture directory for each run. The ceiling keeps this
**synthetic-only** fixture outside Git discovery despite its ignored
workspace location; never use it to put real snapshots in a repository.
Inspect `result.json`, then remove the disposable `.benchmark-root` directory.
The fixture uses the offline test builders under `tests/`. Different approval
times and release identifiers can change output hashes and sizes across
independently created fixtures; determinism is verified by repeated execution
against the **same** unchanged fixture. Host timings and memory naturally
vary. `tests/test_large_overview_measurement.py` reproduces these checks.
