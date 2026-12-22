# Frozen ETF layout writer

Both pip and uv install the same package resource from the reviewed source.
No private package name is resolved through an index. On macOS 26 arm64,
CPython 3.12 with Darwin 25 or later uses PyArrow and Arrow C++ 26.0.1.
Other targets do not run the helper or require a native build.

Setup verification and the writer check the pinned executable SHA-256.
Only the verified bytes are staged in a private temporary directory with
a link to the active PyArrow library directory. The child runs without
inherited loader overrides. A missing, damaged or incompatible component
blocks organization. Restore the matching installation. Existing readers
do not need to compile or invoke the writer.

For maintainers reproducing the wheel on the tested build host with Apple
clang, SDK 26.5 and setuptools 84.2.1, run from the repository root.

```sh
MACOSX_DEPLOYMENT_TARGET=26.0 SOURCE_DATE_EPOCH=1704067200 uv build --python 3.12 --offline --wheel native/layout430 --out-dir dist
unzip -p dist/prajna_layout430-*.whl "*/layout430" | shasum -a 256
shasum -a 256 src/prajna_core/data/layout430-macos26-arm64.bin
uv lock --check --offline --python 3.12
```

The helper only receives internal, one-row-per-group, plain Snappy Parquet.
It does not accept user files as an import interface. The owner verifies the
reordered table and reads the authorized projection back before committing
the link. See the [offline contract](../../docs/contracts/etf-history.md).
