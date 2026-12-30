"""Actual synthetic datasets for the saved-result chooser and exact handoff."""
import json
import os
import shutil
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from cli_helpers import data_report
from test_v2_etf_field_evidence import FUNDS
from test_v2_native_etf_cycle_plan import synthetic_release
from test_v2_native_etf_cycles import cycle_args
from test_v2_native_etf_factor import strategy

from prajna_core.factor import etf_multi_board, etf_multi_study
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_two_independent_dataset_choices(tmp_path, capsys, factor):
    strategy(tmp_path)
    strategies = tmp_path / "PrajnaStrategies"
    strategies.chmod(0o700)
    second = strategies / "demo_other"
    shutil.copytree(strategies / "demo_template", second)
    manifest = second / "manifest.yaml"
    manifest.write_text(yaml.safe_dump({**yaml.safe_load(manifest.read_text()), "strategy_id": "demo_other"}))
    definition = factor("resolve", "--scope", "builtin", "--factor", "etf_momentum")["definition"]
    registered = factor("register", "--factor", "etf_ux_means", "--definition",
                        json.dumps({**definition, "formula": "rolling_mean(etf_close, 5) / rolling_mean(etf_close, days) - 1",
                                    "display_name": "Two means"}))
    expiry = "2099-12-31T00:00:00+08:00"

    def scenario(start, days, name, parameters, symbols):
        dates = [start + timedelta(days=i) for i in range(days)]
        sessions = [d.isoformat() for d in dates if d.weekday() < 5]
        closes = {(symbol, day): f"{8.75 + (j % 10) * .12:.2f}"
                  for symbol in FUNDS for j, day in enumerate(sessions)}
        release, _ = synthetic_release(tmp_path, capsys, dates=dates, evidence_sessions=len(sessions),
                                       revision_tag=name, anchor_delay=0, closes=closes)

        def data(*cmd):
            return data_report(tmp_path, capsys, *cmd)

        def selection(first, last):
            return ("--symbols", *FUNDS, "--fields", "etf_close", "suspended",
                    "--start", first, "--end", last, "--as-of", dates[-1].isoformat() + "T15:31:00+08:00")

        def grant(first, last):
            return data("authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
                        "--research-purpose", "historical_discovery", "--allow-l3",
                        *selection(first, last), "--expires-at", expiry)["grant_id"]

        prior = grant(sessions[0], sessions[-1])
        build = data("build-daily", "--research-grant", prior, "--cycle-reference",
                     *selection(sessions[0], sessions[-1]))
        cycle = data(*cycle_args(build["build_id"], prior, name=name, warmup=0))
        dev = cycle["development"]
        current = grant(dev[0], dev[-1])
        reports = []
        for lookback in parameters:
            study = factor("start", "--scope", "workspace", "--factor", "etf_ux_means", "--parameters",
                           json.dumps({"days": lookback}))
            bound = factor("authorize-etf-multi-fit", "--study", study["study_id"], "--name", name,
                           "--cycle", cycle["cycle_id"], "--research-grant", current, "--expires-at", expiry,
                           "--symbols", *symbols, "--score-start", dev[20], "--score-end", dev[-1])
            reports.append(factor("study-etf-multi", "--study", study["study_id"], "--name", name,
                                  "--cycle", cycle["cycle_id"], "--grant", bound["grant_id"]))
        return {"reports": reports, "cycle": cycle, "prior": prior, "current": current}

    first = scenario(date(2024, 4, 1), 65, "source_a", (10, 20), ("513300", "518880"))
    second = scenario(date(2024, 8, 1), 65, "source_b", (20,), ("511260", "518880"))
    roots = resolve_workspace(tmp_path)
    groups = etf_multi_board.dataset_groups(etf_multi_study.list_reports(roots))
    assert len(groups) == 2 and {len(g["receipts"]) for g in groups.values()} == {1, 2}
    assert first["reports"][0]["factor_version"] == second["reports"][0]["factor_version"]
    assert first["reports"][0]["version_id"] != second["reports"][0]["version_id"]
    assert first["reports"][0]["frozen_id"] != second["reports"][0]["frozen_id"]
    assert first["reports"][0]["build_id"] != second["reports"][0]["build_id"]
    assert first["reports"][0]["selection"]["symbols"] != second["reports"][0]["selection"]["symbols"]
    assert all(r["schema"] == "etf-multi-report-v1" for g in (first, second) for r in g["reports"])
    chooser = etf_multi_board.dataset_chooser(groups)
    assert "source_a" in chooser and "source_b" in chooser
    if target := os.environ.get("PRAJNA_UX_EVIDENCE"):
        path = Path(target)
        path.mkdir(parents=True, exist_ok=True)
        (path / "ux-fixture.json").write_text(json.dumps({"workspace": str(tmp_path), "first": first,
             "second": second, "definition": registered, "expiry": expiry}, sort_keys=True))


def test_active_scope_rejects_distinct_builds_even_with_same_frozen_id(monkeypatch):
    from argparse import Namespace
    from contextlib import nullcontext

    from prajna_core.data import etf_development as operator

    selection = {"symbols": ["513300"], "start": "2024-01-02", "end": "2024-01-04",
                 "as_of": "2024-01-05", "fields": ["etf_close", "suspended"]}
    grant = {"selection": selection, "data_kind": "synthetic", "workspace_ref": "owner",
             "version_id": "v", "issued_at": "2024-01-01", "purpose": "historical_discovery", "allow_l3": True}
    records = [{"scope": operator.NATIVE_CYCLE, "data_kind": "synthetic",
                "authorization": {"workspace_ref": "owner", "grant_id": key,
                                  "version_id": "v", "selection": selection, "build_id": build,
                                  "purpose": "historical_discovery", "allow_l3": True},
                "name": name, "cycle_id": name, "validation": ["2024-01-05"], "frozen_id": "f", "dev_snapshot_id": snapshot,
                "warmup": ["2024-01-02"], "development": ["2024-01-03", "2024-01-04"]}
               for key, build, snapshot, name in (("oldA", "buildA", "snapA", "source_a"),
                                                    ("oldB", "buildB", "snapB", "source_b"))]
    args = dict(name=None, symbols=["513300"], start="2024-01-03", end="2024-01-04",
                data_kind="synthetic", fields={"etf_close", "suspended"})
    monkeypatch.setattr(operator, "discovery_grants", lambda *_, **kw: ["now"])
    monkeypatch.setattr(operator, "permitted", lambda *_, **kw: grant)
    monkeypatch.setattr(operator, "market_lake", lambda *_: None)
    monkeypatch.setattr(operator.legacy_v1, "writer_lock", lambda *_: nullcontext())
    monkeypatch.setattr(operator, "shared_native_cycle_records", lambda *_: records)
    revoked = set()

    def original_scope(roots, key, owner, current):
        if key in revoked:
            raise operator.ResearchBuildError("revoked")
        return {"expires_at": "2023-01-01"}

    monkeypatch.setattr(operator, "prior_development_grant", original_scope, raising=False)
    monkeypatch.setattr(operator, "research_grant_lock", lambda *_: nullcontext(), raising=False)
    with pytest.raises(ValueError, match="Multiple authorized frozen datasets fit"):
        operator.select_development_scope(Namespace(data=None), **args)
    only = operator.select_development_scope(Namespace(data=None), **{**args, "name": "source_a"})
    assert only[1]["name"] == "source_a"
    assert set(only[1]) == {"name", "cycle_id", "version_id", "direct", "frozen_id", "dev_snapshot_id"}
    revoked.add("oldB")
    assert operator.select_development_scope(Namespace(data=None), **args) == only
    revoked.clear()
    records[1]["authorization"]["build_id"] = "buildA"
    records[1]["dev_snapshot_id"] = "snapA"
    assert operator.select_development_scope(Namespace(data=None), **args)[1]["name"] == "source_b"


def test_free_exploration_survives_board_display_without_changing_old_reports():
    from prajna_core.factor import etf_multi_board as board

    old = {"data_kind": "synthetic", "receipt_id": "test", "selection": {"symbols": ["A"],
           "start": "2024-01-02", "end": "2024-01-04"}}
    new = {**old, "in_sample": True}
    comparison = {"reports": ["test"], "results": {}, "in_sample": True}
    assert "样本内" not in board.render_reports([old])
    html = board.render_reports([new], [comparison])
    assert "自由探索 · 样本内" in html and html.count('"in_sample": true') == 2
    assert "样本内" in board.dataset_chooser(board.dataset_groups([new]))
