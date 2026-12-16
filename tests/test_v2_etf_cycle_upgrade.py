"""Synthetic offline SDK rows at the personal ETF cycle and setup CLI boundaries."""

import json

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_v2_etf_grant_upgrade import upgrade
from test_v2_etf_history import END, FUNDS, START, history
from test_v2_etf_history import transfers as transfers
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
