"""Opt-in, synthetic-only installed CLI diagnostic. See external_etf_blend/README.md."""

import json
from datetime import date, timedelta

import pytest
from test_v2_etf_external_strategy import THREE, assert_mix, external, synthetic_prices
from test_v2_etf_research_bridge import operator  # noqa: F401 - installed CLI
from test_v2_etf_grant_upgrade import upgrade
from test_v2_observed_discovery import MACOS
from test_workspace_setup import initialize, platform, publish_skills  # noqa: F401


@pytest.fixture
def synthetic_grant(tmp_path, capsys, isolated_market_roots, platform):  # noqa: F811
    from cli_helpers import data_report
    from test_v2_native_etf_cycle_plan import synthetic_release

    assert initialize(tmp_path, platform).returncode == 0
    external(tmp_path / "PrajnaStrategies", THREE, 6)
    dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(20)]
    days = [d.isoformat() for d in dates if d.weekday() < 5]
    fields = ("etf_close", "etf_open", "suspended")
    overrides = {(s, d, f): {"kind": "exact", "lower": "09:30:00", "upper": "09:30:00",
                             "effective_at": d + "T09:30:00+08:00"}
                 for s in THREE for d in days for f in ("etf_open", "suspended")}
    release, _ = synthetic_release(
        tmp_path, capsys, dates=dates, fields=fields, evidence_sessions=len(days), anchor_delay=0,
        claim_overrides=overrides, closes=synthetic_prices(THREE, days),
    )
    scope = ("--symbols", *THREE, "--fields", *fields, "--start", days[0], "--end", days[-1],
             "--as-of", f"{days[-1]}T15:31:00+08:00")
    grant = data_report(
        tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
        "--research-purpose", "historical_discovery", "--expires-at", "2099-01-01T00:00:00+08:00",
        "--allow-l3", *map(str, scope),
    )["grant_id"]

    return grant


def test_prepare_disposable_synthetic_study(tmp_path, synthetic_grant, operator):  # noqa: F811
    # No strategy is run. Use only this temporary synthetic workspace for
    # the manual CLI sequence in the README. Never reuse pytest's basetemp.
    result = operator("prepare", "--strategy", "external_mix")
    assert result["status"] == "ready"
    print("Synthetic study workspace (run only here):", tmp_path.resolve())
    print("Synthetic dependency lock:", result["environment_lock"])


@pytest.mark.isolation
@pytest.mark.parametrize("prepared", [False, True], ids=["cold", "prepared"])
@MACOS
def test_installed_external_python_preview_run_and_restore(  # noqa: F811
        tmp_path, synthetic_grant, operator, platform, prepared, capsys):
    from cli_helpers import data_report

    if prepared:
        ready = data_report(tmp_path, capsys, "prepare", "--strategy", "external_mix")
        assert ready["status"] == "ready"
    grant = synthetic_grant
    # Opt-in manual reproduction may run on a busy Mac. CI/default CLI
    # timeouts and production worker limits are not changed.
    deadline = 180 if prepared else 60

    def invoke(verb, *args):
        return operator("etf", verb, "--name", "custom", "--research-grant", grant,
                        *args, program="prajna-discovery", timeout_seconds=deadline)

    args = ("--strategy", "external_mix", "--warmup", "6")
    plan = invoke("preview", *args)
    report = invoke("run", *args, "--preview-id", plan["preview_id"], "--run", "mixed")
    assert report["data_kind"] == "synthetic"
    assert report["parameters"] == {"window": 6, "frequency": "monthly"}
    assert_mix(report, 6)
    assert not report["benchmark_includes_cash"]
    controls = report["benchmark"]["signals"][0]["weights"]
    assert {s: controls[s] for s in THREE} == pytest.approx(dict.fromkeys(THREE, 1 / 3))

    upgrade(tmp_path, publish_skills(platform, "prajna-validation", "prajna-shadow"))
    active = tmp_path / ".prajna/workspace.json"
    state = json.loads(active.read_bytes())
    del state["previous_state_sha256"]
    active.write_text(json.dumps(state))

    def continued(verb, *values, code=0):
        return operator("etf", verb, "--symbols", *THREE, *values, program="prajna-discovery", code=code,
                        timeout_seconds=deadline)

    parameters = ("--parameters", '{"window":6,"frequency":"quarterly"}')
    assert continued("resume", "--run", "mixed") == report
    new = continued("preview", *args, *parameters)
    assert new["development"] == plan["development"]
    assert new["validation_overlap_status"] == "unknown"
    rerun = continued("run", *args, *parameters, "--preview-id", new["preview_id"], "--run", "quarterly")
    assert_mix(rerun, 6)
    assert [row["run_name"] for row in continued("compare", "--run", "mixed", "quarterly")["trials"]] == [
        "mixed", "quarterly",
    ]
    assert rerun["cycle_id"] == report["cycle_id"]

    from prajna_core.data.etf_prepare import prepare_etf_discovery
    from prajna_core.workspace.roots import resolve_workspace

    authority = json.loads((tmp_path / ".prajna/etf-research" / grant).read_bytes())["grant"]
    scope = authority["selection"]
    independent = data_report(
        tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", authority["version_id"],
        "--research-purpose", "historical_discovery", "--expires-at", "2099-01-01T00:00:00+00:00",
        "--allow-l3", "--symbols", *THREE, "--fields", *scope["fields"],
        "--start", scope["start"], "--end", scope["end"], "--as-of", scope["as_of"],
    )["grant_id"]
    prepare_etf_discovery(resolve_workspace(tmp_path), name="independent", research_grant=independent, warmup=6)
    decision = continued("resume", code=2)
    original = next(choice for choice in decision["choices"] if choice["study"] == "custom")
    assert original["strategies"] == [{"strategy": "external_mix", "label": "external_mix",
                                       "scored": [plan["development"][0], plan["development"][-1]]}]
    assert continued("compare", *original["selection_argv"], "--run", "mixed", "quarterly")["status"] == "completed"
    # A later installed-CLI process restores the original result, not today's
    # source. This synthetic temp package is simply moved, not destroyed.
    folder = tmp_path / "PrajnaStrategies/external_mix"
    folder.rename(tmp_path / "retained-source")
    assert continued("resume", *original["selection_argv"], "--run", "mixed") == report
