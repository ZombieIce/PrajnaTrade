"""Synthetic SDK-only, authenticated grant-to-Discovery orchestration."""

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import SESSIONS, synthetic_release
from test_v2_native_etf_cycles import cycle_args, grant_args, project_args, registration

from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
PRICES = ("etf_close", "etf_open", "suspended")


def granted(root, capsys, *, fields=PRICES, **options):
    record_workspace(root)
    publication, _ = synthetic_release(root, capsys, fields=PRICES, **options)
    grant = data_report(root, capsys, *grant_args(publication, fields=fields))["grant_id"]
    return resolve_workspace(root), {"name": "preview", "research_grant": grant, "warmup": 2}


def test_preview_then_prepare_one_immutable_discovery_reference(tmp_path, capsys, monkeypatch):
    from prajna_core.data.etf_prepare import prepare_etf_discovery, preview_etf_discovery

    roots, request = granted(tmp_path, capsys)
    before = set(roots.data.rglob("*"))
    with no_payload(monkeypatch):
        plan = preview_etf_discovery(roots, **request)
        assert plan["status"] == "planned" and plan["data_kind"] == "synthetic"
        assert plan["warmup"] == SESSIONS[1:3] and plan["development"] == SESSIONS[3:10]
        assert plan["score_start"] == SESSIONS[3]
        assert plan["coverage"]["518880"] == {
            "first_session": SESSIONS[1], "last_session": SESSIONS[9],
            "sessions": 9, "complete_sessions": 7,
            "missing_fields": {"suspended": 2, "etf_close": 0, "etf_open": 0},
        }
        assert plan["coverage"]["513300"]["complete_sessions"] == 9
        assert plan["selection"]["fields"] == list(PRICES) and plan["selection"]["end"] == SESSIONS[9]
        assert not {"validation", "validation_boundary", "cycle_id", "observations"} & plan.keys()
        assert set(roots.data.rglob("*")) == before
        frozen = prepare_etf_discovery(roots, **request)
        assert frozen["status"] == "recorded" and not frozen["reused_cycle"]
        assert frozen["score_start"] == plan["score_start"]
        assert frozen["development"] == plan["development"]
        again = prepare_etf_discovery(roots, **request)
        assert again == {**frozen, "reused_cycle": True, "boundary_source": "frozen"}
        assert len(list(roots.data.glob("market_data/daily_cycles/native-etf/*.json"))) == 1
    projection = data_report(tmp_path, capsys, *project_args(frozen, request["research_grant"]))
    assert projection["dev_calendar"] == frozen["development"]
    assert all(o["session"] in SESSIONS[1:10] for o in projection["observations"])
    assert {row["session"] for row in projection["gaps"]} == {SESSIONS[5], SESSIONS[6]}


def test_existing_cut_adds_compute_only_prefix_without_new_freeze(tmp_path, capsys, monkeypatch):
    from prajna_core.data.etf_prepare import prepare_etf_discovery

    roots, request = granted(tmp_path, capsys)
    grant = request["research_grant"]
    build = data_report(tmp_path, capsys, *registration(grant, fields=PRICES))
    old = data_report(tmp_path, capsys, *cycle_args(build["build_id"], grant, name="original", warmup=0))
    before = set(roots.data.rglob("*"))
    with no_payload(monkeypatch):
        result = prepare_etf_discovery(roots, **request)
        assert result["reused_cycle"] and result["name"] == "original"
        assert all(result[k] == old[k] for k in ("build_id", "cycle_id", "frozen_id", "dev_snapshot_id"))
        assert result["warmup"] == old["development"][:2]
        assert result["development"] == old["development"][2:]
        assert result["score_start"] == old["development"][2]
        short = prepare_etf_discovery(roots, **{**request, "warmup": 120})
        assert short["status"] == "partial" and "cycle_id" not in short
        assert set(roots.data.rglob("*")) == before


def test_incomplete_or_revoked_grant_cannot_prepare(tmp_path, capsys, monkeypatch):
    from prajna_core.data.etf_prepare import prepare_etf_discovery, preview_etf_discovery

    roots, request = granted(tmp_path, capsys, fields=("etf_close",))
    with no_payload(monkeypatch):
        with pytest.raises(ValueError):
            prepare_etf_discovery(roots, **request)
        data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", request["research_grant"])
        with pytest.raises(ValueError, match="revoked"):
            preview_etf_discovery(roots, **request)
        assert not (roots.data / "market_data/daily_builds").exists()


def test_no_common_anchor_is_partial_without_publishing_a_build(tmp_path, capsys, monkeypatch):
    from prajna_core.data.etf_prepare import prepare_etf_discovery

    roots, request = granted(tmp_path, capsys, common=False)
    with no_payload(monkeypatch):
        result = prepare_etf_discovery(roots, **request)
        assert result["status"] == "partial" and result["reason"] == "no_common_point_in_time_start"
        assert "observations" not in result and not (roots.data / "market_data/daily_builds").exists()


def test_parallel_starts_reuse_the_original_cycle_instead_of_publishing_an_alias(tmp_path, capsys, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from prajna_core.data import etf_prepare

    roots, request = granted(tmp_path, capsys)
    preview = etf_prepare.preview_native_etf_cycle
    barrier = Barrier(2)

    def race(*args):
        plan = preview(*args)
        barrier.wait(timeout=15)
        return plan

    monkeypatch.setattr(etf_prepare, "preview_native_etf_cycle", race)

    def run(name):
        return etf_prepare.prepare_etf_discovery(roots, **{**request, "name": name})

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(run, ("first", "next")))
    assert len({(result["name"], result["cycle_id"]) for result in results}) == 1
    assert len(list(roots.data.glob("market_data/daily_cycles/native-etf/*.json"))) == 1


def test_protected_dates_block_shifted_anchor_before_build_or_any_payload(tmp_path, capsys, monkeypatch):
    from prajna_core.data.daily_cycles import CycleProtectionError
    from prajna_core.data.etf_prepare import prepare_etf_discovery

    roots, request = granted(tmp_path, capsys)
    original = prepare_etf_discovery(roots, **request)
    shifted, _ = synthetic_release(tmp_path, capsys, revision_tag="shifted", anchor_delay=7, fields=PRICES)
    key = data_report(tmp_path, capsys, *grant_args(shifted, fields=PRICES))["grant_id"]
    before = set(roots.data.rglob("*"))
    with no_payload(monkeypatch), pytest.raises(CycleProtectionError) as error:
        prepare_etf_discovery(roots, name="shift", research_grant=key, warmup=0)
    assert original["cycle_id"] not in str(error.value) and SESSIONS[10] not in str(error.value)
    assert set(roots.data.rglob("*")) == before


def test_inherited_calendar_never_subdivides_the_shortened_visible_suffix():
    from prajna_core.data.etf_research_cycle_plan import plan_split

    visible, protected = SESSIONS[:10], SESSIONS[10:]
    cells = {("159612", "etf_close")}
    plan = plan_split(visible, cells, warmup=2, eligible=lambda d: cells if d >= SESSIONS[4] else set(),
                      inherited_validation=protected)
    # A second cut of visible history would leave only 2 days; inheriting
    # the original boundary instead keeps all 4 remaining dates and
    # preserves precisely the intersection against the supplied boundary.
    assert plan["development"] == SESSIONS[6:10] and plan["validation"] == protected
    with pytest.raises(ValueError, match="boundary"):
        plan_split(visible, cells, warmup=2, eligible=lambda _: cells, inherited_validation=SESSIONS[9:])
