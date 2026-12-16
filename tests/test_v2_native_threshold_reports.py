"""Local named #392 reports never grant access to their source or protected rows."""

import json

import pytest
from cli_helpers import data_report
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_native_threshold import bind
from test_v2_observed_discovery import MACOS

pytestmark = [pytest.mark.usefixtures("isolated_market_roots"), pytest.mark.isolation, MACOS]


def test_named_run_reopens_and_exports_without_market_read(tmp_path, capsys, operator):  # noqa: F811
    args, _, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    request = (*args, "--run", "first_compare")
    run = operator(*request, program="prajna-discovery")
    assert run["run_name"] == "first_compare"
    assert [c["variant"] for c in run["candidates"]] == ["threshold_05", "threshold_10", "threshold_15", "threshold_20"]
    assert run["benchmark"]["variant"] == "monthly_equal_weight"
    reopened = operator(*request, "--resume", program="prajna-discovery", allowed=set())
    assert reopened == run
    export = operator(*request, "--export", program="prajna-discovery", allowed=set())
    assert export["research_identity"] == run["research_identity"]
    assert export["strategy_id"] == run["strategy_id"]
    assert export["source"] == run["source"][0] == "synthetic-baostock-sdk"
    assert export["cost_model"] == {"kind": "flat_bps", "transaction_cost_bps": 0, "slippage_bps": 0}
    assert len(export["portfolios"]) == 5 and "raw_price_return" in export["portfolios"][0]["metrics"]
    raw = json.dumps(export)
    assert not any(k in raw for k in ("511260", "equity_curve", "opening_evidence", "system_receipts",
                                      "strategy_state", "order_attempts", "2024-04-04", "version_id", "cycle_id",
                                      "archive_reference", str(tmp_path)))
    # Reuse must be explicit; a second new report never overwrites the first.
    operator(*request, program="prajna-discovery", code=2)
    assert operator(*request, "--resume", program="prajna-discovery", allowed=set()) == run


def test_revoked_grant_denies_before_reopening_result(tmp_path, capsys, monkeypatch):
    from prajna_core.data import etf_threshold_reports
    from prajna_core.discovery import main

    args, cycle, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    request = [*args, "--run", "first_compare", "--workspace", str(tmp_path)]
    assert main(request) == 0
    capsys.readouterr()
    data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", args[-1])

    def deny(*_args, **_kwargs):
        pytest.fail("A revoked request reached the private report read")

    monkeypatch.setattr(etf_threshold_reports, "read_local_packet", deny)
    for mode in ("--resume", "--export"):
        assert main([*request, mode]) == 2
        result = json.loads(capsys.readouterr().out)
        assert "rendered" not in result and "candidates" not in result and cycle["cycle_id"] not in str(result)


def test_partial_report_can_resume_but_corruption_cannot(tmp_path, capsys, operator):  # noqa: F811
    from test_v2_etf_field_evidence import FUNDS
    from test_v2_native_etf_cycle_plan import SESSIONS

    from prajna_core.data.market_versions import read_daily_version_header
    from prajna_core.discovery import main

    late = {(s, day, "etf_open"): {"lower": "15:30:00"} for s in FUNDS for day in SESSIONS[:10]}
    args, cycle, acquisitions = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a), overrides=late)
    allowed = {
        p["sha256"] for source in acquisitions
        for p in read_daily_version_header(tmp_path / "PrajnaData", source["version_id"])["partitions"]
        if p["table"] in {"daily", "status"} and p["date"] in cycle["development"]
    }
    request = (*args, "--run", "partial_report")
    report = operator(*request, program="prajna-discovery", allowed=allowed, code=3)
    assert report["status"] == "partial"
    reopened = operator(*request, "--resume", program="prajna-discovery", allowed=set(), code=3)
    assert reopened == report
    export = operator(*request, "--export", program="prajna-discovery", allowed=set(), code=3)
    assert all(p["failed_attempt_count"] == 4 for p in export["portfolios"])
    trial = tmp_path / ".prajna/etf-threshold-reports" / cycle["cycle_id"] / "partial_report"
    path = trial / "comparison.json"
    assert path.stat().st_mode & 0o777 == (trial / "authority.json").stat().st_mode & 0o777 == 0o600
    broken = json.loads(path.read_bytes())
    broken["strategy_id"] = "corrupted"
    path.write_text(json.dumps(broken), encoding="utf-8")
    assert main([*request, "--workspace", str(tmp_path), "--resume"]) == 2
    response = json.loads(capsys.readouterr().out)
    assert "candidates" not in response


def test_synthetic_cannot_be_reported_as_real_l3(tmp_path, capsys, operator):  # noqa: F811
    args, _, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    report = operator(*args, "--l3-price-replay", "--run", "cannot_relabel", program="prajna-discovery", code=2)
    assert report["status"] == "blocked" and "candidates" not in report


def test_generic_and_granted_reports_use_disjoint_run_namespaces(tmp_path, capsys, operator):  # noqa: F811
    from test_dev_projection import full_interval, materialize

    args, _, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    name = "etf-thresholds"
    trial = (*args, "--run", name)
    authorized_report = operator(*trial, program="prajna-discovery")
    projection = materialize(tmp_path / "PrajnaData/dev_snapshots", full_interval(20)).projection
    script = tmp_path / "research.py"
    script.write_text("print('local synthetic ordinary run')\n", encoding="utf-8")
    ordinary = operator("run", "--dev-snapshot", projection.dev_snapshot_id, "--run", name,
                        "--script", script, program="prajna-discovery")
    assert ordinary["stdout"].strip() == "local synthetic ordinary run"
    catalog = operator("runs", "--strategy", "etf_daily", "--run", name, program="prajna-discovery")
    assert not catalog["runs"]
    assert operator(*trial, "--resume", program="prajna-discovery", allowed=set()) == authorized_report


def test_report_summary_refuses_unrecognized_or_mistyped_nested_metrics(tmp_path, capsys):
    from copy import deepcopy
    from hashlib import sha256

    from prajna_core.discovery import main

    args, cycle, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    request = [*args, "--run", "schema_trial", "--workspace", str(tmp_path)]
    assert main(request) == 0
    capsys.readouterr()
    trial = tmp_path / ".prajna/etf-threshold-reports" / cycle["cycle_id"] / "schema_trial"
    path, authority = trial / "comparison.json", trial / "authority.json"
    original = json.loads(path.read_bytes())
    pin = json.loads(authority.read_bytes())
    for section, key, value in (
        ("metrics", "dummy_unknown_key", "fictional private-value"),
        ("metrics", "turnover", {"dummy_nested": "fictional private-value"}),
        ("options", "slippage_bps", ["fictional private-value"]),
        ("report", "source", ["baostock-public-daily"]),
    ):
        invented = deepcopy(original)
        target = {"metrics": invented["candidates"][0]["metrics"], "options": invented["options"], "report": invented}
        target[section][key] = value
        raw = json.dumps(invented).encode()
        path.write_bytes(raw)
        # Even a matching test-only pin does not relax the typed export schema.
        authority.write_text(json.dumps({**pin, "checksum": sha256(raw).hexdigest()}), encoding="utf-8")
        for mode in ("--resume", "--export"):
            assert main([*request, mode]) == 2
            response = json.loads(capsys.readouterr().out)
            assert response["status"] == "blocked"
            assert "fictional private-value" not in str(response)
