"""Operator reads over the synthetic #224 fixture. Not Validation or a research grant."""

import hashlib
import json

import pytest
from cli_helpers import assert_hex, module_cli, offline_env, repo_root

from prajna_core.data.cli import main

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

SAMPLE = repo_root() / "examples/daily-synthetic.json"
WINDOW = ["--start", "2026-11-25", "--end", "2026-11-27", "--as-of", "2026-11-27T16:00:00+08:00"]


def _import(root, path=SAMPLE):
    from prajna_core.data.market_versions import import_daily

    return import_daily(root / "PrajnaData", path, hashlib.sha256(path.read_bytes()).hexdigest())["version_id"]


def _build(root, version, *selection):
    return ["build-daily", "--workspace", str(root), "--version", version, *WINDOW, *selection]


def _report(capsys, args, expected=0):
    assert main(args) == expected
    return json.loads(capsys.readouterr().out)


def test_one_shared_version_different_read_lists_and_order_independent_reuse(tmp_path, capsys):
    version = _import(tmp_path)
    args = _build(tmp_path, version, "--symbols", "513300", "000066", "--fields", "etf_close", "volume")
    run = module_cli("prajna_core.data", *args, cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr or run.stdout
    both = json.loads(run.stdout)
    assert_hex(both["build_id"])
    assert both["version_id"] == version and both["data_kind"] == "synthetic"
    assert both["units"] == {"etf_close": "CNY/unit", "volume": "shares"}
    assert both["price_basis"] == "unadjusted"
    assert not both["formal_validation_eligible"]
    assert both == _report(capsys, _build(tmp_path, version, "--fields", "volume", "etf_close",
                                          "--symbols", "000066", "513300"))
    etf = _report(capsys, _build(tmp_path, version, "--symbols", "513300", "--fields", "etf_close"))
    assert etf["build_id"] != both["build_id"] and etf["version_id"] == version
    assert not (tmp_path / "PrajnaStrategies").exists()


def test_operator_reads_requested_fields_only_before_the_cutoff_and_keeps_open_gap(tmp_path, capsys):
    args = _build(tmp_path, _import(tmp_path), "--symbols", "513300", "000066",
                  "--fields", "volume", "etf_close", "suspended", "st")
    build = _report(capsys, args)
    read = ["read-build", "--workspace", str(tmp_path), "--build", build["build_id"]]
    run = module_cli("prajna_core.data", *read, "--symbols", "000066", "--fields", "volume", "st",
                     cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr or run.stdout
    report = json.loads(run.stdout)
    assert report["data_kind"] == "synthetic" and report["scope"] == "daily_build_read"
    assert report["units"] == {"volume": "shares", "st": "flag"}
    assert "513300" not in run.stdout and "version_id" not in report
    assert report["rows"]["daily"] == [
        {"date": "2026-11-25", "symbol": "000066", "volume": 100, "available_at": "2026-11-25T15:31:00+08:00"},
        {"date": "2026-11-26", "symbol": "000066", "volume": 0, "available_at": "2026-11-26T15:31:00+08:00"},
    ]
    assert report["rows"]["calendar"][-1]["date"] == "2026-11-27"
    assert report["rows"]["status"][1] == {
        "date": "2026-11-26", "symbol": "000066", "st": True, "available_at": "2026-11-26T09:00:00+08:00",
    }
    prior = _report(capsys, [*read, "--start", "2026-11-26", "--end", "2026-11-26",
                             "--as-of", "2026-11-26T07:30:59Z"])
    assert prior["rows"]["daily"] == []
    assert [row["suspended"] for row in prior["rows"]["status"]] == [False, True]
    all_rows = _report(capsys, read)["rows"]
    assert all_rows["daily"][1] == {"date": "2026-11-25", "symbol": "513300",
                                    "etf_close": "1.001", "available_at": "2026-11-25T15:31:00+08:00"}


def test_short_operator_read_build_disables_parquet_read_threads_without_changing_reader_default(
    tmp_path, capsys, monkeypatch,
):
    import pyarrow.parquet as pq

    from prajna_core.data.daily_builds import read_daily_build

    version = _import(tmp_path)
    build = _report(capsys, _build(tmp_path, version, "--symbols", "513300", "000066",
                                  "--fields", "volume", "etf_close", "suspended", "st"))
    modes = []
    original = pq.ParquetFile.read

    def tracked(file, *args, **kwargs):
        modes.append(kwargs.get("use_threads", True))
        return original(file, *args, **kwargs)

    def inventory():
        return {path: (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).digest())
                for path in (tmp_path / "PrajnaData").rglob("*") if path.is_file()}

    before = inventory()
    read = ["read-build", "--workspace", str(tmp_path), "--build", build["build_id"],
            "--symbols", "000066", "--fields", "volume", "st"]
    monkeypatch.setattr(pq.ParquetFile, "read", tracked)
    report = _report(capsys, read)
    assert modes and not any(modes)
    modes.clear()
    result = read_daily_build(tmp_path / "PrajnaData", build["build_id"], symbols=["000066"],
                              fields=["volume", "st"])
    assert modes and all(modes)
    assert result == report
    child = module_cli("prajna_core.data", *read, cwd=tmp_path, env=offline_env(tmp_path))
    assert child.returncode == 0, child.stderr or child.stdout
    assert json.loads(child.stdout) == report and inventory() == before


def test_selectors_require_supported_fields_and_cannot_widen_bounds(tmp_path, capsys):
    version = _import(tmp_path)
    for symbol, field in [("600083", "close"), ("513300", "close"), ("513300", "st"),
                          ("000066", "etf_close"), ("000066", "security"), ("000066", "*")]:
        rejected = _report(capsys, _build(tmp_path, version, "--symbols", symbol, "--fields", field), 2)
        assert "build_id" not in rejected
    result = _report(capsys, _build(tmp_path, version, "--symbols", "000066", "--fields", "close"))
    read = ["read-build", "--workspace", str(tmp_path), "--build", result["build_id"]]
    for arg, value in [("--symbols", "513300"), ("--fields", "open"), ("--fields", "available_at"),
                       ("--start", "2026-11-24"), ("--end", "2026-11-28"),
                       ("--as-of", "2026-11-27T08:00:01Z")]:
        rejected = _report(capsys, [*read, arg, value], 2)
        assert rejected["error"] == "Selection outside daily Build"
    for module, args in [("prajna_core.discovery", read), ("prajna_core.data", [*read, "--sql", "not-a-selector"]),
                         ("prajna_core.data", [*read[:-1], "example.json"]),
                         ("prajna_core.data", [*read, "--fields", "volume"])]:
        run = module_cli(module, *args, cwd=tmp_path)
        assert run.returncode == 2 and "11.99" not in run.stdout + run.stderr


def _objects(root):
    objects = {}
    for path in root.rglob("*"):
        if path.is_file():
            objects.setdefault(hashlib.sha256(path.read_bytes()).hexdigest(), []).append(path)
    return objects


def test_revision_reuses_unchanged_partitions_without_copying_or_retargeting_builds(tmp_path, capsys):
    from prajna_core.data.market_versions import read_market_version

    first = _import(tmp_path)
    data = tmp_path / "PrajnaData"
    before = _objects(data)
    selection = ["--symbols", "000066", "--fields", "open"]
    original = _report(capsys, _build(tmp_path, first, *selection))
    other = _report(capsys, _build(tmp_path, first, "--symbols", "513300", "--fields", "etf_open"))
    assert set(_objects(data)) - before.keys() == {original["build_id"], other["build_id"]}
    amended = tmp_path / "revision.json"
    amended.write_text(SAMPLE.read_text().replace('"11.01"', '"11.02"'))
    second = _import(tmp_path, amended)
    revised = _report(capsys, _build(tmp_path, second, *selection))
    assert original["build_id"] != revised["build_id"]
    versions = [read_market_version(data, version)[0] for version in (first, second)]
    old, new = ({p["sha256"] for p in version["partitions"]} for version in versions)
    assert len(old - new) == len(new - old) == 1
    objects = _objects(data)
    assert all(len(objects[key]) == 1 for key in old | new)
    for build, price in [(original, "11.01"), (revised, "11.02")]:
        args = ["read-build", "--workspace", str(tmp_path), "--build", build["build_id"]]
        assert _report(capsys, args)["rows"]["daily"][0]["open"] == price


@pytest.mark.parametrize("object_type", ["build", "version", "partition", "source"])
@pytest.mark.parametrize("reason", ["Missing", "Hash mismatch"])
def test_read_fails_closed_on_missing_or_changed_reference(tmp_path, capsys, object_type, reason):
    from prajna_core.data.market_versions import read_market_version

    version = _import(tmp_path)
    data = tmp_path / "PrajnaData"
    manifest, _ = read_market_version(data, version)
    build = _report(capsys, _build(tmp_path, version, "--symbols", "000066", "--fields", "close"))
    part = next(p for p in manifest["partitions"] if p["table"] == "daily")
    key = {"build": build["build_id"], "version": version, "source": manifest["package_sha256"],
           "partition": part["sha256"]}[object_type]
    target, = _objects(data)[key]
    if reason == "Missing":
        target.unlink()
    else:
        target.write_bytes(b"corrupt")
    args = ["read-build", "--workspace", str(tmp_path), "--build", build["build_id"]]
    assert reason in _report(capsys, args, 2)["error"]
    if object_type != "build":
        # The operator must narrow the selector before opening the referenced version.
        denied = _report(capsys, [*args, "--fields", "volume"], 2)
        assert denied["error"] == "Selection outside daily Build"


def test_operator_must_choose_one_exact_build_not_a_list_of_versions(tmp_path, capsys):
    version = _import(tmp_path)
    stock = _report(capsys, _build(tmp_path, version, "--symbols", "000066", "--fields", "volume"))
    etf = _report(capsys, _build(tmp_path, version, "--symbols", "513300", "--fields", "etf_volume"))
    run = module_cli("prajna_core.data", "read-build", "--workspace", tmp_path,
                     "--build", stock["build_id"], "--build", etf["build_id"], cwd=tmp_path)
    assert run.returncode == 2 and "only once" in run.stderr
    assert not run.stdout
