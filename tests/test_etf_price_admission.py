"""Invented personal custody, including the offline subset path. No live data."""
import json
import os
import shutil
from datetime import UTC, datetime

import pytest
from cli_helpers import data_report
from layout_test_host import native_layout_host
from test_personal_etf_shared_cut import CUT, END
from test_v2_etf_basket_continuity import START, invented_basket_history
from test_v2_etf_history import history
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core import discovery
from prajna_core.contracts.data import DateRange
from prajna_core.data import etf_layout_component, etf_members, etf_research
from prajna_core.data import etf_personal_dataset as datasets
from prajna_core.data.etf_personal_comparison import personal_view_inputs
from prajna_core.workspace.roots import resolve_workspace

# CI runs the native encoder on the macOS lane and the portable reader on Linux.
if native_layout_host():
    pytestmark = pytest.mark.isolation


def organize_for_reader(roots, symbols, monkeypatch, name="child", start=START, end=END):
    def organize():
        return datasets.organize_named_history(roots, name, symbols, DateRange(start, end))

    native = native_layout_host()
    assert etf_layout_component.supported_target() is native
    if native:
        return organize()

    lake = roots.data / "market_data"
    with pytest.raises(ValueError, match="Missing or incompatible ETF layout component"):
        organize()
    for group in ("etf_layouts", "etf_frozen_links", "etf_frozen_commits"):
        assert not list((lake / group).glob("*/*"))

    # Only the reader fixture uses ordinary row groups. Never claim column contiguity here.
    encode = etf_members._encode

    def portable(symbol, days, *, column_layout):
        assert column_layout
        return encode(symbol, days)

    with monkeypatch.context() as patch:
        patch.setattr(etf_members, "_encode", portable)
        return organize()


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.usefixtures("isolated_market_roots")
def test_verified_price_plan_and_execution(tmp_path, capsys, platform, transfers, monkeypatch):
    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    invented_basket_history(transfers)
    symbols = ("511260", "513300", "518880")
    generate = transfers.amend

    def with_halt(packet):
        generate(packet)
        if item := packet["bars"].get("sh.511260"):
            item["rows"][5][2:] = ["", "", "", "", "9", "0", "0", "3", "0"]

    transfers.amend = with_halt

    def freeze(name, mode, selected, *extra):
        intake = history(ws, capsys, mode, "--personal-research", "--dataset", name,
                         "--symbols", *selected, *extra, start=START, end=END)
        opts = ("etf-dataset", "--name", name, "--warmup", "2", "--discovery-end", CUT)
        plan = data_report(ws, capsys, *opts)
        data_report(ws, capsys, *opts, "--confirm", plan["preview_id"])
        return intake["etf_handoff_version"]

    parent = freeze("parent", "--execute", symbols)
    freeze("child", "--offline", symbols[:2], "--version", parent)
    with datasets.open_personal_discovery(roots, "child") as view:
        original = personal_view_inputs(view)
        expected = view.portfolio_projection(**original[1])
    before = set((roots.data / "market_data/etf_members").glob("*/*"))
    report = organize_for_reader(roots, symbols[:2], monkeypatch)
    if native_layout_host():
        assert set((roots.data / "market_data/etf_members").glob("*/*")) == before
    assert report["status"] == "recorded" and report["requests"] == 0
    assert report["dataset_id"] == original[0]["dataset_id"]
    counts = []
    assess = datasets.assess_native_etf_facts

    def observed(*args, **kwargs):
        counts.append(args[2])
        return assess(*args, **kwargs)

    monkeypatch.setattr(datasets, "assess_native_etf_facts", observed)
    with datasets.open_price_portfolio(roots, "child", preview=True) as view:
        assert personal_view_inputs(view) == original
        assert not hasattr(view, "portfolio_projection")
        assert counts == []
        assert view.metadata["coverage"]["511260"]["session_issues"][0]["reason"] == "confirmed_halt"
        proof = view.layout_proof()
    with datasets.open_price_portfolio(roots, "child", preview=False) as view:
        assert personal_view_inputs(view) == original
        assert proof == view.layout_proof() and proof
        assert view.portfolio_projection(**original[1]) == expected
        assert len(counts) == 1
        changed = view.portfolio_projection(**original[1])
        changed["observations"][0]["system"]["received_at"] = "mutated"
        assert view.portfolio_projection(**original[1]) == expected
        assert len(counts) == 1
        view.evidence(fields=["etf_close"])
        assert len(counts) == 2
        with view.decision_scope() as check:
            check()
        object.__setattr__(view._source, "deadline", datetime(2000, 1, 1, tzinfo=UTC))
        with pytest.raises(ValueError):
            view.checkpoint()
    with pytest.raises(ValueError):
        view.checkpoint()
    with datasets.open_price_portfolio(roots, "child", preview=False) as active:
        registration = datasets._source_path(active._source.request, active._source.key)
        copy = tmp_path / "replaced"
        copy.write_bytes(registration.read_bytes())
        copy.chmod(0o600)
        reads = []
        pread = os.pread

        def replace_after_footer(fd, size, start):
            data = pread(fd, size, start)
            reads.append(start)
            if len(reads) == 1:
                assert start + size == os.fstat(fd).st_size
                os.replace(copy, registration)
            return data

        with monkeypatch.context() as patch:
            patch.setattr(os, "pread", replace_after_footer)
            with pytest.raises(datasets.DecisionStopped):
                active.portfolio_projection(**original[1])
        assert len(reads) == 1
    command = ["etf", "--workspace", str(ws)]
    params = ["--dataset", "child", "--strategy", "demo", "--template", "fixed"]
    assert discovery.main([*command, "preview", *params]) == 0
    plan = json.loads(capsys.readouterr().out)
    reads.clear()

    def replace_directory(fd, size, start):
        data = pread(fd, size, start)
        reads.append(start)
        if len(reads) == 1:
            assert start + size == os.fstat(fd).st_size
            saved = registration.parent.rename(tmp_path / "saved")
            shutil.copytree(saved, registration.parent)
            (saved / "withdrawn-test.json").write_text("{}")
        return data

    with monkeypatch.context() as patch:
        patch.setattr(os, "pread", replace_directory)
        patch.setattr(etf_research, "_attempt", lambda *a, **kw: pytest.fail("strategy reached"))
        assert discovery.main([*command, "run", *params, "--preview-id", plan["preview_id"],
                               "--run", "refused"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"
    assert len(reads) == 1
    assert not list((ws / ".prajna").rglob("refused"))
    lake = roots.data / "market_data"
    commit, = (lake / "etf_frozen_commits").glob("*/*")
    with datasets.open_price_portfolio(roots, "child", preview=False) as active:
        saved = commit.rename(tmp_path / "commit")
        with pytest.raises(ValueError, match="layout"):
            active.portfolio_projection(**original[1])
    with datasets.open_price_portfolio(roots, "child", preview=True) as fallback:
        assert fallback.layout_proof() == {}
        assert personal_view_inputs(fallback) == original
    saved.rename(commit)
    with datasets.open_price_portfolio(roots, "child", preview=True) as active:
        commit.write_bytes(b"f" * 64)
        with pytest.raises(ValueError, match="layout"):
            active.checkpoint()


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.usefixtures("isolated_market_roots")
def test_new_named_price_basket_and_subwindow_reuse_the_exact_selection(tmp_path, capsys, platform, transfers, monkeypatch):
    from prajna_core.registry.portfolio import create_portfolio_package

    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    invented_basket_history(transfers)
    name = "orchid-" + os.urandom(4).hex()
    symbols = ("511260", "513300", "518880")
    history(ws, capsys, "--execute", "--personal-research", "--dataset", name,
            "--symbols", *symbols, start=START, end=END)
    opts = ("etf-dataset", "--name", name, "--warmup", "2", "--discovery-end", CUT)
    plan = data_report(ws, capsys, *opts)
    data_report(ws, capsys, *opts, "--confirm", plan["preview_id"])
    create_portfolio_package(roots.strategies, "sprout", symbols, template="fixed")
    with datasets.open_personal_discovery(roots, name) as ordinary:
        parent, _, binding = personal_view_inputs(ordinary)
        start, end = parent["dev_calendar"][3], parent["dev_calendar"][-2]
        narrow = ordinary.for_scoring(start, end)
        local = narrow.metadata["selection"]
        expected = narrow.portfolio_projection(**local)
        local_id = narrow.evidence(**local)
        assert local_id["evidence_id"] != binding["evidence_id"]
    calls = []
    assess = datasets.assess_native_etf_facts

    def counted(*args, **kw):
        calls.append(args[2])
        return assess(*args, **kw)

    monkeypatch.setattr(datasets, "assess_native_etf_facts", counted)
    with datasets.open_price_portfolio(roots, name, preview=False) as view:
        assert personal_view_inputs(view)[2] == binding
        window = view.for_scoring(start, end)
        assert window.evidence(**local) == local_id
        result = window.portfolio_projection(**local)
        assert result == expected
        result["observations"][0]["system"]["received_at"] = "mutated"
        assert window.portfolio_projection(**local) == expected
        assert len(calls) == 2
        assert window.can_scope_decisions()
        members = window.member_observations(**local)
        members[0]["system"]["received_at"] = "mutated"
        assert window.portfolio_projection(**local) == expected
        assert window.evidence(**local) == local_id
        with pytest.raises(ValueError):
            window.for_scoring(start, CUT)

    args = ["etf", "--workspace", str(ws)]
    full = ["--dataset", name, "--strategy", "sprout"]
    flags = [*full, "--score-start", start, "--score-end", end]
    assert discovery.main([*args, "preview", *flags]) == 0
    plan = json.loads(capsys.readouterr().out)
    reached = []
    opens = []
    open_portfolio = datasets.open_price_portfolio

    def observed_open(roots, dataset_name, *, preview, version_id=None):
        opens.append((dataset_name, preview))
        return open_portfolio(roots, dataset_name, preview=preview, version_id=version_id)

    monkeypatch.setattr(datasets, "open_price_portfolio", observed_open)

    def stop(roots, args, plan, package, projection, checkpoint, *, decision_scope=None):
        assert decision_scope is not None
        if "scoring_window" in plan:
            assert projection["observations"] == expected["observations"]
        else:
            assert projection["dev_calendar"] == list(parent["dev_calendar"])
        with decision_scope() as check:
            check()
        reached.append(plan["preview_id"])
        raise etf_research.TrialError("test stop before worker")

    monkeypatch.setattr(etf_research, "_attempt", stop)
    assert discovery.main([*args, "run", *flags, "--run", "window", "--preview-id", plan["preview_id"]]) == 2
    assert reached == [plan["preview_id"]]
    capsys.readouterr()
    assert discovery.main([*args, "run", *flags, "--run", "direct"]) == 2
    assert reached == [plan["preview_id"]] * 2
    assert opens == [(name, False)] * 2
    capsys.readouterr()
    opens.clear()
    assert discovery.main([*args, "run", *full, "--run", "direct_full"]) == 2
    assert len(reached) == 3 and reached[-1] != plan["preview_id"]
    assert opens == [(name, False)]
