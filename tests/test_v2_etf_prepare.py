"""Synthetic SDK-only, authenticated grant-to-Discovery orchestration."""

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_v2_etf_field_evidence import FUNDS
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


@pytest.mark.parametrize("original", ["live", "expired", "revoked"])
def test_new_exact_grant_keeps_frozen_cut_without_rebinding_old_receipt(tmp_path, capsys, monkeypatch, original):
    from datetime import UTC, datetime

    from prajna_core.data import etf_research_grants
    from prajna_core.data.etf_prepare import prepare_etf_discovery, preview_etf_discovery

    record_workspace(tmp_path)
    roots = resolve_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys, fields=PRICES)
    def grant():
        return data_report(tmp_path, capsys, *grant_args(publication, fields=PRICES))["grant_id"]

    first = data_report(tmp_path, capsys, *grant_args(publication, fields=PRICES,
                                                     expires="2050-01-01T00:00:00Z"))["grant_id"]
    renewed = grant()
    build = data_report(tmp_path, capsys, *registration(first, fields=PRICES))
    old = data_report(tmp_path, capsys, *cycle_args(build["build_id"], first, name="original", warmup=0))
    if original == "expired":
        class AfterExpiry:
            @staticmethod
            def now(zone):
                return datetime(2050, 1, 1, tzinfo=UTC).astimezone(zone)

        monkeypatch.setattr(etf_research_grants, "datetime", AfterExpiry)
    if original == "revoked":
        data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", first)
    records = roots.data / "market_data/daily_cycles/native-etf"
    before = {f: f.read_bytes() for f in records.glob("*.json")}
    request = {"name": "renewed", "research_grant": renewed, "warmup": 2}
    with no_payload(monkeypatch):
        if original == "revoked":
            with pytest.raises(ValueError, match="expired or revoked"):
                prepare_etf_discovery(roots, **request)
            renewed_build = data_report(tmp_path, capsys, *registration(renewed, fields=PRICES))
            data_report(tmp_path, capsys, *cycle_args(renewed_build["build_id"], renewed, name="manual", warmup=0),
                        code=2)
            assert len(list(records.glob("*.json"))) == 1
            return
        preview = preview_etf_discovery(roots, **request)
        assert preview["warmup"] == old["development"][:2]
        assert preview["development"] == old["development"][2:]
        assert len(list(records.glob("*.json"))) == 1
        result = prepare_etf_discovery(roots, **request)
        assert result["boundary_source"] == "frozen"
        assert result["frozen_id"] == old["frozen_id"]
        assert result["cycle_id"] != old["cycle_id"] and result["dev_snapshot_id"] != old["dev_snapshot_id"]
        assert result["score_start"] == old["development"][2]
        assert all(f.read_bytes() == raw for f, raw in before.items())
        assert len(list(records.glob("*.json"))) == 2
        assert prepare_etf_discovery(roots, **request)["cycle_id"] == result["cycle_id"]
        if original == "expired":
            data_report(tmp_path, capsys, *project_args(old, first), code=2)
        data_report(tmp_path, capsys, *project_args(old, renewed), code=2)
        data_report(tmp_path, capsys, *project_args(result, first), code=2)
    projection = data_report(tmp_path, capsys, *project_args(result, renewed))
    assert projection["dev_calendar"] == old["development"]


def test_exact_renewal_old_zero_warmup_can_use_120_sessions_without_recut(tmp_path, capsys, monkeypatch):
    from datetime import date, timedelta

    from prajna_core.data.etf_prepare import prepare_etf_discovery

    record_workspace(tmp_path)
    roots = resolve_workspace(tmp_path)
    calendar = [date(2024, 1, 1) + timedelta(days=i) for i in range(252)]
    start, end = calendar[0].isoformat(), calendar[-1].isoformat()
    release, _ = synthetic_release(tmp_path, capsys, fields=PRICES, dates=calendar)
    selection = ("--symbols", *FUNDS, "--fields", *PRICES, "--start", start, "--end", end,
                 "--as-of", f"{end}T15:31:00+08:00")

    def grant():
        return data_report(
            tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
            "--research-purpose", "historical_discovery", "--allow-l3",
            "--expires-at", "2099-12-31T00:00:00+08:00", *selection,
        )["grant_id"]

    initial, renewed = grant(), grant()
    with no_payload(monkeypatch):
        build = data_report(tmp_path, capsys, "build-daily", "--research-grant", initial, "--cycle-reference",
                            *selection)
        old = data_report(tmp_path, capsys, *cycle_args(build["build_id"], initial, name="original", warmup=0))
        report = prepare_etf_discovery(roots, name="renewal", research_grant=renewed)
        assert report["frozen_id"] == old["frozen_id"] and report["cycle_id"] != old["cycle_id"]
        assert report["warmup"] == old["development"][:120]
        assert report["development"] == old["development"][120:]
        assert report["score_start"] == old["development"][120]
        assert report["validation_overlap_status"] == "known" and report["validation_overlap_count"] == 1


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
    plan = plan_split(visible, cells, warmup=2, evidence=lambda day, _: (cells if day >= SESSIONS[4] else set(), {}),
                      inherited_validation=protected)
    # A second cut of visible history would leave only 2 days; inheriting
    # the original boundary instead keeps all 4 remaining dates and
    # preserves precisely the intersection against the supplied boundary.
    assert plan["development"] == SESSIONS[6:10] and plan["validation"] == protected
    with pytest.raises(ValueError, match="boundary"):
        plan_split(visible, cells, warmup=2, evidence=lambda day, prior: (cells, {}), inherited_validation=SESSIONS[9:])


@pytest.mark.parametrize("first_halt", [2, 3])
def test_verified_halt_preserves_warmup_and_original_score_start(tmp_path, capsys, monkeypatch, first_halt):
    from prajna_core.data.etf_prepare import prepare_etf_discovery, preview_etf_discovery

    symbol = "511260"
    halted = {(symbol, SESSIONS[i]) for i in (first_halt, 5, 6, 8)}
    overrides = {(symbol, SESSIONS[7], field): {"lower": "15:35:00"} for field in PRICES[:2]}
    roots, request = granted(tmp_path, capsys, halted=halted, claim_overrides=overrides)
    with no_payload(monkeypatch):
        plan = preview_etf_discovery(roots, **request)
        assert plan["warmup"] == SESSIONS[1:3] and plan["development"] == SESSIONS[3:10]
        assert plan["coverage"][symbol]["session_issues"] == [
            {"session": SESSIONS[i], "reason": "confirmed_halt"} for i in (first_halt, 5, 6)
        ] + [
            {"session": SESSIONS[7], "reason": "missing_quote"},
            {"session": SESSIONS[8], "reason": "missing_previous_close"},
        ]
        assert plan["coverage"][symbol]["complete_sessions"] == 4
        frozen = prepare_etf_discovery(roots, **request)
        assert frozen["score_start"] == SESSIONS[3]
        assert preview_etf_discovery(roots, **request)["coverage"] == plan["coverage"]
    projected = data_report(tmp_path, capsys, *project_args(frozen, request["research_grant"]))
    cells = [r for r in projected["observations"] if (r["symbol"], r["session"]) in halted]
    assert len(cells) == len(halted)
    assert all(r["field"] == "suspended" and r["value"] is True for r in cells)
    assert projected["dev_calendar"] == SESSIONS[3:10]


@pytest.mark.parametrize("halted, missing, warmup, start", [
    (1, None, 2, 2), (1, None, 0, 2), (None, 2, 2, 3), (3, 3, 2, 4),
])
def test_no_halt_as_initial_quote_or_unproven_price_as_continuity(tmp_path, capsys, halted, missing, warmup, start):
    from prajna_core.data.etf_prepare import preview_etf_discovery

    overrides = {("513300", SESSIONS[missing], "etf_close"): {"lower": "15:35:00"}} if missing else {}
    for i in (5, 6):
        overrides["518880", SESSIONS[i], "suspended"] = {"kind": "exact", "lower": "15:30:00", "upper": "15:30:00"}
    halts = {("511260", SESSIONS[halted])} if halted else set()
    roots, request = granted(tmp_path, capsys, halted=halts, claim_overrides=overrides)
    plan = preview_etf_discovery(roots, **{**request, "warmup": warmup})
    assert plan["warmup"] == SESSIONS[start:start + warmup]
    assert plan["score_start"] == SESSIONS[start + warmup]


@pytest.mark.parametrize("conflict, warmup", [(3, 3), (1, 0)])
def test_conflicting_notice_cannot_seed_or_extend_a_halt_mark(tmp_path, capsys, monkeypatch, conflict, warmup):
    from prajna_core.data import etf_research_cycles
    from prajna_core.data.etf_events import validated_events
    from prajna_core.data.etf_prepare import preview_etf_discovery

    symbol = "511260"
    notice = {
        "symbol": symbol, "record_date": SESSIONS[conflict - 1], "effective_date": SESSIONS[conflict],
        "known_on": "2024-03-28", "ratio": "2", "rounding": "ceil", "full_day_halt": True,
        "source": "https://www.sse.com.cn/disclosure/synthetic-notice",
    }
    monkeypatch.setattr(
        etf_research_cycles, "share_events",
        lambda symbols, days, *, data_kind: validated_events([notice], symbols, days),
    )
    overrides = {
        ("518880", SESSIONS[i], "suspended"): {"kind": "exact", "lower": "15:30:00", "upper": "15:30:00"}
        for i in (5, 6)
    }
    roots, request = granted(
        tmp_path, capsys, halted={(symbol, SESSIONS[conflict + 1])}, claim_overrides=overrides,
    )
    plan = preview_etf_discovery(roots, **{**request, "warmup": warmup})
    next_good = conflict + 2
    assert plan["warmup"] == SESSIONS[next_good:next_good + warmup]
    assert plan["score_start"] == SESSIONS[next_good + warmup]
