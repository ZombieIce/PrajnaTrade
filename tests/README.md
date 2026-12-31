# Single-package acceptance

Use disposable synthetic roots. Stock and ETF Development timings belong to
the authorized integrator. Never provision a live account from these fixtures.

Install the wheel independently of the test environment. Set `PRAJNA_BIN`
to its absolute `prajna-discovery` path. Both interpreters need access to
the signed DuckLake and SQLite Scanner extensions for DuckDB 2.0.1.
Run from a clean macOS checkout with the package and test dependencies.

```sh
ruff check .
python -B -m pytest -q -n auto --maxprocesses=4
python -IB tests/rebuild_measure.py
```

The measurement uses the installed test interpreter. Each synthetic prefix
opens a fresh process. Counts describe SQL statements and phase bodies
returned to Python. Explicit audit and report reads traverse history.

The separate ML4T job exercises native DataFeed input and calendar-aware
labels. It also tests the completed stock research view after revocation.
