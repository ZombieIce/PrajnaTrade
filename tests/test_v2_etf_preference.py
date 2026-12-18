"""Synthetic operator metadata only: no downloads, market payloads or CLI stubs."""
from argparse import Namespace
from datetime import UTC, datetime

import pytest
from test_v2_factor_fixed import record_workspace
from test_workspace_setup import platform  # noqa: F401

from prajna_core.data.etf_research_grants import (
    PORTFOLIO_DISCOVERY_FIELDS,
    permitted,
    record_grant,
    revoke,
)
from prajna_core.workspace import WorkspaceRoots

FUNDS = ["511260", "513300"]
UNTIL = "2099-01-01T00:00:00+00:00"
DAY = "2024-04-29"


def issue(roots, *, basket=FUNDS, version="a", remember=False, reuse=False, source="synthetic-baostock-sdk",
          purpose="historical_discovery", expiry=UNTIL):
    def inspect(roots, key, check):
        check()
        return ({"plan": {"etf_symbols": FUNDS, "interval": {"start": DAY, "end": DAY},
                          "data_kind": "synthetic", "archive_reference": "fixture-v1"}},
                {"shard": {"source": source, "license": {"reference": "fixture-v1",
                                                         "scope": "private_research_and_archive"}}}, {})
    return record_grant(roots, Namespace(
        research_purpose=purpose, symbols=basket, fields=list(PORTFOLIO_DISCOVERY_FIELDS),
        start=DAY, end=DAY, as_of=DAY + "T15:31:00+08:00", expires_at=None if reuse else expiry,
        etf_handoff_version=version * 64, allow_l3=True, confirm_source_until_revoked=False,
        remember_etf_discovery_preference=remember, reuse_etf_discovery_preference=reuse,
    ), inspect)


@pytest.fixture
def roots(tmp_path):
    record_workspace(tmp_path)
    return WorkspaceRoots(tmp_path, tmp_path/"PrajnaTrade", tmp_path/"PrajnaStrategies",
                          tmp_path/"PrajnaData", tmp_path/".venv")


def test_intent_required_then_register_and_reuse_exact_new_scope(roots):
    original = issue(roots, basket=FUNDS[:1])
    with pytest.raises(ValueError, match="preference"):
        issue(roots, reuse=True)
    root = issue(roots, basket=FUNDS[:1], remember=True)
    child = issue(roots, reuse=True, version="b")
    assert child["grant_id"] != root["grant_id"] != original["grant_id"]
    assert permitted(roots, original["grant_id"])["selection"]["symbols"] == FUNDS[:1]
    assert permitted(roots, child["grant_id"])["selection"]["symbols"] == FUNDS
    assert datetime.fromisoformat(child["expires_at"]) == datetime.fromisoformat(UNTIL)
    assert child["expires_at"] == root["expires_at"]
    assert issue(roots, reuse=True, version="b")["grant_id"] == child["grant_id"]
    revoke(roots, root["grant_id"])
    with pytest.raises(ValueError, match="revoked"):
        permitted(roots, child["grant_id"])
    with pytest.raises(ValueError, match="revoked"):
        issue(roots, reuse=True, version="c")


def test_source_owner_expiry_and_revoked_selection_not_silently_widened(roots, monkeypatch):
    from prajna_core.data import etf_research_grants as authority

    root = issue(roots, basket=FUNDS[:1], remember=True)
    with pytest.raises(ValueError, match="source"):
        issue(roots, reuse=True, version="b", source="paid")
    child = issue(roots, reuse=True, version="b")
    revoke(roots, child["grant_id"])
    with pytest.raises(ValueError, match="revoked"):
        issue(roots, reuse=True, version="b")
    class Expired:
        @staticmethod
        def now(zone):
            return datetime(2099, 1, 2, tzinfo=UTC).astimezone(zone)
    monkeypatch.setattr(authority, "datetime", Expired)
    with pytest.raises(ValueError, match="expired"):
        issue(roots, reuse=True, version="c")
    with pytest.raises(ValueError, match="expired"):
        permitted(roots, root["grant_id"])


def test_shared_archive_does_not_transfer_preference_and_other_uses_fail(roots, tmp_path):
    from shutil import copytree

    root = issue(roots, basket=FUNDS[:1], remember=True)
    assert root["grant_id"]
    with pytest.raises(ValueError, match="purpose"):
        issue(roots, reuse=True, purpose="system_replay")
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    record_workspace(other, data=roots.data)
    outsider = WorkspaceRoots(other, other/"PrajnaTrade", other/"PrajnaStrategies", roots.data, other/".venv")
    copytree(roots.state_path.parent/"etf-research", outsider.state_path.parent/"etf-research")
    with pytest.raises(ValueError, match="preference"):
        issue(outsider, reuse=True, version="b")


def test_verified_upgrade_reuses_origin_and_supports_revocation_after_upgrade(tmp_path, request):
    from test_v2_etf_grant_upgrade import upgrade
    from test_workspace_setup import initialize, publish_skills

    release = request.getfixturevalue("platform")
    assert initialize(tmp_path, release).returncode == 0

    from prajna_core.workspace import resolve_workspace

    roots = resolve_workspace(tmp_path)
    root = issue(roots, basket=FUNDS[:1], remember=True)
    upgrade(tmp_path, publish_skills(release, "prajna-validation", "prajna-shadow"))
    new_roots = resolve_workspace(tmp_path)
    child = issue(new_roots, reuse=True, version="b")
    assert child["workspace_ref"] != root["workspace_ref"]
    assert permitted(new_roots, child["grant_id"])["version_id"] == "b" * 64
    revoke(new_roots, root["grant_id"])
    with pytest.raises(ValueError, match="revoked"):
        permitted(new_roots, child["grant_id"])


@pytest.mark.usefixtures("isolated_market_roots")
def test_native_handoff_registration_and_product_build(roots, tmp_path, capsys):
    from test_v2_etf_field_evidence import DAY as SESSION
    from test_v2_etf_field_evidence import claim
    from test_v2_etf_research_build import create, source

    from prajna_core.data.etf_research_builds import manage_research_grants

    handoff = source(tmp_path, capsys, [claim()])
    args = Namespace(command="authorize-etf-research", research_purpose="historical_discovery",
                     etf_handoff_version=handoff["etf_handoff_version"], symbols=FUNDS[:1],
                     fields=list(PORTFOLIO_DISCOVERY_FIELDS), start=SESSION, end=SESSION,
                     as_of=SESSION + "T15:31:00+08:00", expires_at=UNTIL, allow_l3=True,
                     remember_etf_discovery_preference=True)
    root = manage_research_grants(roots, args)
    args.remember_etf_discovery_preference = False
    args.reuse_etf_discovery_preference = True
    args.expires_at = None
    args.symbols = FUNDS
    child = manage_research_grants(roots, args)
    assert child["grant_id"] != root["grant_id"]
    report = create(tmp_path, capsys, child["grant_id"], fields=("etf_close",), symbols=FUNDS[:1])
    assert report["build_id"] and not report["formal_validation_eligible"]
    revoke(roots, root["grant_id"])
    create(tmp_path, capsys, child["grant_id"], code=2)


def test_presence_reads_only_existing_grant_headers_not_validity_or_payload(roots):
    from prajna_core.data.etf_research_grants import has_etf_discovery_preference

    folder = roots.state_path.parent / "etf-research"
    assert not has_etf_discovery_preference(roots)
    assert not folder.exists()
    issue(roots)
    assert not has_etf_discovery_preference(roots)
    root = issue(roots, remember=True)
    revoke(roots, root["grant_id"])
    assert has_etf_discovery_preference(roots)
    (folder / root["grant_id"]).write_text("{}")
    with pytest.raises(ValueError, match="damaged"):
        has_etf_discovery_preference(roots)


def test_reuse_inherits_tighter_explicit_selection_limit_and_its_revocation(roots):
    shorter = "2080-01-01T00:00:00+00:00"
    issue(roots, basket=FUNDS[:1], remember=True)
    explicit = issue(roots, expiry=shorter, version="b")
    derived = issue(roots, reuse=True, version="c")
    assert datetime.fromisoformat(derived["expires_at"]) == datetime.fromisoformat(shorter)
    assert derived["preference"]["constraint"] == explicit["grant_id"]
    assert issue(roots, reuse=True, version="c")["grant_id"] == derived["grant_id"]
    assert permitted(roots, derived["grant_id"]) == {
        k: v for k, v in derived.items() if k not in {"status", "grant_id"}
    }
    revoke(roots, explicit["grant_id"])
    with pytest.raises(ValueError, match="revoked"):
        permitted(roots, derived["grant_id"])
    with pytest.raises(ValueError, match="revoked"):
        issue(roots, reuse=True, version="d")


def test_tighter_explicit_selection_prevents_reuse_of_wider_cached_grant(roots):
    wider = issue(roots, basket=FUNDS[:1], remember=True)
    cached = issue(roots, reuse=True, version="b")
    assert cached["expires_at"] == wider["expires_at"]

    shorter = issue(roots, expiry="2080-01-01T00:00:00+00:00", version="c")
    reused = issue(roots, reuse=True, version="b")
    assert reused["grant_id"] != cached["grant_id"]
    assert reused["expires_at"] == shorter["expires_at"]
    assert reused["preference"]["constraint"] == shorter["grant_id"]


def test_expired_exact_limit_does_not_block_distinct_selection(roots, monkeypatch):
    from prajna_core.data import etf_research_grants as authority

    issue(roots, basket=FUNDS[:1], remember=True)
    issue(roots, expiry="2080-01-01T00:00:00+00:00")
    inherited = issue(roots, reuse=True, version="b")

    class AfterShortLimit:
        @staticmethod
        def now(zone):
            return datetime(2080, 1, 2, tzinfo=UTC).astimezone(zone)

    monkeypatch.setattr(authority, "datetime", AfterShortLimit)
    with pytest.raises(ValueError, match="expired"):
        permitted(roots, inherited["grant_id"])
    with pytest.raises(ValueError, match="expired"):
        issue(roots, reuse=True, version="c")
    other = issue(roots, basket=FUNDS[:1], reuse=True, version="d")
    assert datetime.fromisoformat(other["expires_at"]) == datetime.fromisoformat(UNTIL)
    assert "constraint" not in other["preference"]
