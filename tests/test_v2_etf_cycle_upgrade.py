"""Synthetic offline SDK rows at the personal ETF cycle and setup CLI boundaries."""

import json

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_v2_etf_grant_upgrade import upgrade
from test_v2_etf_history import END, FUNDS, START, history
from test_v2_etf_history import transfers as transfers
from test_v2_etf_research_bridge import operator as operator
from test_workspace_setup import initialize, publish_skills
from test_workspace_setup import platform as platform

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def cycle_request(ws, capsys, source, name, *fields):
    scope = ("--symbols", *FUNDS, "--fields", *fields, "--start", START, "--end", END,
             "--as-of", END + "T15:31:00+08:00")
    key = data_report(ws, capsys, "authorize-etf-research", "--etf-handoff-version", source["etf_handoff_version"],
                      "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                      "--expires-at", "2099-01-01T00:00:00+08:00")["grant_id"]
    build = data_report(ws, capsys, "build-daily", "--cycle-reference", "--research-grant", key, *scope)
    return ("cycle-daily", "--name", name, "--build", build["build_id"], "--research-grant", key)


def test_upgraded_cycle_counts_prior_workspace_not_shared_lake(tmp_path, capsys, platform, transfers, monkeypatch):
    ws, other = tmp_path / "owner", tmp_path / "other"
    assert initialize(ws, platform).returncode == 0
    assert initialize(other, platform, "--data-root", ws / "PrajnaData").returncode == 0
    source = history(ws, capsys, "--execute", "--personal-research")
    with no_payload(monkeypatch):
        first = cycle_request(ws, capsys, source, "alpha", "etf_close")
        original = data_report(ws, capsys, *first)
        assert original["validation_overlap_status"] == "known" and original["validation_overlap_count"] == 0
        independent = cycle_request(other, capsys, source, "alpha", "etf_close")
        assert data_report(other, capsys, *independent)["validation_overlap_count"] == 0

        release = publish_skills(platform, "prajna-validation", "prajna-shadow")
        upgrade(ws, release)
        second = cycle_request(ws, capsys, source, "beta", "etf_close")
        repeated = data_report(ws, capsys, *second)
        assert repeated["frozen_id"] == original["frozen_id"]
        assert repeated["validation_boundary"] == original["validation_boundary"]
        assert repeated["validation_overlap_status"] == "known" and repeated["validation_overlap_count"] == 1
        assert data_report(ws, capsys, *second) == repeated
        data_report(ws, capsys, *first, code=2)
        for key in (first[-1], second[-1]):
            data_report(ws, capsys, "project-daily", "--name", "alpha", "--cycle", original["cycle_id"],
                        "--research-grant", key, code=2)

        upgrade(ws, publish_skills(release))
        third = cycle_request(ws, capsys, source, "gamma", "etf_open")
        assert data_report(ws, capsys, *third)["validation_overlap_count"] == 2
    assert len(transfers) == 3


def test_unverified_history_never_looks_independent(tmp_path, capsys, platform, transfers, monkeypatch):
    ws = tmp_path / "owner"
    assert initialize(ws, platform).returncode == 0
    source = history(ws, capsys, "--execute", "--personal-research")
    with no_payload(monkeypatch):
        first = data_report(ws, capsys, *cycle_request(ws, capsys, source, "alpha", "etf_close"))
        release = publish_skills(platform, "prajna-validation", "prajna-shadow")
        previous = upgrade(ws, release)
        active = ws / ".prajna/workspace.json"

        def expect_unknown(name):
            request = cycle_request(ws, capsys, source, name, "etf_close")
            result = data_report(ws, capsys, *request)
            assert result["validation_overlap_count"] is None
            assert result["validation_overlap_status"] == "unknown"
            assert result["formal_validation_eligible"] is result["shadow_eligible"] is False
            assert first["cycle_id"] not in str(result) and str(ws) not in str(result)
            assert data_report(ws, capsys, *request) == result
            return request

        packet = previous.read_bytes()
        previous.unlink()
        expect_unknown("missing")
        previous.write_bytes(packet + b" ")
        expect_unknown("corrupted")
        previous.write_bytes(packet)
        # The visible, otherwise valid snapshot has no authenticated binding.
        legacy = json.loads(active.read_bytes())
        del legacy["previous_state_sha256"]
        active.write_text(json.dumps(legacy))
        middle = expect_unknown("unbound")
        upgrade(ws, publish_skills(release))
        # A verified prefix can confirm revocation, not the full overlap count.
        expect_unknown("partial")
        data_report(ws, capsys, "revoke-etf-research", "--research-grant", middle[-1])
    assert len(transfers) == 3


def test_old_cycle_retry_corrects_only_its_original_prefix(tmp_path, capsys, platform, transfers, monkeypatch):
    from prajna_core.contracts.schema import canonical_json, digest

    ws = tmp_path / "owner"
    assert initialize(ws, platform).returncode == 0
    source = history(ws, capsys, "--execute", "--personal-research")
    with no_payload(monkeypatch):
        data_report(ws, capsys, *cycle_request(ws, capsys, source, "alpha", "etf_close"))
        upgrade(ws, publish_skills(platform, "prajna-validation", "prajna-shadow"))
        request = cycle_request(ws, capsys, source, "beta", "etf_close")
        repeated = data_report(ws, capsys, *request)
        # Recreate the previous release's immutable v1 packet and its incorrect zero.
        directory = ws / "PrajnaData/market_data/daily_cycles/native-etf"
        path = directory / f"00000002-{repeated['cycle_id']}.json"
        body = json.loads(path.read_bytes())
        body.pop("validation_overlap_status", None)
        body["validation_overlap_count"] = 0
        key = digest(body)
        saved = (canonical_json(body) + "\n").encode()
        legacy = path.rename(directory / f"00000002-{key}.json")
        legacy.write_bytes(saved)
        later = data_report(ws, capsys, *cycle_request(ws, capsys, source, "gamma", "etf_close"))
        assert later["validation_overlap_count"] == 2
        retry = data_report(ws, capsys, *request)
        assert retry["cycle_id"] == key and retry["validation_overlap_count"] == 1
        assert retry["validation_overlap_status"] == "known"
        assert legacy.read_bytes() == saved and len(list(directory.glob("*.json"))) == 3


def test_synthetic_overlap_keeps_exact_scope_and_pins_activation(tmp_path, capsys, platform, monkeypatch):
    import fcntl
    import os
    from pathlib import Path

    from test_v2_native_etf_cycle_plan import FIELDS, synthetic_release
    from test_v2_native_etf_cycles import cycle_args, grant_args, registration

    ws = tmp_path / "owner"
    assert initialize(ws, platform).returncode == 0
    publication, _ = synthetic_release(ws, capsys)

    def declare(name, fields):
        key = data_report(ws, capsys, *grant_args(publication, fields=fields))["grant_id"]
        build = data_report(ws, capsys, *registration(key, fields))["build_id"]
        return data_report(ws, capsys, *cycle_args(build, key, name=name))

    with no_payload(monkeypatch):
        assert declare("alpha", FIELDS)["validation_overlap_count"] == 0
        upgrade(ws, publish_skills(platform, "prajna-validation", "prajna-shadow"))
        # A competing activation cannot switch the pin at either atomic write.
        publications = []
        replace = os.replace

        def compete(source, destination):
            if Path(destination).parent.name == "native-etf":
                fd = os.open(ws / ".prajna", os.O_RDONLY)
                try:
                    with pytest.raises(BlockingIOError):
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    publications.append(True)
                finally:
                    os.close(fd)
            return replace(source, destination)

        monkeypatch.setattr(os, "replace", compete)
        assert declare("beta", FIELDS)["validation_overlap_count"] == 1
        assert declare("gamma", ("etf_close",))["validation_overlap_count"] == 0
        assert len(publications) == 2


def test_verified_upgrade_continues_same_cut_after_ordinary_expiry(tmp_path, capsys, platform, monkeypatch, operator):
    from datetime import UTC, datetime, timedelta

    from test_v2_etf_prepare import PRICES
    from test_v2_native_etf_cycle_plan import synthetic_release
    from test_v2_native_etf_cycles import cycle_args, grant_args, registration

    from prajna_core.data import etf_research_grants
    from prajna_core.data.etf_prepare import prepare_etf_discovery, preview_etf_discovery
    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path
    assert initialize(ws, platform).returncode == 0
    publication, _ = synthetic_release(ws, capsys, fields=PRICES)

    class LastWeek:
        @staticmethod
        def now(zone):
            return datetime.now(zone) - timedelta(days=7)

    with monkeypatch.context() as clock:
        clock.setattr(etf_research_grants, "datetime", LastWeek)
        yesterday = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        old = data_report(ws, capsys, *grant_args(publication, fields=PRICES, expires=yesterday))["grant_id"]
        build = data_report(ws, capsys, *registration(old, PRICES))["build_id"]
        original = data_report(ws, capsys, *cycle_args(build, old, name="original", warmup=0))
    previous = upgrade(ws, publish_skills(platform, "prajna-validation", "prajna-shadow"))
    preview = ("etf", "preview", "--strategy", "mix", "--template", "permanent", "--warmup", "2")
    options = dict(program="prajna-discovery", allowed=set())
    operator(*preview, **options, forbid_cycle_and_result=True, code=2)
    current = data_report(ws, capsys, *grant_args(publication, fields=PRICES))["grant_id"]
    automatic = operator(*preview, **options)
    assert automatic["boundary_source"] == "frozen" and automatic["development"] == original["development"][2:]
    assert old not in str(automatic) and current not in str(automatic)

    roots = resolve_workspace(ws)
    request = dict(name=automatic["name"], research_grant=current, warmup=2)
    with no_payload(monkeypatch):
        plan = preview_etf_discovery(roots, **request)
        assert plan["boundary_source"] == "frozen"
        assert plan["development"] == original["development"][2:]
        saved = previous.read_bytes()
        previous.write_bytes(saved + b" ")
        operator(*preview, **options, code=2)
        with pytest.raises(ValueError):
            prepare_etf_discovery(roots, **request)
        previous.write_bytes(saved)
        result = prepare_etf_discovery(roots, **request)
        assert result["cycle_id"] != original["cycle_id"]
        assert result["frozen_id"] == original["frozen_id"]
        assert result["development"] == plan["development"]
        assert result["validation_overlap_count"] == 1


def test_legacy_upgrader_unbound_link_does_not_block_current_frozen_study(tmp_path, capsys, platform, operator):
    from test_v2_etf_prepare import PRICES
    from test_v2_native_etf_cycle_plan import synthetic_release
    from test_v2_native_etf_cycles import cycle_args, grant_args, registration

    assert initialize(tmp_path, platform).returncode == 0
    upgrade(tmp_path, publish_skills(platform, "prajna-validation", "prajna-shadow"))
    active = tmp_path / ".prajna/workspace.json"
    legacy = json.loads(active.read_bytes())
    del legacy["previous_state_sha256"]
    active.write_text(json.dumps(legacy))

    publication, _ = synthetic_release(tmp_path, capsys, fields=PRICES)
    grant = data_report(tmp_path, capsys, *grant_args(publication, fields=PRICES))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant, PRICES))["build_id"]
    frozen = data_report(tmp_path, capsys, *cycle_args(build, grant, name="current", warmup=0))
    options = dict(program="prajna-discovery", allowed=set())
    listing = operator("etf", "resume", **options)
    assert listing["cycle_id"] == frozen["cycle_id"] and listing["runs"] == []
    preview = operator("etf", "preview", "--strategy", "mix", "--template", "permanent", "--warmup", "2", **options)
    assert preview["development"] == frozen["development"][2:]
    assert preview["validation_overlap_count"] is None
    assert preview["validation_overlap_status"] == "unknown"


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_legacy_upgrade_recovers_original_grant_without_backfill(tmp_path, capsys, platform, operator):
    from test_etf_study_locator import installed_locate
    from test_v2_etf_prepare import PRICES
    from test_v2_factor_fixed import record_workspace
    from test_v2_native_etf_cycle_plan import synthetic_release
    from test_v2_native_etf_cycles import cycle_args, grant_args, registration

    assert initialize(tmp_path, platform).returncode == 0
    publication, _ = synthetic_release(tmp_path, capsys, fields=PRICES)
    original = data_report(tmp_path, capsys, *grant_args(publication, fields=PRICES))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(original, PRICES))["build_id"]
    cycle = data_report(tmp_path, capsys, *cycle_args(build, original, name="original", warmup=0))
    previous = upgrade(tmp_path, publish_skills(platform, "prajna-validation", "prajna-shadow"))
    active = tmp_path / ".prajna/workspace.json"
    secure = json.loads(active.read_bytes())
    original_bytes = previous.read_bytes()

    options = dict(program="prajna-discovery", allowed=set())
    preview = ("etf", "preview", "--strategy", "mix", "--template", "permanent", "--warmup", "2")
    # A modern binding must not silently fall back if its digest disagrees.
    previous.write_bytes(original_bytes + b" ")
    operator("etf", "resume", **options, code=2, forbid_cycle_and_result=True)
    previous.write_bytes(original_bytes)

    secure.pop("previous_state_sha256")
    active.write_text(json.dumps(secure))
    before = active.read_bytes()
    # Another eligible grant without a cycle isn't a distinct run or consent request.
    data_report(tmp_path, capsys, *grant_args(publication, fields=PRICES))
    project = tmp_path / "ordinary-project"
    project.mkdir()
    locator = installed_locate(project, tmp_path, "--asset-count", "3")
    assert locator.returncode == 0, locator.stdout
    route = json.loads(locator.stdout)
    assert route["symbols"] == ["511260", "513300", "518880"]
    assert original not in str(route)
    listing = operator("etf", "resume", **options)
    assert listing["cycle_id"] == cycle["cycle_id"] and listing["runs"] == []
    plan = operator(*preview, **options)
    assert plan["name"] == cycle["name"] and plan["development"] == cycle["development"][2:]
    assert plan["validation_overlap_status"] == "unknown" and plan["validation_overlap_count"] is None
    assert active.read_bytes() == before and previous.read_bytes() == original_bytes

    # The previous-owner grant can resume personal Discovery, but cannot
    # authorize a Validation freeze or open cycles, results or market rows.
    refused = operator("freeze", "--strategy", "mix", "--run", "selected",
                       "--etf-cycle", cycle["cycle_id"], "--research-grant", original,
                       program="prajna-validation", allowed=set(), forbid_cycle_and_result=True, code=2)
    assert "belongs to another workspace" in refused["error"]

    # A copied grant cannot match a different physical workspace, even when
    # it points at the same data and uses the exact basket and original name.
    from shutil import copytree

    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    record_workspace(foreign, data=tmp_path / "PrajnaData")
    copytree(tmp_path / ".prajna/etf-research", foreign / ".prajna/etf-research")
    operator("etf", "resume", "--name", "original", workspace=foreign, **options, code=2,
             forbid_cycle_and_result=True)
    # A recoverable grant must remain revocable even without the setup digest.
    operator("revoke-etf-research", "--research-grant", original)
    operator("etf", "resume", **options, code=2)
    operator(*preview, **options, code=2)


def test_named_renewal_pins_older_original_instead_of_newest_alias(tmp_path, capsys, platform, monkeypatch, operator):
    from datetime import UTC, datetime, timedelta

    from test_v2_etf_prepare import PRICES
    from test_v2_native_etf_cycle_plan import synthetic_release
    from test_v2_native_etf_cycles import cycle_args, grant_args, registration

    from prajna_core.data import etf_research_grants

    assert initialize(tmp_path, platform).returncode == 0
    publication, _ = synthetic_release(tmp_path, capsys, fields=PRICES)

    class LastWeek:
        @staticmethod
        def now(zone):
            return datetime.now(zone) - timedelta(days=7)

    expired = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with monkeypatch.context() as clock:
        clock.setattr(etf_research_grants, "datetime", LastWeek)
        keyed = []
        for name in ("older", "newer"):
            key = data_report(tmp_path, capsys, *grant_args(publication, fields=PRICES, expires=expired))["grant_id"]
            build = data_report(tmp_path, capsys, *registration(key, PRICES))["build_id"]
            cut = data_report(tmp_path, capsys, *cycle_args(build, key, name=name, warmup=0))
            keyed.append((cut, key))
    (older, _), (newer, revoked) = keyed
    assert older["cycle_id"] != newer["cycle_id"] and older["frozen_id"] == newer["frozen_id"]
    data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", revoked)
    data_report(tmp_path, capsys, *grant_args(publication, fields=PRICES))
    options = dict(program="prajna-discovery", allowed=set())
    preview = ("etf", "preview", "--strategy", "mix", "--template", "permanent", "--warmup", "2")
    plan = operator(*preview, "--name", "older", **options)
    assert plan["development"] == older["development"][2:]
    operator(*preview, "--name", "newer", **options, code=2)
    operator(*preview, "--cycle", older["cycle_id"], **options, code=2)

    from prajna_core.data.etf_prepare import prepare_etf_discovery
    from prajna_core.workspace.roots import resolve_workspace

    upgrade(tmp_path, publish_skills(platform, "prajna-validation", "prajna-shadow"))
    active = data_report(tmp_path, capsys, *grant_args(publication, fields=PRICES))["grant_id"]
    # This independently proven new-generation binding intentionally uses
    # the same study name as the revoked older-generation alias.
    continued = prepare_etf_discovery(resolve_workspace(tmp_path), name="newer", research_grant=active,
                                      warmup=2, renew_from=older["cycle_id"])
    assert continued["frozen_id"] == older["frozen_id"]
    assert operator(*preview, "--name", "newer", **options)["name"] == "newer"
    assert operator("etf", "resume", "--name", "newer", **options)["cycle_id"] == continued["cycle_id"]
