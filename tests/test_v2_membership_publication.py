"""Offline whole-snapshot publication; a roster is not an index certificate."""

import json
from hashlib import sha256

import pytest
from cli_helpers import assert_hex, data_report, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
SAMPLE = repo_root() / "examples/membership-synthetic.json"


def _source(root, capsys, packet=None):
    path = root / "input"
    path.write_bytes(SAMPLE.read_bytes() if packet is None else json.dumps(packet).encode())
    pin = sha256(path.read_bytes()).hexdigest()
    out = data_report(root, capsys, "import-membership", "--file", path, "--sha256", pin)
    path.unlink()
    assert out["snapshot_id"] == pin
    return ("--membership-snapshot", pin, "--input-source", out["source"],
            "--expect-data-kind", out["data_kind"], "--archive-reference", out["license"]["reference"])


def _publish(root, capsys, name, args):
    opts = ("init-packs", "--pack", name, *args)
    preview = data_report(root, capsys, *opts, "--preview")
    assert preview["status"] == "planned" and preview["requests"] == 0
    assert "membership_version" not in preview
    return data_report(root, capsys, *opts, "--execute", "--confirm-private-archive", preview["plan_id"])


def _read(root, capsys, name, version, *options, code=0):
    return data_report(root, capsys, "init-packs", "--pack", name, "--membership-version", version,
                       "--offline", *options, code=code)


def test_two_independent_types_share_bytes_but_not_approval_or_members(tmp_path, capsys):
    args = _source(tmp_path, capsys)
    idx, sec = [_publish(tmp_path, capsys, name, args) for name in ("index", "industry")]
    assert idx["membership_version"] != sec["membership_version"] and idx["plan_id"] != sec["plan_id"]
    for pack, result in (("index", idx), ("industry", sec)):
        assert result["status"] == "recorded" and result["snapshot_id"] == args[1]
        assert result["pack"] == pack and result["data_kind"] == "synthetic"
        assert result["source_assurance"] == "declaration_only" and result["requests"] == 0
        assert not result["decision_ready"] and not result["formal_validation_eligible"]
        assert not result["profile_complete"] and not result["coverage_verified"] and result["reliable_start"] is None
        assert "members" not in result and "'600083'" not in str(result) and "旧行业" not in str(result)
        assert_hex(result["membership_version"])
        assert _publish(tmp_path, capsys, pack, args) == result
        assert _read(tmp_path, capsys, pack, result["membership_version"]) == result
    assert set(idx["series"]) == {"hs300", "sz50", "zz500"}
    assert idx["series"]["hs300"]["last_query"] == "2024-05-06"
    assert idx["series"]["hs300"]["last_update"] == "2024-04-30"
    assert idx["series"]["hs300"]["date_only_availability"] == 1
    assert idx["series"]["hs300"]["short_rosters"] == 2
    assert idx["series"]["sz50"]["unknown_availability"] == idx["series"]["sz50"]["unknown_effective"] == 1
    assert list(sec["series"]) == ["industry"] and sec["series"]["industry"]["unknown_taxonomy_version"] == 1


def test_consumer_and_diagnosis_verify_only_the_exact_pack_and_source(tmp_path, capsys):
    from prajna_core.data.membership_publication import read_membership_publication

    args = _source(tmp_path, capsys)
    index = _publish(tmp_path, capsys, "index", args)
    version = index["membership_version"]
    root = tmp_path / "PrajnaData"
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    checked, history = read_membership_publication(root, version, pack="index")
    assert checked == index and {r["series"] for r in history["snapshots"]} == set(index["series"])
    with pytest.raises(ValueError):
        read_membership_publication(root, version, pack="industry")
    opts = ("diagnose", "--membership-version", version, "--fields", "index_members")
    info = data_report(tmp_path, capsys, *opts, "--purpose", "review")
    assert info["quality_scope"] == "whole_snapshot_inventory_only" and info["publication"] == index
    assert not info["decision_ready"] and not info["formal_validation_eligible"]
    for extra in ((), ("--purpose", "decision"), ("--symbols", "600083", "--purpose", "review"),
                  ("--start", "2024-04-29", "--end", "2024-04-30", "--purpose", "review")):
        data_report(tmp_path, capsys, *opts, *extra, code=2)
    data_report(tmp_path, capsys, "diagnose", "--membership-version", version, "--fields", "industry",
                "--purpose", "review", code=2)
    _read(tmp_path, capsys, "industry", version, code=2)
    _read(tmp_path, capsys, "index", args[1], code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
    copy = tmp_path / "copy"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", copy)
    assert _read(tmp_path, capsys, "index", version, "--data-root", copy) == index


def test_unavailable_snapshot_does_not_publish_another_receipt_or_pass_maintenance(tmp_path, capsys):
    args = _source(tmp_path, capsys)
    index = _publish(tmp_path, capsys, "index", args)
    file = tmp_path / "PrajnaData" / "market_data" / "universe_sources" / args[1][:2] / args[1]
    raw = file.read_bytes()
    file.unlink()
    for missing in (True, False):
        if not missing:
            file.write_bytes(raw + b" ")
        _read(tmp_path, capsys, "index", index["membership_version"], code=2)
        data_report(tmp_path, capsys, "init-packs", "--pack", "industry", *args, "--preview", code=2)
        data_report(tmp_path, capsys, "storage", "space", code=2)
        assert missing == (not file.exists())
    file.write_bytes(raw)
    assert _read(tmp_path, capsys, "index", index["membership_version"]) == index


def test_legacy_unconfirmed_origins_remain_individually_readable_but_not_publishable(tmp_path, capsys):
    packet = json.loads(SAMPLE.read_bytes())
    for change in (
        {"source": "unverified"}, {"source": "QUARANTINED"},
        {"source": "licensed", "data_kind": "replay"},
        {"source": "INVENTED-INDEX-AND-INDUSTRY", "data_kind": "real",
         "license": dict(packet["license"], reference="replay-id")},
        {"source": "licensed", "data_kind": "real", "collected_at": "2099-01-01T12:00:00+08:00",
         "license": dict(packet["license"], reference="replay-id")},
    ):
        args = _source(tmp_path, capsys, {**packet, **change})
        data_report(tmp_path, capsys, "init-packs", "--pack", "industry", *args, "--preview", code=2)
    replay = dict(packet, source="local", data_kind="replay", license=dict(packet["license"], reference="replay-id"))
    refs = _source(tmp_path, capsys, replay)
    result = _publish(tmp_path, capsys, "industry", refs)
    assert result["source_assurance"] == "declaration_only" and not result["coverage_verified"]
    assert _read(tmp_path, capsys, "industry", result["membership_version"]) == result


def test_empty_family_incomplete_series_and_cross_approval(tmp_path, capsys):
    args = _source(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_bytes())
    packet["snapshots"] = packet["snapshots"][:1]
    sparse = _source(tmp_path, capsys, packet)
    result = _publish(tmp_path, capsys, "index", sparse)
    assert result["missing_series"] == ["sz50", "zz500"]
    assert result["series"]["hs300"]["short_rosters"] == 1
    cmd = ("init-packs", "--pack", "index")
    preview = data_report(tmp_path, capsys, *cmd, *args, "--preview")
    confirm = ("--execute", "--confirm-private-archive", preview["plan_id"])
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    for options in (
        ("industry", *sparse, "--preview"), ("industry", *args, *confirm),
        ("index", *sparse, *confirm), ("index", *args, "--execute"), ("index", *args, "--offline"),
        ("index", *args, "--preview", "--collector-port", 9999),
        ("index", *args[:-1], "other", "--preview"), ("index", *args[:-3], "replay", *args[-2:], "--preview"),
        ("index", *args, "--share-event-versions", "a" * 64, "--preview"),
    ):
        data_report(tmp_path, capsys, "init-packs", "--pack", *options, code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before


def test_full_roster_length_cannot_certify_historical_coverage_or_unknown_clocks(tmp_path, capsys):
    from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt

    packet = json.loads(SAMPLE.read_bytes())
    sz50 = next(r for r in packet["snapshots"] if r["series"] == "sz50")
    packet["snapshots"] = [dict(sz50, members=[str(600000 + i) for i in range(50)])]
    args = _source(tmp_path, capsys, packet)
    pub = _publish(tmp_path, capsys, "index", args)
    assert pub["series"]["sz50"]["short_rosters"] == 0
    assert pub["series"]["sz50"]["unknown_effective"] == 1
    assert not pub["coverage_verified"]
    root = tmp_path / "PrajnaData"
    receipt = read_pack_receipt(root, pub["membership_version"])
    for tampered in ({"coverage_verified": True}, {"decision_ready": True}, {"source": "other"},
                     {"pack": "industry"}, {"plan_id": "a" * 64}):
        other = archive_pack_receipt(root, {**receipt, **tampered})
        _read(tmp_path, capsys, tampered.get("pack", "index"), other, code=2)
    assert _read(tmp_path, capsys, "index", pub["membership_version"]) == pub
