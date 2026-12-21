"""Owner-side legacy revocation is independent of unrelated market metadata."""

import json
import shutil
from pathlib import Path

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_v2_etf_field_evidence import claim
from test_v2_etf_research_build import create, issue, source
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import synthetic_release
from test_v2_native_etf_cycles import cycle_args, grant_args, registration

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_owner_can_revoke_when_unrelated_cycle_record_is_damaged(tmp_path, capsys, monkeypatch):
    owner, other = tmp_path / "owner", tmp_path / "other"
    owner.mkdir(mode=0o700)
    other.mkdir(mode=0o700)
    lake = owner / "PrajnaData"
    record_workspace(owner)
    record_workspace(other, data=lake)
    publication, _ = synthetic_release(owner, capsys)
    scoped = grant_args(publication)
    cycle_grant = data_report(owner, capsys, *scoped)["grant_id"]
    cycle_build = data_report(owner, capsys, *registration(cycle_grant))["build_id"]
    data_report(owner, capsys, *cycle_args(cycle_build, cycle_grant))
    target = issue(owner, capsys, source(owner, capsys, [claim()]))
    build = create(owner, capsys, target)["build_id"]
    read = ("read-build", "--build", build, "--research-grant", target)
    assert data_report(owner, capsys, *read)["observations"]

    records = Path(".prajna/etf-research")
    shutil.copytree(owner / records, other / records)
    target_path = owner / records / target
    untouched = (owner / records / cycle_grant, other / records / target)
    originals = {item: item.read_bytes() for item in (*untouched, target_path)}
    cycle, = (lake / "market_data/daily_cycles/native-etf").glob("*.json")
    original_cycle = cycle.read_bytes()
    damaged_cycle = original_cycle[: len(original_cycle) // 2]
    cycle.write_bytes(damaged_cycle)
    revoke_args = ("revoke-etf-research", "--research-grant")
    missing = "0" * 64
    with no_payload(monkeypatch):
        data_report(owner, capsys, *read, code=2)
        data_report(owner, capsys, *scoped, code=2)
        with monkeypatch.context() as patch:
            original_open = Path.open

            def guarded(path, *args, **kwargs):
                if path == cycle:
                    pytest.fail("Revocation read an unrelated research cycle")
                return original_open(path, *args, **kwargs)

            patch.setattr(Path, "open", guarded)
            for ws, grant in ((owner, missing), (other, target)):
                refused = data_report(ws, capsys, *revoke_args, grant, code=2)
                assert "grant_id" not in refused
            assert not (owner / records / missing).exists()
            assert all(item.read_bytes() == raw for item, raw in originals.items())
            assert data_report(owner, capsys, *revoke_args, target) == {
                "status": "completed", "scope": "etf_research_grant_revocation",
                "data_kind": "synthetic", "grant_id": target,
            }
        assert cycle.read_bytes() == damaged_cycle
        assert json.loads(target_path.read_bytes()) == {**json.loads(originals[target_path]), "revoked": True}
        assert all(item.read_bytes() == originals[item] for item in untouched)
        cycle.write_bytes(original_cycle)
        assert "expired or revoked" in data_report(owner, capsys, *read, code=2)["error"]
