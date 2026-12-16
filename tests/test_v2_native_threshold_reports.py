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
    assert len(export["portfolios"]) == 5 and "raw_price_return" in export["portfolios"][0]["metrics"]
    raw = json.dumps(export)
    assert not any(k in raw for k in ("511260", "equity_curve", "opening_evidence", "system_receipts",
                                      "strategy_state", "order_attempts", str(tmp_path)))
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
    path = tmp_path / "PrajnaData/research_runs/etf-thresholds" / cycle["cycle_id"] / "partial_report.json"
    assert path.stat().st_mode & 0o777 == 0o600
    broken = json.loads(path.read_bytes())
    broken["report"]["strategy_id"] = "corrupted"
    path.write_text(json.dumps(broken), encoding="utf-8")
    assert main([*request, "--workspace", str(tmp_path), "--resume"]) == 2
    response = json.loads(capsys.readouterr().out)
    assert "candidates" not in response


def test_synthetic_cannot_be_reported_as_real_l3(tmp_path, capsys, operator):  # noqa: F811
    args, _, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    report = operator(*args, "--l3-price-replay", "--run", "cannot_relabel", program="prajna-discovery", code=2)
    assert report["status"] == "blocked" and "candidates" not in report
