"""A wholly invented SDK archive; no vendor, no real market or user workspace."""
import builtins
import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest
from cli_helpers import data_report, observed_run, offline_env
from test_personal_etf_shared_cut import CUT, END
from test_v2_etf_basket_continuity import START, THIRTEEN, invented_basket_history
from test_v2_etf_builds import no_payload
from test_v2_etf_cross_basket import receipt
from test_v2_etf_history import history
from test_v2_etf_history import transfers as transfers
from test_v2_etf_research_bridge import DENIED_ACCESS_AUDIT
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_research_reports as reports
from prajna_core.data.etf_personal_comparison import personal_view_inputs
from prajna_core.data.etf_personal_dataset import open_personal_discovery
from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def retained_receipts(roots, names, *, seed=False, trials=("monthly", "quarterly")):
    """Sealed synthetic report fixtures, not strategy executions."""
    evidence = {}
    for name in names:
        with open_personal_discovery(roots, name) as view:
            meta, selection, binding = personal_view_inputs(view)
            days = meta["dev_calendar"]
            for freq in trials:
                path = reports.personal_trial_path(roots, meta["cycle_id"], freq, **{
                    k: binding[k] for k in ("dataset_id", "frozen_id", "snapshot")})
                if seed:
                    row = receipt(meta["cycle_id"], selection["symbols"], days, [100] * len(days))
                    row.update(run_name=freq, label="synthetic stored trial", strategy_id="invented",
                               research_identity=digest([name, freq]), parameters={"frequency": freq})
                    for account in ("candidate", "benchmark", "buy_hold"):
                        row[account].update(fills=[], order_attempts=[])
                    reports.save(path, row, binding, view.checkpoint)
                evidence[name, freq] = digest(reports.restore(path, binding, view.checkpoint))
    return evidence


@contextmanager
def _member_file_opens(monkeypatch):
    """Trace genuine per-member reads and reject the legacy physical payload path."""
    opened = []
    real_open = builtins.open

    def observe(path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)):
            group = Path(path).parent.parent.name
            if group == "etf_members":
                opened.append(Path(path).name)
            if group in {"daily_sources", "daily_parquet", "daily_clocks"}:
                pytest.fail("A bound subset projection opened a daily market payload")
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as trace, no_payload(monkeypatch):
        trace.setattr(builtins, "open", observe)
        yield opened


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_offline_subset_preserves_its_parent_boundary_and_source(tmp_path, capsys, transfers, platform, monkeypatch):
    ws = tmp_path / "workspace"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    invented_basket_history(transfers)
    selected = ("510360", "513500", "511010", "518880")
    basket = [{"510500": "513500", "512880": "511010"}.get(symbol, symbol) for symbol in THIRTEEN]
    def intake(name, symbols):
        result = history(ws, capsys, "--execute", "--personal-research", "--dataset", name,
                         "--symbols", *symbols, start=START, end=END)
        return result["etf_handoff_version"]

    def freeze(name, version):
        opts = ("etf-dataset", "--name", name, "--source-version", version, "--warmup", "2", "--discovery-end", CUT)
        plan = data_report(ws, capsys, *opts)
        frozen = data_report(ws, capsys, *opts, "--confirm", plan["preview_id"])
        assert frozen["status"] == "recorded"
        return frozen

    from test_v2_etf_history import legacy_daily

    # This compatibility test physically withholds old daily partitions.
    with monkeypatch.context() as writer:
        legacy_daily(writer)
        versions = {name: intake(name, symbols) for name, symbols in (("thirteen", basket), ("twelve", basket[:-1]))}
    initial = {name: freeze(name, version) for name, version in versions.items()}
    receipts_before = retained_receipts(roots, versions, seed=True)
    lake = roots.data / "market_data"
    original_freezes = {p: p.read_bytes() for p in (lake / "daily_cycles" / "native-etf").iterdir() if p.is_file()}
    assert original_freezes
    immutable_groups = ("daily_sources", "daily_parquet", "daily_clocks")
    def objects():
        return {(p.relative_to(lake), p.stat().st_ino) for g in immutable_groups for p in (lake / g).rglob("*") if p.is_file()}
    original_objects = objects()
    assert original_objects and len(transfers) == 13

    def subset(*, name="four", parent=versions["thirteen"], symbols=selected, start=START, end=END, code=0):
        return history(ws, capsys, "--offline", "--personal-research", "--dataset", name, "--version", parent,
                       "--symbols", *symbols, start=start, end=end, code=code)
    from prajna_core.data import acquisition
    def deny(*args, **kwargs):
        pytest.fail("offline subset attempted an SDK transfer")
    monkeypatch.setattr(acquisition, "collect_sdk", deny)
    with no_payload(monkeypatch):
        # Fresh installed process. Any network call, quote/held-out payload read or
        # write to a data object aborts even if the application catches exceptions.
        audit = tmp_path / "audit"
        audit.mkdir()
        env = {**os.environ, **offline_env(audit), "PRAJNA_TEST_DENIAL_LAKE": str(lake.resolve()),
               "PRAJNA_TEST_ALLOWED_METADATA_WRITES": "pack_receipts"}
        with (audit / "sitecustomize.py").open("a") as stream:
            stream.write(DENIED_ACCESS_AUDIT)
        run = observed_run([roots.python.with_name("prajna-data"), "etf-history", "--workspace", ws,
                            "--offline", "--personal-research", "--dataset", "four", "--symbols", *selected,
                            "--version", versions["thirteen"], "--start", START, "--end", END],
                           cwd=ws, env=env, text=True, capture_output=True, timeout=60)
        assert run.returncode == 0, run.stderr or run.stdout
        published = json.loads(run.stdout)
        assert published["status"] == "recorded" and published["requests"] == 0
        assert subset() == published
        child = published["dataset_source"]["source_version_id"]
        assert child not in versions.values()
        stored = read_pack_receipt(roots.data, child)
        parent = read_pack_receipt(roots.data, versions["thirteen"])
        assert stored["plan"]["versions"] == sorted(s["version_id"] for s in parent["shards"]
                                                   if set(s["securities"]) & set(selected))
        assert stored["plan"]["date_view"]["parents"] == [versions["thirteen"]]
        frozen = freeze("four", child)
        for key in ("warmup", "development"):
            assert frozen[key] == initial["thirteen"][key] != initial["twelve"][key]
        with open_personal_discovery(roots, "four") as view:
            assert view.metadata["selection"]["symbols"] == sorted(selected)
        for name in versions:
            with open_personal_discovery(roots, name) as view:
                assert view.metadata["dataset_id"] == initial[name]["dataset_id"]
        assert subset(parent="0" * 64, code=2)["status"] == "error"
        assert subset(parent=versions["twelve"], symbols=basket[-2:], code=2)["status"] == "error"
        assert subset(end="2026-11-26", code=2)["status"] == "error"
        assert subset(name="twelve", code=2)["status"] == "error"
        assert retained_receipts(roots, versions) == receipts_before
        assert {p: p.read_bytes() for p in original_freezes} == original_freezes
        assert objects() == original_objects
        assert history(ws, capsys, "--offline", "--dataset", "unlicensed", "--version", versions["thirteen"],
                       "--symbols", *selected, start=START, end=END, code=2)["status"] == "error"
        header = read_daily_version_header(roots.data, stored["plan"]["versions"][0])
        first_dev = frozen["development"]["start"]
        key = next(part["sha256"] for part in header["partitions"]
                   if part["date"] == first_dev and part["table"] == "daily")
        partition = lake / "daily_parquet" / key[:2] / key
        retained = tmp_path / "temporarily-missing-partition"
        partition.rename(retained)
        try:
            assert subset(name="missing-bars", code=2)["status"] == "error"
            assert subset(code=2)["status"] == "error"
        finally:
            retained.rename(partition)
        # A protected date is never even required for this operation. Remove an
        # otherwise valid held-out reference: registering the same scope is unaffected.
        held = next(part["sha256"] for part in header["partitions"]
                    if part["date"] == END and part["table"] == "daily")
        heldout = lake / "daily_parquet" / held[:2] / held
        heldout.rename(retained)
        try:
            assert subset() == published
        finally:
            retained.rename(heldout)
        assert subset(parent=child, name="nested", symbols=selected[:2], code=2)["status"] == "error"
        # Drop, then corrupt one selected acquisition receipt; neither is a renewable
        # "gap". No transfer and no new name may appear for either request.
        ref = stored["plan"]["field_references"][0]["receipt_id"]
        path = lake / "pack_receipts" / ref[:2] / ref
        old = path.read_bytes()
        path.unlink()
        source_dir = roots.state_path.parent / "etf-datasets"
        names_before = sorted(source_dir.glob("source-*.json"))
        try:
            assert subset(name="broken", code=2)["status"] == "error"
            path.write_bytes(b"{}")
            assert subset(name="broken", code=2)["status"] == "error"
        finally:
            path.write_bytes(old)
        assert sorted(source_dir.glob("source-*.json")) == names_before

    # Resolve the four files through the original named parent's version. The
    # child keeps the exact existing receipt, not another set of member files.
    assert "member_indexes" not in stored
    from prajna_core.data.etf_members import layout

    assert layout(roots.data, child) is None
    expected_files = set()
    for symbol in selected:
        pin = parent["member_indexes"][symbol]
        index = json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes())
        expected_files.add(index["file"] + ".parquet")
    with open_personal_discovery(roots, "four", version_id=frozen["dataset_id"]) as full:
        days = full.metadata["dev_calendar"]
        short = full.for_scoring(days[-2], days[-1])
        for slot in (full, short):
            gold = slot.observations()
            # Exercise the same public projection called by named Discovery. Check
            # both its entire envelope and its physical inputs, not a resolver mock.
            with _member_file_opens(monkeypatch) as opened:
                projection = slot.portfolio_projection()
            assert projection == gold
            assert sorted(opened) == sorted(expected_files)
            facts = projection["observations"]
            assert {row["symbol"] for row in facts} == set(selected)
            assert {row["session"] for row in facts} == set(slot.metadata["warmup"] + slot.metadata["dev_calendar"])
        assert short.metadata["warmup"] == days[-4:-2]
        assert short.metadata["dev_calendar"] == days[-2:]
    with no_payload(monkeypatch):
        from prajna_core import discovery

        assert discovery.main(["etf", "--workspace", str(ws), "preview", "--dataset", "four", "--dataset-version",
                               frozen["dataset_id"], "--strategy", "four_window", "--template", "fixed",
                               "--score-start", days[-2], "--score-end", days[-1]]) == 0
        preview = json.loads(capsys.readouterr().out)
        assert preview["warmup"] == days[-4:-2] and preview["development"] == days[-2:]
        assert preview["scoring_window"] == {"start": days[-2], "end": days[-1], "initial_state": "initial_cash_no_positions"}
        data_report(ws, capsys, "etf-dataset", "--name", "thirteen", "--withdraw-source")
        assert subset(name="after-withdrawal", code=2)["status"] == "error"
        assert sorted(source_dir.glob("source-*.json")) == names_before
        assert len(transfers) == 13
