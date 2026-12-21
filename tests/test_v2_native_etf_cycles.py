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
    crossed, = [gap for gap in projected["gaps"] if gap["session"] == SESSIONS[6]]
    assert crossed["reason"] == "release_interval_crosses_cutoff"
    exact, = [item for item in projected["observations"]
              if (item["session"], item["symbol"], item["field"]) == (SESSIONS[3], "513300", "etf_close")]
    assert exact["release"]["upper"] == exact["cutoff"] and exact["grade"] == "L1"
    l3, = [obs for obs in projected["observations"] if obs["grade"] == "L3"]
    assert l3["restriction"] == "discovery_exploration_only" and l3["system"]["received_at"] > l3["cutoff"]
    assert l3["system"]["queryable_observed_by"] >= l3["system"]["received_at"]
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
        assert refused == {"status": "error", "stage": "cycle-daily", "error": "Invalid ETF research scope or evidence"}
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


def _cycle_references(path):
    lake = path / "PrajnaData" / "market_data"
    return {
        file.relative_to(lake): file.read_bytes()
        for group in (lake / "daily_cycles", lake / "daily_projections", lake / "universe_sources")
        for file in group.rglob("*") if file.is_file()
    }


def test_new_validation_cannot_invalidate_already_authorized_discovery(tmp_path, capsys, monkeypatch):
    import json

    from test_v2_etf_builds import no_payload
    from test_v2_native_etf_cycle_plan import SESSIONS

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys)
    grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
    original = data_report(tmp_path, capsys, *cycle_args(build, grant))
    reference = _cycle_references(tmp_path)
    with no_payload(monkeypatch):
        # New development ends before any earlier Validation, but the new
        # Validation would absorb two already-visible earlier sessions.
        refused = data_report(tmp_path, capsys, *cycle_args(build, grant, name="reverse"),
                              "--end", SESSIONS[7], code=2)
        assert refused == {"status": "error", "stage": "cycle-daily", "error": "Invalid ETF research scope or evidence"}
        assert SESSIONS[6] not in json.dumps(refused) and original["cycle_id"] not in json.dumps(refused)
    assert reference == _cycle_references(tmp_path)
    got = data_report(tmp_path, capsys, *project_args(original, grant))
    assert got["dev_calendar"] == SESSIONS[3:10]


def test_source_expiry_during_projection_replan_precedes_reference_open(tmp_path, capsys, monkeypatch):
    from datetime import UTC, datetime

    from prajna_core.data import etf_research_cycles, etf_research_grants

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys, source_expiry="2050-01-01T00:00:00+08:00")
    grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
    cycle = data_report(tmp_path, capsys, *cycle_args(build, grant))
    prepare = etf_research_cycles._projection_plan
    opened = type(tmp_path).open

    class AfterSourceExpiry:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 2, tzinfo=UTC).astimezone(zone)

    def replan(*args):
        result = prepare(*args)
        monkeypatch.setattr(etf_research_grants, "datetime", AfterSourceExpiry)
        return result

    def guard(path, *args, **kwargs):
        if path.parent.parent.name in {"daily_projections", "daily_parquet", "daily_sources"}:
            pytest.fail("Expired source evidence reached a cached reference or market payload")
        return opened(path, *args, **kwargs)

    monkeypatch.setattr(etf_research_cycles, "_projection_plan", replan)
    monkeypatch.setattr(type(tmp_path), "open", guard)
    assert "observations" not in data_report(tmp_path, capsys, *project_args(cycle, grant), code=2)


@pytest.mark.parametrize("deadline", ["source", "grant"])
def test_double_deadline_at_final_atomic_commit_leaves_no_reference(tmp_path, capsys, monkeypatch, deadline):
    from datetime import UTC, datetime

    from prajna_core.data import etf_research_grants, research_cycles

    record_workspace(tmp_path)
    end = "2050-01-01T00:00:00+08:00"
    publication, _ = synthetic_release(tmp_path, capsys, source_expiry=end if deadline == "source" else None)
    grant = data_report(tmp_path, capsys, *grant_args(
        publication, expires=end if deadline == "grant" else "2099-01-01T00:00:00+08:00",
    ))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
    reference = _cycle_references(tmp_path)
    canonical = research_cycles.canonical_json
    reached = []

    class AtExpiry:
        @staticmethod
        def now(zone):
            return datetime(2049, 12, 31, 16, tzinfo=UTC).astimezone(zone)

    def serialize(body):
        raw = canonical(body)
        if body.get("scope") == "native_etf_daily_cycle_v1":
            reached.append(True)
            monkeypatch.setattr(etf_research_grants, "datetime", AtExpiry)
        return raw

    monkeypatch.setattr(research_cycles, "canonical_json", serialize)
    refused = data_report(tmp_path, capsys, *cycle_args(build, grant), code=2)
    assert reached and "dev_snapshot_id" not in refused
    assert reference == _cycle_references(tmp_path)


def test_live_source_rights_rechecked_at_each_inline_reference_open(tmp_path, capsys, monkeypatch):
    check_expiry_at_index_open(tmp_path, capsys, monkeypatch, issue=False)


def test_grant_issue_checks_source_expiry_before_cycle_metadata(tmp_path, capsys, monkeypatch):
    check_expiry_at_index_open(tmp_path, capsys, monkeypatch, issue=True)


def check_expiry_at_index_open(tmp_path, capsys, monkeypatch, *, issue):
    from datetime import UTC, datetime

    from prajna_core.data import etf_research_grants

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys, source_expiry="2050-01-01T00:00:00+08:00")
    grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
    cycle = data_report(tmp_path, capsys, *cycle_args(build, grant))

    glob = type(tmp_path).glob
    opened = type(tmp_path).open
    reached = []

    class AtExpiry:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 2, tzinfo=UTC).astimezone(zone)

    def enumerate_files(path, pattern):
        targets = list(glob(path, pattern))
        if path.name == "native-etf":
            reached.append(True)
            monkeypatch.setattr(etf_research_grants, "datetime", AtExpiry)
        return targets

    def guard(path, *args, **kwargs):
        if path.parent.name == "native-etf" or path.parent.parent.name in {"daily_parquet", "daily_sources"}:
            pytest.fail("An expired inline reference or payload was opened")
        return opened(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "glob", enumerate_files)
    monkeypatch.setattr(type(tmp_path), "open", guard)
    args = grant_args(publication) if issue else project_args(cycle, grant)
    data_report(tmp_path, capsys, *args, code=2)
    assert reached


@pytest.mark.parametrize("denial", ["revoked", "expired", "expires_during_open"])
def test_preference_must_still_be_live_before_opening_any_cycle(tmp_path, capsys, monkeypatch, denial):
    from datetime import UTC, datetime

    from prajna_core.data import etf_research_grants

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys)
    initial = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(initial))["build_id"]
    data_report(tmp_path, capsys, *cycle_args(build, initial))
    options = ("authorize-etf-research", "--etf-handoff-version", publication["etf_handoff_version"],
               "--research-purpose", "historical_discovery", "--allow-l3",
               *selection(etf_research_grants.PORTFOLIO_DISCOVERY_FIELDS))
    parent = data_report(tmp_path, capsys, *options, "--remember-etf-discovery-preference",
                         "--expires-at", "2050-01-01T00:00:00+08:00")["grant_id"]
    reuse = (*options, "--reuse-etf-discovery-preference")

    class AfterExpiry:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 2, tzinfo=UTC).astimezone(zone)

    if denial == "revoked":
        data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", parent)
    elif denial == "expired":
        monkeypatch.setattr(etf_research_grants, "datetime", AfterExpiry)
    else:
        original_glob = type(tmp_path).glob

        def expire_at_enumeration(path, pattern):
            if path.name == "native-etf":
                monkeypatch.setattr(etf_research_grants, "datetime", AfterExpiry)
            return original_glob(path, pattern)

        monkeypatch.setattr(type(tmp_path), "glob", expire_at_enumeration)
    opened = type(tmp_path).open

    def guard(path, *args, **kwargs):
        assert path.parent.name != "native-etf", "A denied preference opened a cycle record"
        return opened(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "open", guard)
    refused = data_report(tmp_path, capsys, *reuse, code=2)
    assert "grant_id" not in refused and ("revoked" in refused["error"] or "expired" in refused["error"])


def test_native_cycle_lock_order_pins_revocation_and_checks_when_revocation_wins(tmp_path, capsys, monkeypatch):
    import fcntl
    import os
    from contextlib import contextmanager

    from prajna_core.data import etf_research_cycles, etf_research_grants
    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys)
    grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
    cycle = data_report(tmp_path, capsys, *cycle_args(build, grant))
    expected = data_report(tmp_path, capsys, *project_args(cycle, grant))
    original_lease = etf_research_cycles.research_grant_lock
    owner_dir, = tmp_path.glob("*/etf-research")
    latches = []

    @contextmanager
    def prove_order(roots):
        for path, label in ((tmp_path / "PrajnaData" / "market_data", "market"), (owner_dir, "owner")):
            fd = os.open(path / ".writer.lock", os.O_RDONLY)
            try:
                if label == "market":
                    with pytest.raises(BlockingIOError):
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    latches.append(label)
                else:
                    # Revocation uses the same exclusive lock as the lease.
                    with original_lease(roots):
                        with pytest.raises(BlockingIOError):
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        latches.append(label)
                        yield
            finally:
                os.close(fd)

    monkeypatch.setattr(etf_research_cycles, "research_grant_lock", prove_order)
    assert data_report(tmp_path, capsys, *project_args(cycle, grant)) == expected
    assert latches == ["market", "owner"]

    @contextmanager
    def revocation_first(roots):
        etf_research_grants.revoke(resolve_workspace(tmp_path), grant)
        with original_lease(roots):
            yield

    monkeypatch.setattr(etf_research_cycles, "research_grant_lock", revocation_first)
    opened = type(tmp_path).open

    def guard(path, *args, **kwargs):
        if path.parent.name == "native-etf" or path.parent.parent.name == "daily_parquet":
            pytest.fail("Winning revocation did not prevent the protected open")
        return opened(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "open", guard)
    data_report(tmp_path, capsys, *project_args(cycle, grant), code=2)


def legacy_fixture(root, capsys, start, end):
    import json
    from datetime import date, timedelta
    from hashlib import sha256

    from cli_helpers import repo_root

    packet = json.loads((repo_root() / "examples/minimal-etf-synthetic.json").read_text())
    template = next(row for row in packet["daily"] if row["symbol"] == "511260")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    dates = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    days = [day.isoformat() for day in dates if day.weekday() < 5]
    packet["securities"] = {"511260": {**packet["securities"]["511260"], "listing": "2020-01-06"}}
    packet["calendar"] = {day.isoformat(): ["SSE", "SZSE"] if day.weekday() < 5 else [] for day in dates}
    packet["collected_at"] = f"{end}T16:00:00+08:00"
    packet["daily"] = [{**template, "date": day, "available_at": f"{day}T15:30:00+08:00"} for day in days]
    packet["status"] = [{"symbol": "511260", "date": day, "available_at": f"{day}T15:00:00+08:00",
                         "st": None, "suspended": False} for day in days]
    raw = json.dumps(packet).encode()
    checksum = sha256(raw).hexdigest()
    path = root / f"{checksum}.json"
    path.write_bytes(raw)
    version = data_report(root, capsys, "import-daily", "--file", path, "--sha256", checksum,
                          "--expect-data-kind", "synthetic")["version_id"]
    return data_report(root, capsys, "build-daily", "--version", version, "--symbols", "511260",
                       "--fields", *FIELDS, "--start", start, "--end", end, "--as-of", packet["collected_at"])["build_id"]


def test_cross_lane_preflight_protects_entire_source_and_nonintersecting_lanes_work(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload
    from test_v2_native_etf_cycle_plan import SESSIONS
    from universe_helpers import universe_cli

    record_workspace(tmp_path)
    # This pre-exists the protected boundary; legacy reads of its full source
    # would touch protected dates even if the later requested slice is short.
    overlap = legacy_fixture(tmp_path, capsys, START, END)
    reverse = legacy_fixture(tmp_path, capsys, START, SESSIONS[7])
    separate = legacy_fixture(tmp_path, capsys, "2024-05-01", "2024-05-10")
    invoke = universe_cli(capsys)
    universe = invoke(tmp_path, "create", "--universe", "one", "--symbols", "511260")["version"]
    outside = invoke(tmp_path, "create", "--universe", "one", "--symbols", "513300")["version"]
    publication, _ = synthetic_release(tmp_path, capsys)
    grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
    native = data_report(tmp_path, capsys, *cycle_args(build, grant))

    with no_payload(monkeypatch):
        refused = data_report(tmp_path, capsys, "cycle-daily", "--name", "outside", "--build", overlap,
                              "--end", SESSIONS[5], code=2)
        denied_universe = invoke(tmp_path, "bind", "--universe", "one", "--version", universe,
                                 "--name", "outside-universe", "--build", overlap, code=2)
        assert refused == {"status": "error", "stage": "cycle-daily", "error": "Selection outside daily Build"}

    # Ordinary fixed membership is outside this independent Build, with no
    # shared-boundary collision.  Compare the same bind command's refusal.
    before = _cycle_references(tmp_path)
    ordinary = invoke(tmp_path, "bind", "--universe", "one", "--version", outside,
                      "--name", "outside-universe", "--build", separate, code=2)
    assert ordinary == denied_universe == {"status": "blocked", "error": "Membership outside authorized Build"}
    assert _cycle_references(tmp_path) == before

    # These independent legacy candidates stop before the first native
    # protected session. Their pure plans would newly protect native D.
    before = _cycle_references(tmp_path)
    denied = data_report(tmp_path, capsys, "cycle-daily", "--name", "reverse-legacy", "--build", reverse, code=2)
    assert denied == refused and _cycle_references(tmp_path) == before
    denied = invoke(tmp_path, "bind", "--universe", "one", "--version", universe,
                    "--name", "reverse-universe", "--build", reverse, code=2)
    assert denied == denied_universe and _cycle_references(tmp_path) == before

    plain = data_report(tmp_path, capsys, "cycle-daily", "--name", "independent-old", "--build", separate)
    bound = invoke(tmp_path, "bind", "--universe", "one", "--version", universe,
                   "--name", "independent-universe", "--build", separate)
    assert plain["scope"] == bound["scope"] == "daily_cycle"
    assert plain["validation"] == bound["validation"]
    assert data_report(tmp_path, capsys, *cycle_args(build, grant)) == native


def test_new_native_validation_cannot_block_existing_legacy_read_scope(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload
    from test_v2_native_etf_cycle_plan import SESSIONS

    record_workspace(tmp_path)
    legacy = legacy_fixture(tmp_path, capsys, START, END)
    old_args = ("cycle-daily", "--name", "legacy-first", "--build", legacy, "--start", SESSIONS[8])
    old = data_report(tmp_path, capsys, *old_args)
    assert old["validation"] == SESSIONS[11:] and SESSIONS[10] in old["development"]
    publication, _ = synthetic_release(tmp_path, capsys)
    grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
    before = _cycle_references(tmp_path)
    with no_payload(monkeypatch):
        refused = data_report(tmp_path, capsys, *cycle_args(build, grant), code=2)
        assert refused == {"status": "error", "stage": "cycle-daily", "error": "Invalid ETF research scope or evidence"}
    assert _cycle_references(tmp_path) == before


def test_resigning_same_owner_scope_counts_overlap_without_exposing_other_cycles(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys)
    with no_payload(monkeypatch):
        original_grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
        build = data_report(tmp_path, capsys, *registration(original_grant))["build_id"]
        original = data_report(tmp_path, capsys, *cycle_args(build, original_grant))
        assert original["validation_overlap_count"] == 0
        fresh_grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
        fresh_build = data_report(tmp_path, capsys, *registration(fresh_grant))["build_id"]
        fresh = data_report(tmp_path, capsys, *cycle_args(fresh_build, fresh_grant, name="fresh"))
        assert fresh["frozen_id"] == original["frozen_id"] and fresh["validation_overlap_count"] == 1

        other = tmp_path / "other"
        other.mkdir(mode=0o700)
        shared = tmp_path / "PrajnaData"
        record_workspace(other, data=shared)
        scope = ("--data-root", shared)
        other_grant = data_report(other, capsys, *grant_args(publication), *scope)["grant_id"]
        other_build = data_report(other, capsys, *registration(other_grant), *scope)["build_id"]
        separate = data_report(other, capsys, *cycle_args(other_build, other_grant), *scope)
        assert separate["validation_overlap_count"] == 0
        assert "previous_cycle_id" not in separate


def test_native_declaration_respects_legacy_physical_replay_beyond_its_read_list(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload
    from test_v2_native_etf_cycle_plan import SESSIONS

    record_workspace(tmp_path)
    legacy = legacy_fixture(tmp_path, capsys, "2024-03-25", END)
    old = data_report(tmp_path, capsys, "cycle-daily", "--name", "legacy-full-source",
                      "--build", legacy, "--end", SESSIONS[0])
    assert max(old["validation"]) < SESSIONS[1]
    publication, _ = synthetic_release(tmp_path, capsys)
    grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
    before = _cycle_references(tmp_path)
    with no_payload(monkeypatch):
        # The proposed split has no date overlap with the old cycle, but
        # it would bar the legacy reader's still-required source checksum.
        refused = data_report(tmp_path, capsys, *cycle_args(build, grant), code=2)
        assert refused == {"status": "error", "stage": "cycle-daily", "error": "Invalid ETF research scope or evidence"}
    assert _cycle_references(tmp_path) == before


def test_concurrent_revocation_linearizes_after_an_already_authorized_projection(tmp_path, capsys, monkeypatch):
    import fcntl
    import os
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event, current_thread

    from prajna_core.data import etf_research_cycles, etf_research_grants
    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys)
    grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant))["build_id"]
    cycle = data_report(tmp_path, capsys, *cycle_args(build, grant))
    roots = resolve_workspace(tmp_path)
    planning = etf_research_cycles._projection_plan
    original_lock = etf_research_grants.legacy_v1.writer_lock
    caller = current_thread()
    writer_waiting = Event()
    jobs = []

    @contextmanager
    def detect_revoke_lock(path):
        if path.name == "etf-research" and current_thread() is not caller:
            fd = os.open(path / ".writer.lock", os.O_RDONLY)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            writer_waiting.set()
        with original_lock(path):
            yield

    with ThreadPoolExecutor(max_workers=1) as executor:
        def plan(*args):
            if not jobs:
                jobs.append(executor.submit(etf_research_grants.revoke, roots, grant))
                assert writer_waiting.wait(5), "revocation did not attempt the current protected lease"
                assert not jobs[0].done()
            return planning(*args)

        monkeypatch.setattr(etf_research_grants.legacy_v1, "writer_lock", detect_revoke_lock)
        monkeypatch.setattr(etf_research_cycles, "_projection_plan", plan)
        old = data_report(tmp_path, capsys, *project_args(cycle, grant))
        assert old["observations"] and jobs[0].result(timeout=5)["status"] == "completed"

    from test_v2_etf_builds import no_payload

    with no_payload(monkeypatch):
        denied = data_report(tmp_path, capsys, *project_args(cycle, grant), code=2)
        assert "expired or revoked" in denied["error"]
