"""Private operator and projected Discovery seams over synthetic daily evidence."""

import hashlib
import json
import sys

import pytest
from cli_helpers import assert_hex, module_cli, offline_env, repo_root

from prajna_core.data.cli import main
from prajna_core.data.daily_builds import build_daily
from prajna_core.data.market_versions import import_daily


def _build(root, *, amend=False, trailing=None):
    package = json.loads((repo_root() / "examples/daily-synthetic.json").read_text())
    if trailing is not None:
        second = package["daily"][-1]
        second["available_at"] = "2026-11-26T15:32:00+08:00"
        package["daily"].append({
            **second, "date": "2026-11-27", "available_at": "2026-11-27T15:31:00+08:00",
            "open": trailing, "high": trailing, "low": trailing, "close": trailing,
        })
    if amend:
        package["calendar"].update({"2026-11-29": [], "2026-11-30": ["SSE", "SZSE"], "2026-12-01": ["SZSE"]})
        package["collected_at"] = "2026-12-02T12:00:00+08:00"
        package["daily"][0]["open"] = "11.02"
    path = root / "synthetic.json"
    path.write_text(json.dumps(package))
    data = root / "PrajnaData"
    version = import_daily(data, path, hashlib.sha256(path.read_bytes()).hexdigest())
    return build_daily(data, version["version_id"], symbols=["513300", "000066"],
                       fields=["open", "volume", "etf_close", "suspended"], start="2026-11-25",
                       end=max(package["calendar"]), as_of=package["collected_at"])


def _report(capsys, root, *args, code=0):
    assert main([*args, "--workspace", str(root)]) == code
    return json.loads(capsys.readouterr().out)


def test_named_cycle_retains_gap_and_cut_and_discloses_overlap(tmp_path, capsys):
    build = _build(tmp_path)
    args = ["cycle-daily", "--build", build["build_id"], "--name", "first"]
    run = module_cli("prajna_core.data", *args, cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr or run.stdout
    original = json.loads(run.stdout)
    assert_hex(original["cycle_id"])
    assert original["data_kind"] == "synthetic"
    assert original["development"] == ["2026-11-25", "2026-11-26"]
    assert original["validation"] == ["2026-11-27"]
    again = _report(capsys, tmp_path, *args[:-1], "other")
    assert again["cycle_id"] != original["cycle_id"]
    assert again["validation_overlap"] == [
        {"cycle_id": original["cycle_id"], "dates": ["2026-11-27"], "now_in_discovery": []}
    ]
    revision = _build(tmp_path, amend=True)
    update = ["cycle-daily", "--build", revision["build_id"], "--name"]
    assert "frozen" in _report(capsys, tmp_path, *update, "first", code=2)["error"]
    changed = _report(capsys, tmp_path, *update, "revised")
    assert changed["development"][-1] == "2026-11-27"
    assert changed["validation"] == ["2026-11-30", "2026-12-01"]
    assert changed["validation_overlap"] == [
        {"cycle_id": row["cycle_id"], "dates": [], "now_in_discovery": ["2026-11-27"]}
        for row in (original, again)
    ]
    assert _report(capsys, tmp_path, *args) == original


def test_required_inputs_and_prior_warmup_precede_single_cut(tmp_path, capsys):
    build = _build(tmp_path, amend=True)
    args = ["cycle-daily", "--build", build["build_id"], "--name", "warm", "--warmup", "1"]
    # No second contemporary ETF quote. Never drop the fund to start earlier.
    blocked = _report(capsys, tmp_path, *args, code=2)
    assert "common" in blocked["error"]
    stock = [*args, "--symbols", "000066", "--fields", "open", "volume"]
    result = _report(capsys, tmp_path, *stock)
    assert result["warmup"] == ["2026-11-25"]
    assert result["development"] == ["2026-11-26", "2026-11-27"]
    assert result["validation"] == ["2026-11-30", "2026-12-01"]
    assert "frozen" in _report(capsys, tmp_path, *stock, "--signal-cutoff", "16:00", code=2)["error"]
    no_inputs = [*args[:-3], "early", "--signal-cutoff", "15:30"]
    assert "common" in _report(capsys, tmp_path, *no_inputs, code=2)["error"]
    assert "error" in _report(capsys, tmp_path, *args[:-1], "-1", code=2)


def _read(cycle):
    return ["project-daily", "--name", cycle["name"], "--cycle", cycle["cycle_id"]]


def test_content_and_grant_bound_reuse_with_no_trailing_or_operator_identifiers(tmp_path, capsys):
    build = _build(tmp_path)
    cmd = ["cycle-daily", "--build", build["build_id"], "--symbols", "000066", "--fields", "volume", "--name"]
    cycle = _report(capsys, tmp_path, *cmd, "pilot")
    run = module_cli("prajna_core.data", *_read(cycle), cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr or run.stdout
    dev = json.loads(run.stdout)
    assert dev["scope"] == "development" and dev["data_kind"] == "synthetic"
    assert dev["dev_calendar"] == ["2026-11-25", "2026-11-26"]
    assert dev["units"] == {"volume": "shares"}
    assert [r["volume"] for r in dev["rows"]["daily"]] == [100, 0]
    assert dev["rows"]["status"] == []
    for private in ("2026-11-27", "513300", "11.99", "validation", "build_id", str(tmp_path),
                    cycle["cycle_id"], build["version_id"], build["build_id"]):
        assert private not in run.stdout
    other = _report(capsys, tmp_path, *cmd, "other")
    assert other["dev_snapshot_id"] == cycle["dev_snapshot_id"]
    assert _report(capsys, tmp_path, *_read(other)) == dev
    broad = _report(capsys, tmp_path, *cmd[:3], "--name", "broad")
    assert broad["dev_snapshot_id"] != cycle["dev_snapshot_id"]
    for key in (broad["cycle_id"], broad["dev_snapshot_id"], cycle["dev_snapshot_id"], build["build_id"]):
        assert "rows" not in _report(capsys, tmp_path, *_read(cycle)[:-1], key, code=2)
    for extension in (["--fields", "open"], ["--end", "2026-11-27"], ["--name", "broad"]):
        refused = module_cli("prajna_core.data", *_read(cycle), *extension, cwd=tmp_path)
        assert refused.returncode == 2 and not refused.stdout


def test_reuse_checks_grant_projection_and_pinned_objects(tmp_path, capsys):
    build = _build(tmp_path)
    args = ["cycle-daily", "--build", build["build_id"], "--name", "frozen"]
    cycle = _report(capsys, tmp_path, *args)
    other = _report(capsys, tmp_path, *args[:-1], "other")
    assert other["dev_snapshot_id"] == cycle["dev_snapshot_id"]
    evidence = {}
    for path in (tmp_path / "PrajnaData").rglob("*"):
        if path.is_file():
            evidence.setdefault(hashlib.sha256(path.read_bytes()).hexdigest(), []).append(path)
    for key in [build["build_id"], build["version_id"], cycle["dev_snapshot_id"]]:
        target, = evidence[key]
        good = target.read_bytes()
        target.write_bytes(b"{}")
        try:
            for action in (_read(cycle), args):
                assert "rows" not in _report(capsys, tmp_path, *action, code=2)
        finally:
            target.write_bytes(good)


def test_label_window_cannot_cross_cut_or_use_warmup(tmp_path, capsys):
    build = _build(tmp_path, amend=True)
    cycle = _report(capsys, tmp_path, "cycle-daily", "--name", "labels", "--build", build["build_id"],
                    "--symbols", "000066", "--fields", "volume", "--warmup", "1")
    query = [*_read(cycle), "--label-from", "2026-11-26", "--horizon", "1"]
    result = _report(capsys, tmp_path, *query)
    assert result["label_window"] == ["2026-11-26", "2026-11-27"]
    assert [row["volume"] for row in result["rows"]["daily"]] == [0]  # Do not skip the market-wide gap.
    for flags in (["--label-from", "2026-11-25", "--horizon", "1"],
                  ["--label-from", "2026-11-27", "--horizon", "1"], ["--horizon", "1"],
                  ["--label-from", "2026-11-26"], ["--label-from", "2026-11-26", "--horizon", "-1"]):
        blocked = _report(capsys, tmp_path, *_read(cycle), *flags, code=2)
        assert "rows" not in blocked and "2026-11-30" not in json.dumps(blocked)


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="requires the real Discovery kernel boundary")
def test_isolated_daily_handoff_sees_only_checked_minimal_projection(tmp_path, capsys):
    from prajna_core.data.daily_cycles import run_daily_discovery

    build = _build(tmp_path)
    cycle = _report(capsys, tmp_path, "cycle-daily", "--name", "isolated", "--build", build["build_id"],
                    "--symbols", "000066", "--fields", "volume")
    allowed = _report(capsys, tmp_path, *_read(cycle))
    source = """
from pathlib import Path
grant = Path(DEV_SNAPSHOT)
assert [p.name for p in grant.iterdir()] == ["daily.json"]
print((grant / "daily.json").read_text())
"""
    result = run_daily_discovery(tmp_path / "PrajnaData", "isolated", cycle["cycle_id"], source)
    assert json.loads(result.stdout) == allowed


def test_trailing_change_cannot_affect_visible_projection_or_backdate_late_bar(tmp_path, capsys):
    cycles = []
    for name, value in [("old", "12.01"), ("changed", "12.02")]:
        build = _build(tmp_path, trailing=value)
        create = ["cycle-daily", "--name", name, "--build", build["build_id"], "--symbols", "000066"]
        assert "error" in _report(capsys, tmp_path, *create, "--fields", "open", "etf_close", code=2)
        cycle = _report(capsys, tmp_path, *create, "--fields", "open")
        cycles.append(cycle)
        assert [r["open"] for r in _report(capsys, tmp_path, *_read(cycle))["rows"]["daily"]] == ["11.01"]
        denied = module_cli("prajna_core.discovery", *_read(cycle), cwd=tmp_path)
        assert denied.returncode == 2 and not denied.stdout
    assert cycles[0]["cycle_id"] != cycles[1]["cycle_id"]
    assert cycles[0]["dev_snapshot_id"] == cycles[1]["dev_snapshot_id"]
