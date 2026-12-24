"""Invented personal custody, including the offline subset path. No live data."""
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

from prajna_core.contracts.data import DateRange
from prajna_core.data import etf_personal_dataset as datasets
from prajna_core.data.etf_personal_comparison import personal_view_inputs
from prajna_core.workspace.roots import resolve_workspace


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.usefixtures("isolated_market_roots")
@pytest.mark.skipif(not native_layout_host(), reason="requires bundled frozen column encoder")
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
    datasets.organize_named_history(roots, "child", symbols[:2], DateRange(START, END))
    with datasets.open_personal_discovery(roots, "child") as view:
        original = personal_view_inputs(view)
        expected = view.portfolio_projection(**original[1])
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
