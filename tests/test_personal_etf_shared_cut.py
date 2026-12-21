"""Two named baskets keep one protected calendar; every input and transfer is invented."""

import json

import pytest
from cli_helpers import data_report, module_cli, offline_env
from test_v2_etf_basket_continuity import LATE, START, THIRTEEN, invented_basket_history
from test_v2_etf_builds import no_payload
from test_v2_etf_history import history
from test_v2_etf_history import transfers as transfers
from test_v2_etf_research_bridge import DENIED_ACCESS_AUDIT
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core.data.etf_personal_dataset import open_personal_discovery
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

CUT = "2026-11-20"
FIRST_HELD = "2026-11-23"
END = "2026-11-25"
BASKETS = {"twelve": THIRTEEN[:-1], "thirteen": THIRTEEN}
EXPECTED = {"twelve": (START, "2026-11-04", 13), "thirteen": (LATE, "2026-11-16", 5)}


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.parametrize("order", [("twelve", "thirteen"), ("thirteen", "twelve")],
                         ids=["expand", "shrink"])
def test_named_baskets_share_cut_without_sharing_scopes(
    tmp_path, capsys, monkeypatch, transfers, platform, order,
):
    ws = tmp_path / "workspace"
    assert initialize(ws, platform).returncode == 0
    invented_basket_history(transfers)
    versions = {}
    for name in ("thirteen", "twelve"):
        args = ("--execute", "--personal-research", "--dataset", name, "--symbols", *BASKETS[name])
        record = history(ws, capsys, *args, start=START, end=END)
        if name == "twelve":
            assert record["requests"] == 0
        replay = history(ws, capsys, *args, start=START, end=END)
        assert replay["requests"] == 0 and replay["dataset_source"] == record["dataset_source"]
        versions[name] = record["etf_handoff_version"]
    assert len(transfers) == 13 and versions["twelve"] != versions["thirteen"]

    def cut(name, end=CUT, confirm=None, code=0):
        confirm_args = () if confirm is None else ("--confirm", confirm)
        return data_report(ws, capsys, "etf-dataset", "--name", name, "--source-version", versions[name],
                           "--warmup", "2", "--discovery-end", end, *confirm_args, code=code)

    plans, records, metadata = {}, {}, {}
    with no_payload(monkeypatch):
        for name in order:
            plans[name] = cut(name)
            warm_start, score_start, count = EXPECTED[name]
            assert plans[name]["warmup"] == {"start": warm_start, "sessions": 2}
            assert plans[name]["development"] == {"start": score_start, "end": CUT, "sessions": count}
        for name in order:
            if records:
                # A new name cannot create an alternate study cut, even *before*
                # its own dataset is frozen. Both shrinking and expanding are refused.
                for other_cut in ("2026-11-19", FIRST_HELD):
                    assert cut(name, end=other_cut, code=2)["status"] == "error"
                data_report(ws, capsys, "etf-dataset", "--name", name, "--warmup", "2",
                            "--discovery-percent", "70", code=2)
                assert cut(name, confirm=plans[name]["preview_id"], code=2)["status"] == "error"
            # A fresh preview is permitted even when the other basket has since been confirmed.
            current = cut(name)
            assert current["dataset_id"] == plans[name]["dataset_id"]
            frozen = cut(name, confirm=current["preview_id"])
            assert frozen["status"] == "recorded"
            assert cut(name, confirm=current["preview_id"]) == frozen
            records[name] = frozen
        for name in order:
            assert cut(name, end=FIRST_HELD, code=2)["status"] == "error"
            assert cut(name) == records[name]
            with open_personal_discovery(resolve_workspace(ws), name,
                                         version_id=records[name]["dataset_id"]) as view:
                meta = view.metadata
                assert meta["source_version_id"] == versions[name]
                assert meta["selection"]["symbols"] == sorted(BASKETS[name])
                assert meta["dev_calendar"][0] == EXPECTED[name][1] and meta["dev_calendar"][-1] == CUT
                with pytest.raises(ValueError):
                    view.observations(start=FIRST_HELD, end=FIRST_HELD)
                metadata[name] = meta
    # Shared cut does not authorize the older basket's extra sessions for the newer one.
    from prajna_core import discovery

    with no_payload(monkeypatch):
        for name, status in (("twelve", 0), ("thirteen", 2)):
            assert discovery.main(["etf", "--workspace", str(ws), "preview", "--dataset", name,
                                   "--strategy", "subwindow", "--template", "fixed", "--score-start", EXPECTED["twelve"][1],
                                   "--score-end", "2026-11-06"]) == status
            assert json.loads(capsys.readouterr().out)["status"] == ("planned" if status == 0 else "blocked")
    first, second = (metadata[name] for name in order)
    assert first["origin_cycle"] == second["origin_cycle"]
    assert first["dataset_id"] != second["dataset_id"] and first["build_id"] != second["build_id"]

    # Cross-basket authorization is scoped: both handles expire together.
    from prajna_core.data.etf_personal_dataset import DatasetIntakeError, open_personal_discoveries

    with no_payload(monkeypatch):
        with open_personal_discoveries(resolve_workspace(ws), list(order)) as views:
            assert {name: view.metadata["dataset_id"] for name, view in views.items()} == {
                name: record["dataset_id"] for name, record in records.items()
            }
            assert {view.metadata["origin_cycle"] for view in views.values()} == {first["origin_cycle"]}
            for view in views.values():
                view.checkpoint()
        for view in views.values():
            with pytest.raises(DatasetIntakeError, match="no longer open"):
                view.checkpoint()

    # Reopen from fresh processes: even a caught payload read aborts the process, rather
    # than allowing a normal CLI response to conceal a held-out quote read.
    audit = tmp_path / "audit"
    audit.mkdir()
    env = offline_env(audit)
    with (audit / "sitecustomize.py").open("a", encoding="utf-8") as hook:
        hook.write(DENIED_ACCESS_AUDIT)
    env["PRAJNA_TEST_DENIAL_LAKE"] = str((ws / "PrajnaData/market_data").resolve())

    def reopen(name):
        return module_cli("prajna_core.discovery", "etf", "--workspace", ws, "resume",
                          "--dataset", name, "--dataset-version", records[name]["dataset_id"],
                          cwd=ws, env=env)

    for name in order:
        result = reopen(name)
        assert result.returncode == 0, result.stderr or result.stdout
        restored = json.loads(result.stdout)
        assert restored["history_status"] == "no_recorded_trials" and restored["runs"] == []

    # A partial synthetic restore must fail closed for every member until the
    # exact original pin is restored. No new freeze is created as a fallback.
    latest = metadata[order[-1]]["cycle_id"]
    pin = ws / "PrajnaData/market_data/daily_cycles/native-etf" / f"personal-{latest}.pin"
    missing = pin.with_suffix(".fixture-retained")
    pin.rename(missing)
    try:
        for name in order:
            denied = reopen(name)
            assert denied.returncode == 2 and json.loads(denied.stdout)["status"] == "blocked"
    finally:
        missing.rename(pin)

    # A common cut must never substitute for access to the original archives.
    with no_payload(monkeypatch):
        withdrawn = data_report(ws, capsys, "etf-dataset", "--name", order[0], "--withdraw-source")
    assert withdrawn["status"] == "completed"
    for name in order:
        denied = reopen(name)
        assert denied.returncode == 2, denied.stdout or denied.stderr
        assert json.loads(denied.stdout)["status"] == "blocked"
