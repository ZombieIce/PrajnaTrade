"""Full-archive maintenance uses only invented inputs. No research grant is added."""

import json

import pytest
from cli_helpers import data_report
from test_personal_etf_shared_cut import CUT, END
from test_v2_etf_basket_continuity import START, invented_basket_history
from test_v2_etf_history import history, legacy_daily
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core.data import etf_handoff, etf_members
from prajna_core.data.etf_personal_dataset import open_personal_discovery
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_exact_originals_reuse_complete_members(tmp_path, capsys, transfers, platform, monkeypatch):
    ws = tmp_path / "ws"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    lake = roots.data / "market_data"
    invented_basket_history(transfers)
    names = {"wide": ["511260", "513300", "518880"], "narrow": ["511260", "518880"]}
    versions, before = {}, {}

    def intake(name, *mode, code=0):
        return history(ws, capsys, *mode, "--dataset", name, "--personal-research", "--symbols",
                       *names[name], start=START, end=END, code=code)

    def legacy_receipt(root, report):
        report.pop("member_indexes", None)
        return archive(root, report)

    archive = etf_handoff.archive_pack_receipt
    with monkeypatch.context() as old:
        legacy_daily(old)
        old.setattr(etf_members, "publish", lambda *a, **kw: {})
        old.setattr(etf_handoff, "archive_pack_receipt", legacy_receipt)
        for name in names:
            versions[name] = intake(name, "--execute")["etf_handoff_version"]

    for name in names:
        args = ("etf-dataset", "--name", name, "--warmup", "2", "--discovery-end", CUT)
        plan = data_report(ws, capsys, *args)
        data_report(ws, capsys, *args, "--confirm", plan["preview_id"])
        with open_personal_discovery(roots, name) as view:
            assert view.portfolio_layout() == "daily_partitions"
            before[name] = view.portfolio_projection()

    def organize(name, *, version=None, code=0):
        return intake(name, "--offline", "--organize-source", "--version", version or versions[name], code=code)

    assert not list((lake / "etf_members").glob("*/*"))
    archive_object = etf_members._archive

    def interrupt(root, key, raw):
        if key.startswith("etf_layout_links/"):
            raise OSError("interrupted before switch")
        archive_object(root, key, raw)

    with monkeypatch.context() as failed:
        failed.setattr(etf_members, "_archive", interrupt)
        organize("wide", code=2)
    assert etf_members.layout(roots.data, versions["wide"]) is None
    staged = {p: p.stat().st_mtime_ns for p in (lake / "etf_members").glob("*/*")}
    assert len(staged) == 3
    result = organize("wide")
    assert all(p.stat().st_mtime_ns == recorded for p, recorded in staged.items())
    assert result["requests"] == 0 and result["etf_handoff_version"] == versions["wide"]
    pins = etf_members.layout(roots.data, versions["wide"])
    assert set(pins) == set(names["wide"])
    for pin in pins.values():
        index = json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes())
        assert max(index["locations"]) == END
    stamps = {p: p.stat().st_mtime_ns for group in ("etf_members", "etf_indexes")
              for p in (lake / group).glob("*/*")}
    monkeypatch.setattr(etf_members, "_encode", lambda *_a, **_kw: pytest.fail("duplicate encoding"))
    assert organize("narrow", version=versions["wide"], code=2)["status"] == "error"
    assert etf_members.layout(roots.data, versions["narrow"]) is None
    for name in names:
        assert organize(name)["etf_handoff_version"] == versions[name]
        assert etf_members.layout(roots.data, versions[name]) == {s: pins[s] for s in names[name]}
        with open_personal_discovery(roots, name) as view:
            assert view.portfolio_layout() == "member_file"
            assert view.portfolio_projection() == before[name]
    assert stamps == {p: p.stat().st_mtime_ns for group in ("etf_members", "etf_indexes")
                      for p in (lake / group).glob("*/*")}
    assert len(transfers) == 3
    from prajna_core.data import market_versions

    def no_partition(*args, **kw):
        pytest.fail("legacy body read after archive migration")

    with monkeypatch.context() as scoped:
        scoped.setattr(market_versions, "_partition_rows", no_partition)
        with open_personal_discovery(roots, "wide") as view:
            assert view.observations() == before["wide"]
        from prajna_core.data.etf_personal_dataset import (
            open_personal_validation_reference,
            read_personal_validation_projection,
        )
        from prajna_core.governance import named_authority_reader

        with open_personal_validation_reference(roots, "wide", version_id=result["dataset_id"]) as (ref, check):
            check()
        binding = dict(reference=ref, warmup=ref["development"][-2:], validation=ref["validation"],
                       candidate_digest="1" * 64, authorization_id="sample", operator="example",
                       mode="personal_validation", data_kind=ref["data_kind"])
        scoped.setattr(named_authority_reader, "reserved_named_binding", lambda *args: binding)
        with read_personal_validation_projection(roots, object()) as (projection, check):
            check()
            assert projection["dev_calendar"] == ref["validation"]
            assert {r["session"] for r in projection["observations"]} == set(binding["warmup"] + ref["validation"])
    key = versions["wide"]
    link = lake / "etf_layout_links" / key[:2] / key
    target = link.read_bytes()
    link.rename(tmp_path / "lost-link")
    with pytest.raises(ValueError, match="committed"):
        with open_personal_discovery(roots, "wide") as view:
            view.portfolio_projection()
    assert organize("wide") == result and link.read_bytes() == target
    link.write_bytes(b"0" * 64)
    organize("wide", code=2)
    assert link.read_bytes() == b"0" * 64
