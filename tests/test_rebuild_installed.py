"""Black-box acceptance. PRAJNA_BIN points to a disposable wheel installation."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.isolation
def test_installed_discovery(tmp_path):
    if not (configured := os.environ.get("PRAJNA_BIN")):
        pytest.skip("Requires PRAJNA_BIN from the isolated wheel installation")
    command = Path(configured).resolve(strict=True)
    assert command.name == "prajna-discovery"
    assert not command.is_relative_to(Path(__file__).resolve().parents[1])
    python = command.with_name("python")
    # Provision only the two declared DuckDB binaries in the otherwise empty HOME.
    extensions = Path(".duckdb/extensions/v2.0.1")
    for plugin in ("ducklake", "sqlite_scanner"):
        source, = (Path.home() / extensions).glob(f"*/{plugin}.duckdb_extension")
        target = tmp_path / extensions / source.parent.name
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target / source.name)
    vault = tmp_path / "data"
    vault.mkdir(mode=0o700)
    env = dict(PRAJNA_DATA_DIR=str(vault), HOME=str(tmp_path), PATH=str(command.parent), PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(tmp_path))

    def invoke(*args):
        result = subprocess.run(args, cwd=tmp_path, env=env, timeout=60,
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr or result.stdout
        return json.loads(result.stdout)

    assert invoke(python, "-IB", "-c", """
import json, sys
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path
import prajna
assert Path(prajna.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
assert all(find_spec(name) is None for name in ('prajnatrade', 'prajna_core', 'baostock', 'prajna_layout430'))
dist = distribution('prajnatrade')
assert not any('layout430' in str(f) for f in dist.files)
print(json.dumps([e.name for e in dist.entry_points if e.group == 'console_scripts']))
""") == ["prajna-discovery"]
    assert set(command.parent.glob("prajna*")) == {command}

    fixture = Path(__file__).resolve().with_name("rebuild_fixture.py")
    full = tmp_path / "full"
    resumed = tmp_path / "resumed"
    dates = invoke(python, "-IB", fixture, full)
    assert invoke(python, "-IB", fixture, resumed) == dates
    first, second, third = dates
    a, b = "000001.XSHE", "000002.XSHE"

    def rows(root, action, *options):
        return invoke(command, "--root", root, action, "demo", *options)["rows"]

    report = rows(full, "run")
    # Buy 100 B at 10, then sell at 9.90 and buy 100 A at 10. Fees 1, 0.99, 1.
    assert [
        (r["day"], r["phase"], r["target"], s["cash"], s["nav"], s["positions"],
         [(f["symbol"], f["quantity"], f["fee"]) for f in s["fills"]])
        for r in report for s in [r["state"]]
    ] == [
        (first, "open", None, "10000.00", "10000.00", {}, []),
        (first, "close", b, "10000.00", "10000.00", {}, []),
        (second, "open", None, "8999.00", "9999.00", {b: 100}, [(b, 100, "1.00")]),
        (second, "close", a, "8999.00", "9989.00", {b: 100}, []),
        (third, "open", None, "8987.01", "9987.01", {a: 100},
         [(b, -100, "0.99"), (a, 100, "1.00")]),
        (third, "close", a, "8987.01", "10047.01", {a: 100}, []),
    ]
    assert rows(full, "show") == report
    assert rows(resumed, "run", "--stop-after-open", second) == report[:3]
    assert rows(resumed, "run") == report
    assert rows(resumed, "show") == report
    assert rows(resumed, "show") == report

    reverse = rows(full, "run", "--strategy", "reversal")
    assert reverse[1]["target"] == a and reverse[2]["state"]["positions"] == {a: 100}
    assert rows(full, "show") == report
    shadow = [command, "--root", full, "advance", "demo", "--mode", "shadow", "--day", first]
    first_open = invoke(*shadow, "--phase", "open")
    assert first_open["data_kind"] == "synthetic" and first_open["rows"] == report[:1]
    close = [*shadow, "--phase", "close", "--expected-head", first_open["head"]]
    first_close = invoke(*close)
    assert first_close["rows"] == report[1:2] and first_close == invoke(*close)
    assert rows(full, "show", "--mode", "shadow") == report[:2]
    audit = invoke(command, "--root", full, "audit", "demo", "--mode", "shadow")
    assert audit["verified_phases"] == 2 and "rows" not in audit
    conflict = subprocess.run([*close[:-1], "0"*64], cwd=tmp_path, env=env,
                              capture_output=True, text=True, timeout=30)
    assert conflict.returncode and "Conflicting prior head" in conflict.stderr
