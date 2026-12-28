"""Offline, invented dataset and managed workspace only."""
import inspect
import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
from cli_helpers import offline_env, repo_root
from layout_test_host import native_layout_host
from packaging.requirements import Requirement
from test_etf_offline_frozen_subset import retained_receipts
from test_personal_etf_shared_cut import CUT, END
from test_v2_etf_basket_continuity import START, invented_basket_history
from test_v2_etf_cross_basket import receipt
from test_v2_etf_history import history
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import command, initialize, publish_skills
from test_workspace_setup import platform as platform

from prajna_core.data import (
    acquisition,
    etf_layout_component,
    etf_research_builds,
)
from prajna_core.data.etf_personal_dataset import open_personal_discovery
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_locked_layout():
    project = tomllib.loads((repo_root() / "pyproject.toml").read_text())
    assert not any(Requirement(dep).name == "prajna-layout430" for dep in project["project"]["dependencies"])
    assert "prajna-layout430" not in (repo_root() / "uv.lock").read_text()


def _generation(platform, *, legacy):
    repo = platform[0]
    data = Path("src/prajna_core/data")
    for name in ("etf_layout_component.py", "layout430-macos26-arm64.bin"):
        if legacy:
            (repo / data / name).unlink()
        else:
            shutil.copyfile(repo_root() / data / name, repo / data / name)
    handoff = data / "etf_handoff.py"
    source = (repo_root() / handoff).read_text()
    acquisition = data / "acquisition.py"
    writer = (repo_root() / acquisition).read_text()
    if legacy:
        # Reproduce the old three-field, dated-only writer without changing
        # any runtime authorization or data files in either generation.
        start = source.index("        from prajna_core.data.etf_layout_component import supported_target",
                             source.index("def publish_personal_history("))
        stop = source.index('        report["etf_handoff_version"] = archive_pack_receipt', start)
        source = source[:start] + source[stop:]
        assert writer.count("personal_history=private_precision,") == 1
        writer = writer.replace("personal_history=private_precision,", "personal_history=False,")
        writer = writer.replace("if predecessor else private_precision and personal_history", "if predecessor else False")
    (repo / acquisition).write_text(writer)
    (repo / handoff).write_text(source)
    return publish_skills(platform, *(("prajna-validation", "prajna-shadow") if legacy else ()))


def _installed_receipts(roots, trials, *, seed=False):
    # Test-only invented reports, sealed and restored by the active installation.
    code = """
import json, sys
from pathlib import Path
from prajna_core.contracts.schema import digest
from prajna_core.data import etf_research_reports as reports
from prajna_core.data.etf_personal_dataset import open_personal_discovery
from prajna_core.data.etf_personal_comparison import personal_view_inputs
from prajna_core.workspace.roots import resolve_workspace
"""
    code += inspect.getsource(receipt) + "\n" + inspect.getsource(retained_receipts)
    code += """
roots = resolve_workspace(Path.cwd())
saved = retained_receipts(roots, ["long"], seed=sys.argv[1]=="True", trials=sys.argv[2:])
print(json.dumps(sorted(saved.values())))
"""
    return json.loads(subprocess.check_output([roots.python, "-I", "-c", code, str(seed), *trials],
                                              cwd=roots.root, text=True, timeout=180))


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_named_offline(tmp_path, capsys, transfers, platform, monkeypatch):
    native = native_layout_host()
    assert etf_layout_component.supported_target() is native
    ws = tmp_path / "managed"
    platform = _generation(platform, legacy=True)
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    invented_basket_history(transfers)
    symbols = ("511260", "518880")
    audit = tmp_path / "audit"
    audit.mkdir()
    env = {**platform[2], **offline_env(audit)}
    packets = {}
    for symbol in symbols:
        plan = {"codes": ["sh." + symbol], "interval": {"start": START, "end": END}}
        payload, _, _ = acquisition.collect_sdk(roots, {"plan": plan})
        packets["sh." + symbol] = json.loads(payload)
    with (audit / "sitecustomize.py").open("a") as f:
        f.write("import json\nfrom prajna_core.data import acquisition\n")
        f.write(f"packets = {packets!r}\n")
        f.write("""
def invented(roots, report):
    code, = report["plan"]["codes"]
    packet = packets[code]
    refs = report.get("_verified_components", {})
    if refs:
        packet["reused_components"] = {k:v["ref"] for k,v in refs.items()}
    report.update(requests=3-len(refs), attempts=1)
    return json.dumps(packet).encode(), report["requests"], None
acquisition.collect_sdk = invented
""")

    def installed_data(command, *arguments, code=0):
        process = subprocess.run([roots.python.with_name("prajna-data"), command, "--workspace", ws, *arguments],
                                 cwd=ws, env=env, capture_output=True, text=True, timeout=180)
        assert process.returncode == code, process.stdout + process.stderr
        return json.loads(process.stdout)

    scope = ("--personal-research", "--dataset", "long", "--symbols", *symbols, "--start", START, "--end", END)

    def intake(mode, code=0):
        return history(ws, capsys, mode, "--personal-research", "--dataset", "long", "--symbols", *symbols,
                       start=START, end=END, code=code)

    original = installed_data("etf-history", "--execute", *scope)
    opts = ("etf-dataset", "--name", "long", "--warmup", "2", "--discovery-end", CUT)
    preview = installed_data(*opts)
    freeze = installed_data(*opts, "--confirm", preview["preview_id"])
    assert not list(roots.data.rglob("*.parquet"))
    from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt

    published = read_pack_receipt(roots.data, original["etf_handoff_version"])
    assert "member_indexes" not in published
    for identity in published["plan"]["versions"]:
        header = read_daily_version_header(roots.data, identity)
        assert "etf_storage" not in header
        assert "development_fields" not in header["acquisition"]["coverage"]["personal_daily"]
        for part in header["partitions"]:
            if part["table"] in {"daily", "status"}:
                pin = part["sha256"]
                assert (roots.data / "market_data/daily_parquet" / pin[:2] / pin).is_file()
    with open_personal_discovery(roots, "long") as view:
        before = view.portfolio_projection()
    trials = tuple(f"monthly-{i}" for i in range(10))
    saved = _installed_receipts(roots, trials, seed=True)
    assert len(saved) == 10
    state = ws / ".prajna/workspace.json"
    previous = state.read_bytes()

    def owner_files():
        dirs = (state.parent / "etf-datasets", state.parent / "etf-personal-dataset-reports",
                roots.data / "market_data/daily_cycles/native-etf")
        return {p.relative_to(ws): p.read_bytes() for directory in dirs for p in directory.rglob("*")
                if p.is_file() and p.suffix in {".json", ".pin"}}

    baseline = owner_files()
    assert len([p for p in baseline if p.name == "comparison.json"]) == len(trials)
    assert len([p for p in baseline if p.name == "authority.json"]) == len(trials)
    assert any("native-etf" in p.parts and p.suffix == ".pin" for p in baseline)
    old_python = roots.python
    assert "prajna-layout430" not in json.loads(previous)["installation"]["packages"]
    lake = roots.data / "market_data"
    allowed = set()
    for path in (lake / "daily_versions").glob("*/*"):
        for part in json.loads(path.read_bytes())["partitions"]:
            if part["table"] in {"daily", "status"} and part["date"] <= CUT:
                allowed.add(part["sha256"])
    old_files = {p: (p.stat().st_mtime_ns, p.stat().st_ino) for p in lake.rglob("*") if p.is_file()}
    release = _generation(platform, legacy=False)
    args = ("upgrade", "--workspace", ws, "--revision", release[1])
    def setup(*arguments):
        return subprocess.run([resolve_workspace(ws).python.with_name("prajna-setup"), *arguments],
                              cwd=ws, env=release[2], capture_output=True, text=True, timeout=180)

    assert setup("verify", "--workspace", ws).returncode == 0
    plan = setup(*args)
    assert plan.returncode == 0 and previous == state.read_bytes()
    links = {path: path.readlink() for path in ws.glob(".*/skills/*")}
    directory = ws / ".github/skills"
    directory.chmod(0o500)
    try:
        failed = setup(*args, "--confirm")
        assert failed.returncode == 1 and str(directory) in json.loads(failed.stdout)["error"]
        assert state.read_bytes() == previous and old_python.is_file()
        assert {path: path.readlink() for path in ws.glob(".*/skills/*")} == links
    finally:
        directory.chmod(0o700)
    assert command("verify", "--workspace", ws, env=release[2]).returncode == 0
    activated = setup(*args, "--confirm")
    assert activated.returncode == 0, activated.stdout
    assert Path(json.loads(activated.stdout)["previous_state"]).read_bytes() == previous
    roots = resolve_workspace(ws)
    assert old_python.is_file() and roots.python != old_python
    assert "prajna-layout430" not in json.loads(state.read_bytes())["installation"]["packages"]
    assert command("verify", "--workspace", ws, env=release[2]).returncode == 0
    read = etf_research_builds.read_native_etf_partition
    days = []

    def guard(root, version, day, *args, **kwargs):
        assert day <= CUT
        days.append(day)
        return read(root, version, day, *args, **kwargs)

    monkeypatch.setattr(etf_research_builds, "read_native_etf_partition", guard)
    physical = set()
    path_open = Path.open

    def trace_physical(path, *args, **kwargs):
        if path.parent.parent == lake / "daily_sources":
            pytest.fail("Unexpected source capture read")
        if path.parent.parent == lake / "daily_parquet":
            assert path.name in allowed
            physical.add(path.name)
        return path_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", trace_physical)
    # The first column publication must run entirely in the installed command.
    trace_file = tmp_path / "opened"
    env = {**release[2], **offline_env(audit)}
    with (audit / "sitecustomize.py").open("a") as stream:
        stream.write(f"allowed = {allowed!r}\ntrace_file = {str(trace_file)!r}\n")
        stream.write("""
from pathlib import Path
def track(event, args):
    if event != "open" or not isinstance(args[0], str):
        return
    path = Path(args[0])
    if path.parent.parent.name == "daily_sources":
        os._exit(87)
    if path.parent.parent.name == "daily_parquet":
        if path.name not in allowed:
            os._exit(88)
        with open(trace_file, "a") as out:
            print(path.name, file=out)
sys.addaudithook(track)
""")
    assert not list((lake / "etf_members").glob("*/*"))
    assert not list((lake / "etf_frozen_links").glob("*/*"))
    assert not list((lake / "etf_frozen_commits").glob("*/*"))
    with open_personal_discovery(roots, "long") as old_view:
        assert old_view.portfolio_layout() == "daily_partitions"
        assert old_view.portfolio_projection() == before
    if not native:
        # Observe the original installed exception, not a replacement for the encoder or transport.
        events = tmp_path / "encoder-events"
        with (audit / "sitecustomize.py").open("a") as stream:
            stream.write(f"events = {str(events)!r}\n")
            stream.write("""
def note(value):
    with open(events, "a") as fp:
        print(value, file=fp)

def observe(frame, event, arg):
    if event != "call":
        return None
    site = (frame.f_globals.get("__name__"), frame.f_code.co_name)
    if site == ("prajna_core.adapters.baostock_collector", "collect_sdk"):
        note("provider")
    if site == ("prajna_core.data.etf_layout_component", "verified_component"):
        def observe_encoder(frame, event, arg):
            if event == "exception" and arg[0] is ValueError:
                note(str(arg[1]))
            return observe_encoder
        return observe_encoder

sys.settrace(observe)
""")
        refusal = installed_data("etf-history", "--offline", *scope, code=2)
        assert refusal["stage"] == "etf-history" and refusal["status"] == "error"
        assert refusal["error"] == "Invalid ETF history scope, storage or evidence"
        assert events.read_text().splitlines() == [
            "Missing or incompatible ETF layout component. Restore the matching installation."
        ]
        assert not {"layout", "etf_handoff_version"} & refusal.keys()
        assert set(trace_file.read_text().splitlines()) == allowed
        for group in ("etf_members", "etf_indexes", "etf_layouts", "etf_frozen_links", "etf_frozen_commits"):
            assert not list((lake / group).glob("*/*"))
        assert owner_files() == baseline and _installed_receipts(roots, trials) == saved
        assert all((p.stat().st_mtime_ns, p.stat().st_ino) == stat for p, stat in old_files.items())
        with open_personal_discovery(roots, "long", version_id=freeze["dataset_id"]) as view:
            assert view.portfolio_layout() == "daily_partitions" and view.portfolio_projection() == before
        assert len(transfers) == 2
        return
    result = installed_data("etf-history", "--offline", *scope)
    assert result["layout"] == "etf_frozen_layout_v1"
    assert set(trace_file.read_text().splitlines()) == allowed
    assert days and max(days) == CUT and physical == allowed
    assert sorted(retained_receipts(roots, ["long"], trials=trials).values()) == saved
    assert all((p.stat().st_mtime_ns, p.stat().st_ino) == stat for p, stat in old_files.items())
    assert len(transfers) == 2
    days.clear()
    assert intake("--offline") == result and not days
    installed = subprocess.run([roots.python.with_name("prajna-data"), "etf-history", "--workspace", ws,
                                "--offline", "--personal-research", "--dataset", "long", "--symbols", *symbols,
                                "--start", START, "--end", END], env=release[2], capture_output=True, text=True)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert json.loads(installed.stdout) == result
    assert result["requests"] == 0 and result["etf_handoff_version"] == original["etf_handoff_version"]
    assert result["dataset_id"] == freeze["dataset_id"]
    with open_personal_discovery(roots, "long") as view:
        reads = []
        pread = os.pread

        def trace(fd, size, offset):
            reads.append((offset, size))
            return pread(fd, size, offset)

        monkeypatch.setattr(os, "pread", trace)
        assert view.portfolio_projection() == before
        assert not days and len(reads) == 6
        assert view.for_scoring(view.metadata["dev_calendar"][-2], CUT).member_observations(fields=["etf_close"], symbols=[symbols[0]])
    assert sorted(retained_receipts(roots, ["long"], trials=trials).values()) == saved
    monkeypatch.setattr(os, "pread", pread)
    link, = (lake / "etf_frozen_links").glob("*/*")
    key = link.read_bytes()
    staged = {p: p.stat().st_mtime_ns for p in (lake / "etf_members").glob("*/*")}
    with open_personal_discovery(roots, "long") as view:
        layout = view.portfolio_layout()
        assert layout == "frozen_columns"
        link.rename(tmp_path / "missing")
        with pytest.raises(ValueError, match="committed"):
            view.portfolio_projection(expected_layout=layout)
        assert not days
    link.write_bytes(b"0" * 64)
    intake("--offline", code=2)
    assert link.read_bytes() == b"0" * 64 and not days
    link.rename(tmp_path / "wrong")
    assert installed_data("etf-history", "--offline", *scope) == result
    assert link.read_bytes() == key
    assert all(p.stat().st_mtime_ns == stamp for p, stamp in staged.items())
    for revision in (platform[1], release[1]):
        switch = ("upgrade", "--workspace", ws, "--revision", revision)
        planned = setup(*switch)
        assert planned.returncode == 0, planned.stdout
        confirmed = setup(*switch, "--confirm")
        assert confirmed.returncode == 0, confirmed.stdout
        assert setup("verify", "--workspace", ws).returncode == 0
        roots = resolve_workspace(ws)
        assert json.loads(state.read_bytes())["revision"] == revision
        assert _installed_receipts(roots, trials) == saved
        assert all((p.stat().st_mtime_ns, p.stat().st_ino) == stat for p, stat in old_files.items())
    with open_personal_discovery(roots, "long") as resumed:
        assert resumed.portfolio_projection() == before and not days
