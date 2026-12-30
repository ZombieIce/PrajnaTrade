"""Named-dataset comparison adapter. All receipts and view doubles here are synthetic."""
import argparse
from contextlib import contextmanager
from copy import deepcopy

import pytest
from test_v2_etf_cross_basket import DAYS, receipt
from test_workspace_setup import platform as platform

from prajna_core.data import etf_personal_dataset, etf_research, etf_research_reports


def arguments(*args):
    parser = argparse.ArgumentParser()
    etf_research.register(parser.add_subparsers(), "store")
    return parser.parse_args(("etf", "compare", *args))


def test_cross_basket_address_space_is_explicit():
    args = arguments("--dataset-run", "长期 十二只/monthly", "--dataset-run", "十三只/monthly")
    assert args.dataset_run == ["长期 十二只/monthly", "十三只/monthly"]
    with pytest.raises(SystemExit):
        arguments("--dataset-run", "a/run", "--study-run", "b/run")


@pytest.fixture
def operator(monkeypatch, tmp_path, isolated_market_roots):
    class View:
        def __init__(self, code, days, origin="o" * 64):
            self.metadata = {
                **{key: code + key for key in ("dataset_id", "cycle_id", "frozen_id", "version_id", "build_id",
                    "dev_snapshot_id")},
                "name": "study_" + code, "dataset_name": code, "origin_cycle": origin,
                "data_kind": "synthetic", "dev_calendar": tuple(days), "warmup": ("2023-12-29",),
                "selection": {"symbols": [code]},
            }
            self.live, self.evidence_calls = False, 0

        def checkpoint(self):
            assert self.live, "restore and delivery may only see currently authorized views"

        def evidence(self, **selection):
            self.checkpoint()
            assert selection["start"] == "2023-12-29" and selection["end"] == DAYS[-1]
            self.evidence_calls += 1
            return {"evidence_id": "evidence_" + self.metadata["dataset_id"]}

    views = {s: View(s, d) for s, d in (("twelve", DAYS), ("thirteen", DAYS[1:]))}
    rows = {}
    for name, view in views.items():
        meta, levels = view.metadata, ([140, 130, 136, 144, 154] if name == "twelve" else [100, 103, 106, 110])
        days = list(meta["dev_calendar"])
        row = receipt(meta["cycle_id"], meta["selection"]["symbols"], days, levels)
        row.update({k: meta[k] for k in ("dataset_id", "cycle_id", "version_id", "build_id", "frozen_id",
                                          "dev_snapshot_id")})
        row.update(dataset=name, parameters={"frequency": "monthly"}, warmup=list(meta["warmup"]), frozen_warmup=list(meta["warmup"]),
                   development=days, frozen_development=days)
        rows[name] = row

    @contextmanager
    def opened(roots, names):
        assert not any(v.live for v in views.values())
        assert set(names) == set(views) and len(names) == 2
        for v in views.values():
            v.live = True
        try:
            yield views
        finally:
            for v in views.values():
                v.live = False

    pending = []
    def path(roots, cycle, run, *, dataset_id, frozen_id, snapshot):
        owner, = [v for v in views.values() if v.metadata["cycle_id"] == cycle]
        owner.checkpoint()
        meta = owner.metadata
        assert (dataset_id, frozen_id, snapshot) == (meta["dataset_id"], meta["frozen_id"], meta["dev_snapshot_id"])
        return meta["dataset_name"], run

    def restore(location, binding, checkpoint):
        name, run = location
        checkpoint()
        assert all(v.live for v in views.values())
        assert binding["evidence_id"] == "evidence_" + views[name].metadata["dataset_id"]
        pending.append(location)
        return {**deepcopy(rows[name]), "run_name": run}

    monkeypatch.setattr(etf_personal_dataset, "open_personal_discoveries", opened, raising=False)
    monkeypatch.setattr(etf_research_reports, "personal_trial_path", path)
    monkeypatch.setattr(etf_research_reports, "restore", restore)
    monkeypatch.delenv("PRAJNA_DATA_BACKEND", raising=False)
    monkeypatch.setenv("PRAJNA_WORKSPACE_DIR", str(tmp_path))
    return views, rows, pending


def test_independent_root_never_opens_legacy_baskets(operator, tmp_path, capsys):
    views, _, _ = operator
    roots = etf_research.resolve_workspace(tmp_path)
    (roots.state_path.parent / "price-windows").mkdir(parents=True)
    pairs = ("--dataset-run", "twelve/monthly", "--dataset-run", "thirteen/monthly")
    assert etf_research.dispatch(arguments(*pairs)) == 2
    assert 'blocked' in capsys.readouterr().out
    assert not any(v.evidence_calls for v in views.values())


def test_compare_named_receipts_by_common_nav_not_full_returns(operator, capsys):
    import json
    views, _, pending = operator
    pairs = ("--dataset-run", "twelve/month", "--dataset-run", "thirteen/month", "--dataset-run", "thirteen/quarter")
    assert etf_research.dispatch(arguments(*pairs)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["scored_calendar"] == DAYS[1:] and result["common_window"]["sessions"] == 4
    assert [r["dataset_name"] for r in result["trials"]] == ["twelve", "thirteen", "thirteen"]
    assert result["trials"][0]["candidate"]["return"] == pytest.approx(154 / 140 - 1)
    assert result["trials"][1]["candidate"]["return"] == pytest.approx(110 / 100 - 1)
    assert result["rebalance_frequency"] == "monthly"
    assert result["window_accounting"] == "carry_forward_saved_nav_no_reset"
    assert result["trials"][0]["recorded_window"]["score_sessions"] == 5
    assert len(pending) == 3 and all(not v.live and v.evidence_calls == 1 for v in views.values())
    assert etf_research.dispatch(arguments(*pairs, "--format", "html")) == 0
    html = capsys.readouterr().out
    assert "twelve" in html and "thirteen" in html and "Common-window return" in html
    assert "Candidate rebalance frequency: monthly" in html
    assert "not reset" in html and "not for publication" in html and "<script" not in html


@pytest.mark.parametrize("params", [{"frequency": "weekly"}, {"frequency": "quarterly"}, {},
                                     {"frequency": ""}, {"frequency": None}, None])
def test_mixed_or_unverifiable_effective_schedule_blocks_even_if_trial_names_match(operator, capsys, params):
    import json
    _, rows, _ = operator
    rows["thirteen"]["parameters"] = params
    assert etf_research.dispatch(arguments("--dataset-run", "twelve/monthly", "--dataset-run",
                                           "thirteen/monthly", "--format", "html")) == 2
    out = capsys.readouterr().out
    assert json.loads(out)["status"] == "blocked" and "<html" not in out


def test_canonical_pairs_are_deduplicated_before_open(operator, capsys):
    views, _, _ = operator
    with_duplicate = arguments("--dataset-run", " Cafe\u0301 /x", "--dataset-run", "Café/x",
                               "--dataset-run", "other/y")
    assert etf_research.dispatch(with_duplicate) == 2 and "distinct" in capsys.readouterr().out
    assert not any(v.evidence_calls for v in views.values())


@pytest.mark.parametrize("fault", ["origin", "cost", "frozen_id", "dataset", "score", "source_unavailable"])
def test_refusal_never_prints_a_partial_report(operator, capsys, fault, monkeypatch):
    import json
    views, rows, _ = operator
    meta, row = views["thirteen"].metadata, rows["thirteen"]
    if fault == "origin":
        meta["origin_cycle"] = "x" * 64
    elif fault == "cost":
        row["options"]["slippage_bps"] = 150
    elif fault == "score":
        row["dev_calendar"] = row["dev_calendar"][:-1]
    elif fault == "source_unavailable":
        def withdrawn():
            raise ValueError("Do not expose private path from a revoked source")
        monkeypatch.setattr(views["thirteen"], "checkpoint", withdrawn)
    else:
        row[fault] = "unrelated"
    result = etf_research.dispatch(arguments("--dataset-run", "twelve/m", "--dataset-run", "thirteen/m",
                                            "--format", "html"))
    output = capsys.readouterr().out
    assert result == 2 and json.loads(output)["status"] == "blocked"
    assert "<html" not in output and "private path" not in output


@pytest.mark.parametrize("extra", [
    ("--dataset", "twelve"), ("--dataset-version", "bad"), ("--name", "a"), ("--research-grant", "a"),
    ("--cycle", "a"), ("--symbols", "511260"), ("--robustness",),
])
def test_mixed_authority_rejected_before_open(operator, capsys, extra):
    views, _, _ = operator
    assert etf_research.dispatch(arguments("--dataset-run", "twelve/m", "--dataset-run", "thirteen/m", *extra)) == 2
    assert not any(v.evidence_calls for v in views.values())


# An actual shared-boundary registration + sealed receipt store, with invented
# NAVs. This is a fresh-process report test, not a native strategy replay.
@pytest.mark.usefixtures("isolated_market_roots")
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_new_process_compares_sealed_synthetic_reports_without_opening_market_data(tmp_path, capsys, platform):
    import json

    from cli_helpers import data_report, module_cli, offline_env
    from test_v2_etf_research_bridge import DENIED_ACCESS_AUDIT
    from test_workspace_setup import initialize

    from prajna_core.contracts.schema import digest
    from prajna_core.data.etf_personal_comparison import personal_view_inputs
    from prajna_core.data.etf_personal_dataset import open_personal_discovery
    from prajna_core.data.etf_personal_fixture import FIXTURE_NAME
    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path / "workspace"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    names = ("Café", "篮子乙")
    # Use two names for the same bundled synthetic payload. Different-basket
    # membership, different starts and pairwise alignment are covered separately.
    for name in names:
        assert data_report(ws, capsys, "etf-dataset", "--name", name, "--fixture", FIXTURE_NAME)["requests"] == 0
    for name in names:
        args = ("etf-dataset", "--name", name, "--warmup", "4", "--discovery-end", "2024-03-01")
        preview = data_report(ws, capsys, *args)
        assert data_report(ws, capsys, *args, "--confirm", preview["preview_id"])["status"] == "recorded"
        with open_personal_discovery(roots, name) as view:
            meta, selection, binding = personal_view_inputs(view)
            days = meta["dev_calendar"]
            assert meta["data_kind"] == "synthetic"
            row = receipt(meta["cycle_id"], selection["symbols"], days, [100 + i for i in range(len(days))])
            row.update({k: meta[k] for k in ("dataset_id", "cycle_id", "version_id", "frozen_id", "build_id",
                                              "dev_snapshot_id", "warmup")})
            row.update(dataset=name, frozen_warmup=meta["warmup"], frozen_development=days, development=days,
                       strategy_id="invented", label="sealed-fixture", parameters={"frequency": "monthly"}, research_identity=digest(name))
            for role in ("candidate", "benchmark", "buy_hold"):
                row[role].update(fills=[], order_attempts=[])
            path = etf_research_reports.personal_trial_path(roots, meta["cycle_id"], row["run_name"], **{
                k: binding[k] for k in ("dataset_id", "frozen_id", "snapshot")
            })
            etf_research_reports.save(path, row, binding, view.checkpoint)

    audit = tmp_path / "report-audit"
    audit.mkdir()
    env = offline_env(audit)
    with (audit / "sitecustomize.py").open("a", encoding="utf-8") as file:
        file.write(DENIED_ACCESS_AUDIT)
    env["PRAJNA_TEST_DENIAL_LAKE"] = str((ws / "PrajnaData/market_data").resolve())
    command = ("etf", "--workspace", ws, "compare", "--dataset-run", " Cafe\u0301 /trial",
               "--dataset-run", names[1] + "/trial")
    def compare(*options):
        return module_cli("prajna_core.discovery", *command, *options, env=env, cwd=ws)
    result = compare("--format", "html")
    assert result.returncode == 0, result.stdout or result.stderr
    assert all(name in result.stdout for name in names) and "synthetic Development" in result.stdout
    assert "2024-03-04" not in result.stdout and "Common-window return" in result.stdout
    assert data_report(ws, capsys, "etf-dataset", "--name", names[1], "--withdraw-source")["status"] == "completed"
    blocked = compare("--format", "html")
    assert blocked.returncode == 2 and json.loads(blocked.stdout)["status"] == "blocked"
    assert "<html" not in blocked.stdout
