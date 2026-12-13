"""Synthetic, licensed snapshot imports through operator CLI; no external network."""

import json
from hashlib import sha256

import pytest
from cli_helpers import assert_hex, data_report, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

EXAMPLES = repo_root() / "examples/init-packs"
CATALOG = EXAMPLES / "synthetic.json"


def test_selected_offline_initialization_and_pinned_readback(tmp_path):
    result = module_cli(
        "prajna_core.data",
        "init-packs",
        "--workspace",
        tmp_path,
        "--catalog",
        CATALOG,
        "--pack",
        "daily",
        env=offline_env(tmp_path),
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["profile"] == "selected" and report["data_kind"] == "synthetic"
    assert report["estimate"]["input_bytes"] == (EXAMPLES / "daily.json").stat().st_size
    assert [json.loads(line)["event"] for line in result.stderr.splitlines()] == [
        "estimate",
        "pack",
    ]
    assert list(report["packs"]) == ["daily"]
    (shard,) = report["packs"]["daily"]
    assert shard["status"] == "recorded" and "source_assurance" not in shard
    assert shard["available_through"] == "2026-11-26"
    assert shard["latest_settled"] == "2026-11-27"
    assert shard["first_observation"] == "2026-11-25"
    assert shard["missing_sessions"] == 1
    assert_hex(shard["version_id"])
    follow = module_cli(
        "prajna_core.data",
        "version",
        "--workspace",
        tmp_path,
        "--version",
        shard["version_id"],
        env=offline_env(tmp_path),
        cwd=tmp_path,
    )
    display = json.loads(follow.stdout)
    assert display["source"] == "synthetic-daily"
    assert display["source_assurance"] == "declaration_only"


def _run(root, capsys, *args, catalog=CATALOG, code=0):
    return data_report(root, capsys, "init-packs", "--catalog", catalog, *args, code=code)


def test_standard_and_full_publish_independent_versioned_evidence(tmp_path, capsys):
    standard = _run(tmp_path, capsys)
    assert list(standard["packs"]) == ["daily", "etf", "universe"]
    assert standard["packs"]["etf"][0]["available_through"] == "2026-11-25"
    (universe,) = standard["packs"]["universe"]
    assert universe["schema"] == "cn-fields-v1" and universe["units"]["total_shares"] == "shares"
    assert universe["counts"]["observations"] == 2
    version = data_report(tmp_path, capsys, "version", "--version", universe["version_id"])
    assert version["package_sha256"] == universe["package_sha256"]
    full = _run(tmp_path, capsys, "--profile", "full")
    assert set(full["packs"]) == {
        "daily",
        "etf",
        "universe",
        "financial",
        "industry",
        "index",
        "actions",
        "nav",
    }
    for name, (item,) in full["packs"].items():
        assert item["source"] == "synthetic-" + name
        assert item["data_kind"] == "synthetic" and item["formal_validation_eligible"] is False
        assert item["status"] == "recorded"
        if name in standard["packs"]:
            assert item["version_id"] == standard["packs"][name][0]["version_id"]


def _files(tmp_path):
    import shutil

    shutil.copytree(EXAMPLES, tmp_path / "files")
    return tmp_path / "files" / "synthetic.json", json.loads(CATALOG.read_bytes())


def _source(plan, name):
    return plan["packs"][name][0]["sources"][0]


def _capture(path, payload, name):
    payload["source"] = name
    raw = json.dumps(payload).encode()
    (path.parent / (name + ".json")).write_bytes(raw)
    return {
        "source": name,
        "sha256": sha256(raw).hexdigest(),
        "bytes": len(raw),
        "file": name + ".json",
    }


def test_quarantined_wrong_units_and_wrong_scope_then_complete_same_convention_backup(
    tmp_path, capsys
):
    path, plan = _files(tmp_path)
    payload = json.loads((EXAMPLES / "daily.json").read_bytes())
    malformed = _capture(
        path, {**payload, "units": {**payload["units"], "volume": "lots"}}, "wrong-units"
    )
    shifted = _capture(
        path, {**payload, "calendar": {**payload["calendar"], "2026-11-29": []}}, "wrong-interval"
    )
    plan["packs"]["daily"][0]["sources"][:0] = [malformed, shifted]
    del plan["packs"]["financial"]
    _source(plan, "index")["sha256"] = "a" * 64
    path.write_text(json.dumps(plan))
    report = _run(tmp_path, capsys, "--profile", "full", catalog=path, code=3)
    assert report["status"] == "partial"
    (daily,) = report["packs"]["daily"]
    assert daily["source"] == "synthetic-daily" and daily["fallback"] is True
    assert [a["status"] for a in daily["attempts"]] == ["quarantined", "quarantined", "accepted"]
    assert daily["attempts"][0]["source"] == "wrong-units"
    assert daily["attempts"][1]["reason"] == "Snapshot scope mismatch"
    assert report["packs"]["financial"][0]["reason"] == "no_source"
    (bad,) = report["packs"]["index"]
    assert "version_id" not in bad and bad["attempts"][0]["status"] == "quarantined"
    assert report["packs"]["nav"][0]["status"] == "recorded"
    assert_hex(report["receipt_id"])
    from prajna_core.data.market_versions import read_pack_receipt

    assert (
        read_pack_receipt(tmp_path / "PrajnaData", report["receipt_id"])["packs"] == report["packs"]
    )


def test_loopback_collector_bounded_retries_source_pause_and_offline_reuse(tmp_path, capsys):
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    path, plan = _files(tmp_path)
    for name in ["daily", "etf", "universe", "financial", "industry"]:
        entry = _source(plan, name)
        entry["file"] = None
    _source(plan, "financial")["source"] = "synthetic-universe"
    path.write_text(json.dumps(plan))
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            name = self.path.split("/")[1]
            calls.append(name)
            if name == "synthetic-daily" and calls.count(name) == 1:
                return self.send_error(503)
            if name == "synthetic-universe":
                return self.send_error(429)
            if name == "synthetic-industry":
                return self.send_error(302)
            if name == "synthetic-etf":
                time.sleep(2)
                return
            data = (EXAMPLES / "daily.json").read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            report = _run(
                tmp_path,
                capsys,
                "--profile",
                "full",
                "--collector-port",
                str(server.server_port),
                "--timeout",
                "0.25",
                catalog=path,
                code=3,
            )
        finally:
            server.shutdown()
            thread.join()
    assert calls == ["synthetic-daily"] * 2 + ["synthetic-etf"] * 3 + [
        "synthetic-universe",
        "synthetic-industry",
    ]
    packs = report["packs"]
    assert packs["daily"][0]["attempts"][0]["backoff_seconds"] == [0.1]
    assert packs["etf"][0]["attempts"][0]["reason"] == "timeout"
    assert packs["universe"][0]["attempts"][0]["reason"] == "rate_limited"
    assert packs["financial"][0]["attempts"][0]["reason"] == "source_paused"
    assert packs["industry"][0]["attempts"][0]["status"] == "quarantined"
    assert packs["nav"][0]["status"] == "recorded"
    offline = _run(tmp_path, capsys, "--pack", "daily", catalog=path)
    assert offline["packs"]["daily"][0]["version_id"] == packs["daily"][0]["version_id"]
    assert offline["packs"]["daily"][0]["attempts"][0]["reused"] is True


def test_preview_does_not_read_sources_or_create_data_and_discovery_cannot_dispatch(
    tmp_path, capsys
):
    path, plan = _files(tmp_path)
    _source(plan, "daily")["file"] = None
    path.write_text(json.dumps(plan))
    preview = _run(tmp_path, capsys, "--preview", "--pack", "daily", catalog=path)
    assert preview["status"] == "planned"
    assert preview["estimate"]["collector_request_limit"] == 3
    assert preview["requested"] == ["daily"]
    assert preview["history_targets"]["daily"] == "2010-01-01"
    assert "receipt_id" not in preview
    forbidden = module_cli(
        "prajna_core.discovery",
        "init-packs",
        "--workspace",
        tmp_path,
        "--catalog",
        path,
        env=offline_env(tmp_path),
        cwd=tmp_path,
    )
    assert forbidden.returncode == 2 and not forbidden.stdout
    assert not (tmp_path / "PrajnaData").exists()


def test_licensed_fields_independent_cutoffs_and_invalid_convention_per_shard(tmp_path, capsys):
    path, plan = _files(tmp_path)
    payload = json.loads((EXAMPLES / "financial.json").read_bytes())
    payload["observations"][1].update(date="2026-11-26", available_at="2026-11-26T18:00:00+08:00")
    entry = _capture(path, payload, "another")
    (shard,) = plan["packs"]["financial"]
    other = _capture(path, {**payload, "convention": "quarter-only"}, "incompatible")
    plan["packs"]["financial"] = [{**shard, "sources": [other]}, {**shard, "sources": [entry]}]
    path.write_text(json.dumps(plan))
    report = _run(tmp_path, capsys, "--pack", "financial", catalog=path, code=3)
    rejected, valid = report["packs"]["financial"]
    assert rejected["attempts"][0]["status"] == "quarantined"
    assert valid["field_cutoffs"]["total_assets"] == "2026-11-25"
    assert valid["field_cutoffs"]["net_profit"] == "2026-11-26"
    from prajna_core.data.market_versions import read_field_version

    meta, rows = read_field_version(tmp_path / "PrajnaData", valid["version_id"])
    assert meta["convention"] == "consolidated-ytd-v1"
    assert rows["observations"][-1]["value"] == "-200"


def test_actions_captured_eastmoney_page_is_checked_per_ten_shares_before_publish(tmp_path, capsys):
    path, plan = _files(tmp_path)
    payload = json.loads((EXAMPLES / "actions.json").read_bytes())
    payload["evidence"] = {
        "code": 0,
        "success": True,
        "result": {
            "pages": 1,
            "count": 1,
            "data": [
                {
                    "SECURITY_CODE": "000066",
                    "PRETAX_BONUS_RMB": "0.05",
                    "EX_DIVIDEND_DATE": "2026-11-25",
                    "NOTICE_DATE": "2026-11-20",
                },
            ],
        },
    }
    (shard,) = plan["packs"]["actions"]
    shard["sources"] = [_capture(path, payload, "eastmoney-dividend")]
    path.write_text(json.dumps(plan))
    result = _run(tmp_path, capsys, "--pack", "actions", catalog=path)
    assert result["packs"]["actions"][0]["source"] == "eastmoney-dividend"
    payload["observations"][0]["value"] = "0.05"
    shard["sources"] = [_capture(path, payload, "eastmoney-dividend")]
    path.write_text(json.dumps(plan))
    failed = _run(tmp_path, capsys, "--pack", "actions", catalog=path, code=3)
    assert failed["packs"]["actions"][0]["attempts"][0]["status"] == "quarantined"


def test_rejection_keeps_other_licensed_versions_and_does_not_relabel_or_escape(tmp_path, capsys):
    path, plan = _files(tmp_path)
    first = _run(tmp_path, capsys, "--pack", "daily", catalog=path)
    original = first["packs"]["daily"][0]["version_id"]
    payload = json.loads((EXAMPLES / "daily.json").read_bytes())
    payload["license"]["scope"] = "display_only"
    _source(plan, "daily").update(_capture(path, payload, "no-archive"))
    _source(plan, "nav")["file"] = "../nav.json"
    payload = json.loads((EXAMPLES / "etf.json").read_bytes())
    payload["data_kind"] = "real"
    _source(plan, "etf").update(_capture(path, payload, "mismatched"))
    path.write_text(json.dumps(plan))
    failed = _run(tmp_path, capsys, "--profile", "full", catalog=path, code=3)
    assert failed["packs"]["nav"][0]["reason"] == "invalid_shard"
    for key in ["daily", "etf"]:
        assert failed["packs"][key][0]["attempts"][0]["status"] == "quarantined"
    assert failed["packs"]["universe"][0]["status"] == "recorded"
    assert data_report(tmp_path, capsys, "version", "--version", original)["source"] == "synthetic-daily"


def test_market_init_rejects_workspace_metadata_before_writing(tmp_path, capsys):
    for directory in (".prajna", ".prajna/other", "other/../lake"):
        result = _run(tmp_path, capsys, "--pack", "daily", "--data-root", directory, code=2)
        assert result["status"] == "error"
        assert not list(tmp_path.iterdir())
