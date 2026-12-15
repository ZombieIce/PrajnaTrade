"""Public same-version #355 → #226 cycle reference → #227 boundary."""

import pytest
from cli_helpers import data_report
from test_v2_etf_field_evidence import FUNDS
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import END, FIELDS, START, synthetic_release

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
SELECT = ("--symbols", *FUNDS, "--fields", *FIELDS, "--start", START, "--end", END,
          "--as-of", f"{END}T15:31:00+08:00")


def selection(fields):
    return ("--symbols", *FUNDS, "--fields", *fields, "--start", START, "--end", END,
            "--as-of", f"{END}T15:31:00+08:00")


def grant_args(release, *, allow_l3=True, fields=FIELDS, purpose="historical_discovery",
               expires="2099-12-31T00:00:00+08:00"):
    return ("authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
            "--research-purpose", purpose, *selection(fields), "--expires-at", expires,
            *(("--allow-l3",) if allow_l3 else ()))


def registration(grant, fields=FIELDS):
    return ("build-daily", "--research-grant", grant, "--cycle-reference", *selection(fields))


def test_cycle_reference_is_metadata_only_and_not_a_regular_build(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys)
    with no_payload(monkeypatch):
        grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
        build = data_report(tmp_path, capsys, *registration(grant))
        assert build["cycle_reference_only"] is True
        assert build["version_id"] == publication["etf_handoff_version"]
        assert "observations" not in build and "gaps" not in build
        assert data_report(tmp_path, capsys, *registration(grant)) == build
        data_report(tmp_path, capsys, "read-build", "--build", build["build_id"], "--research-grant", grant, code=2)
        data_report(tmp_path, capsys, "cycle-daily", "--build", build["build_id"], "--name", "ungranted", code=2)


def cycle_args(build, grant, *, name="test-cycle", warmup=2):
    return ("cycle-daily", "--build", build, "--research-grant", grant, "--name", name, "--warmup", warmup)


def project_args(cycle, grant):
    return ("project-daily", "--name", cycle["name"], "--cycle", cycle["cycle_id"], "--research-grant", grant)


def test_native_cycle_freezes_one_boundary_and_reads_only_eligible_development(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload
    from test_v2_native_etf_cycle_plan import SESSIONS

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys)
    with no_payload(monkeypatch):
        grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
        build = data_report(tmp_path, capsys, *registration(grant))
        args = cycle_args(build["build_id"], grant)
        cycle = data_report(tmp_path, capsys, *args)
        assert data_report(tmp_path, capsys, *args) == cycle
        alias = data_report(tmp_path, capsys, *cycle_args(build["build_id"], grant, name="alias"))
        assert alias["dev_snapshot_id"] == cycle["dev_snapshot_id"]
        assert alias["frozen_id"] == cycle["frozen_id"]
        assert cycle["validation_boundary"] == {"start": SESSIONS[10], "end": SESSIONS[-1], "sessions": 3}
        assert "validation" not in cycle and "previous_cycle_id" not in cycle

    projected = data_report(tmp_path, capsys, *project_args(cycle, grant))
    assert projected["dev_calendar"] == SESSIONS[3:10] and projected["warmup"] == SESSIONS[1:3]
    assert "validation" not in projected and "validation_boundary" not in projected
    assert {o["session"] for o in projected["observations"]} == set(SESSIONS[1:10])
    late = [gap for gap in projected["gaps"] if gap["session"] == SESSIONS[5]]
    assert len(late) == 1 and late[0]["field"] == "suspended" and late[0]["reason"] == "known_after_cutoff"
    l3, = [obs for obs in projected["observations"] if obs["grade"] == "L3"]
    assert l3["restriction"] == "discovery_exploration_only" and l3["system"]["received_at"] > l3["cutoff"]
    assert l3["cutoff"].endswith("15:31:00+08:00") and not projected["formal_validation_eligible"]
    narrow = data_report(tmp_path, capsys, *project_args(cycle, grant), "--fields", "etf_close")
    assert narrow["frozen_id"] == projected["frozen_id"]
    assert {o["field"] for o in narrow["observations"]} == {"etf_close"}


def test_cycle_compatible_fields_reuse_frozen_days_while_shift_rejects_without_details(tmp_path, capsys, monkeypatch):
    import json

    from test_v2_etf_builds import no_payload
    from test_v2_native_etf_cycle_plan import SESSIONS

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys)
    revised, _ = synthetic_release(tmp_path, capsys, revision_tag="different-original")
    shifted, _ = synthetic_release(tmp_path, capsys, revision_tag="later-anchor", anchor_delay=7)
    with no_payload(monkeypatch):
        grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
        build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
        original = data_report(tmp_path, capsys, *cycle_args(build, grant))

        narrow_fields = ("etf_close",)
        other = data_report(tmp_path, capsys, *grant_args(publication, fields=narrow_fields))["grant_id"]
        narrowed = data_report(tmp_path, capsys, *registration(other, narrow_fields))["build_id"]
        reused = data_report(tmp_path, capsys, *cycle_args(narrowed, other, name="other"))
        assert reused["frozen_id"] == original["frozen_id"] and reused["warmup"] == original["warmup"]
        assert reused["dev_snapshot_id"] != original["dev_snapshot_id"]
        data_report(tmp_path, capsys, *cycle_args(narrowed, other, name="re-cut", warmup=0), code=2)
        data_report(tmp_path, capsys, *project_args(original, grant), "--start", SESSIONS[10], code=2)
        data_report(tmp_path, capsys, *project_args(original, grant), "--label-from", SESSIONS[10],
                    "--horizon", "1", code=2)
        data_report(tmp_path, capsys, *project_args(original, other), code=2)

        grant2 = data_report(tmp_path, capsys, *grant_args(revised))["grant_id"]
        build2 = data_report(tmp_path, capsys, *registration(grant2))["build_id"]
        data_report(tmp_path, capsys, *cycle_args(build2, grant2), code=2)
        after_revision = data_report(tmp_path, capsys, *cycle_args(build2, grant2, name="revision"))
        assert after_revision["frozen_id"] != original["frozen_id"]
        assert data_report(tmp_path, capsys, *cycle_args(build, grant)) == original

        shift_grant = data_report(tmp_path, capsys, *grant_args(shifted))["grant_id"]
        shift_build = data_report(tmp_path, capsys, *registration(shift_grant))["build_id"]
        refused = data_report(tmp_path, capsys, *cycle_args(shift_build, shift_grant, name="shift", warmup=0), code=2)
        assert "protected" in refused["error"]
        assert original["cycle_id"] not in json.dumps(refused) and SESSIONS[10] not in json.dumps(refused)

        # Independently owned approval in a shared data store cannot bypass
        # the old protection or use it as an oracle for someone else's dates.
        foreign = tmp_path / "other-owner"
        foreign.mkdir(mode=0o700)
        shared = tmp_path / "PrajnaData"
        record_workspace(foreign, data=shared)
        scope = ("--data-root", shared)
        new_owner = data_report(foreign, capsys, *grant_args(shifted), *scope)["grant_id"]
        new_build = data_report(foreign, capsys, *registration(new_owner), *scope)["build_id"]
        across = data_report(foreign, capsys, *cycle_args(new_build, new_owner, name="foreign", warmup=0),
                             *scope, code=2)
        assert across == refused


def test_native_cycle_reports_no_joint_anchor_and_real_replay_never_uses_late_receipt(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys, common=False)
    with no_payload(monkeypatch):
        grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
        build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
        result = data_report(tmp_path, capsys, *cycle_args(build, grant), code=3)
        assert result["reason"] == "no_common_point_in_time_start"
        assert {"symbol": "518880", "field": "suspended"} in result["blocking"][0]["missing"]
        assert {"validation", "cycle_id", "dev_snapshot_id"}.isdisjoint(result)
        actual = data_report(tmp_path, capsys, *grant_args(
            publication, purpose="system_replay", allow_l3=False,
        ))["grant_id"]
        replay = data_report(tmp_path, capsys, *registration(actual), code=3)
        assert replay["purpose"] == "system_replay" and "build_id" not in replay


def test_cycle_cache_is_inaccessible_on_revocation_expiry_and_foreign_owner(tmp_path, capsys, monkeypatch):
    import shutil
    from datetime import UTC, datetime

    from prajna_core.data import etf_research_grants

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys)
    expires = data_report(tmp_path, capsys, *grant_args(publication, expires="2050-01-01T00:00:00+08:00"))["grant_id"]
    revoked = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    projections = {
        grant: data_report(tmp_path, capsys, *cycle_args(
            data_report(tmp_path, capsys, *registration(grant))["build_id"], grant, name=f"scope-{i}",
        ))
        for i, grant in enumerate((expires, revoked))
    }
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    data = tmp_path / "PrajnaData"
    record_workspace(foreign, data=data)
    auth_folder, = tmp_path.glob("*/etf-research")
    shutil.copytree(auth_folder, foreign / auth_folder.relative_to(tmp_path))
    data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", revoked)
    real_open = type(tmp_path).open

    def guarded(path, *args, **kwargs):
        if path.parent.name == "native-etf" or path.parent.parent.name in {
            "daily_projections", "daily_sources", "daily_parquet", "daily_builds",
        }:
            pytest.fail("Invalid owner grant opened a cycle, cache or payload")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "open", guarded)
    data_report(foreign, capsys, *project_args(projections[expires], expires), "--data-root", data, code=2)
    data_report(tmp_path, capsys, *project_args(projections[revoked], revoked), code=2)

    class ExpiredClock:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 2, tzinfo=UTC).astimezone(zone)

    monkeypatch.setattr(etf_research_grants, "datetime", ExpiredClock)
    data_report(tmp_path, capsys, *project_args(projections[expires], expires), code=2)


def test_source_permission_expires_before_cycle_or_reference_cache_access(tmp_path, capsys, monkeypatch):
    from datetime import UTC, datetime

    from prajna_core.data import etf_evidence_refs

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys, source_expiry="2050-01-01T00:00:00+08:00")
    grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
    cycle = data_report(tmp_path, capsys, *cycle_args(build, grant))

    class RightsExpired:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 2, tzinfo=UTC).astimezone(zone)

    original = type(tmp_path).open

    def guarded(path, *args, **kwargs):
        if path.parent.name == "native-etf" or path.parent.parent.name in {
            "daily_projections", "daily_builds", "daily_sources", "daily_parquet",
        }:
            pytest.fail("Expired source evidence reached a cycle, cache or payload")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(etf_evidence_refs, "datetime", RightsExpired)
    monkeypatch.setattr(type(tmp_path), "open", guarded)
    data_report(tmp_path, capsys, *project_args(cycle, grant), code=2)
    data_report(tmp_path, capsys, *cycle_args(build, grant), code=2)


def test_review_build_is_not_a_native_cycle_reference(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import authority, build_request, no_payload
    from test_v2_etf_handoff import FIRST, LAST, publish
    from test_v2_etf_handoff import acquire as acquire_legacy

    record_workspace(tmp_path)
    # An independent operator Review fixture on different dates; no native
    # research cycle or Validation partition exists for this Review.
    reviewed = publish(tmp_path, capsys, acquire_legacy(tmp_path, capsys, FIRST, LAST))
    review = data_report(tmp_path, capsys, *build_request(reviewed, FUNDS[0]), *authority(reviewed))
    publication, _ = synthetic_release(tmp_path, capsys)
    with no_payload(monkeypatch):
        grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
        denied = data_report(tmp_path, capsys, *cycle_args(review["build_id"], grant), code=2)
        assert "cycle_id" not in denied and "validation_boundary" not in denied
