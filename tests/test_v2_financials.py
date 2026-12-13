"""#236: operator filing checks only. All values and evidence are invented."""

import json

import pytest
from cli_helpers import module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
SAMPLE = repo_root() / "examples/financials-synthetic.json"


def _run(tmp_path, cutoff, *args, sample=SAMPLE, code=0):
    run = module_cli(
        "prajna_core.data",
        "financials",
        "--sample",
        sample,
        "--period",
        "2023-12-31",
        "--as-of",
        cutoff,
        *args,
        cwd=tmp_path,
        env=offline_env(tmp_path),
    )
    assert run.returncode == code, run.stderr or run.stdout
    return json.loads(run.stdout)


def test_publication_day_and_holiday_do_not_release_a_date_only_filing(tmp_path):
    for day in ("2024-04-29", "2024-04-30", "2024-05-05"):
        report = _run(tmp_path, day + "T15:31:00+08:00")
        assert report["data_kind"] == "synthetic" and not report["formal_validation_eligible"]
        assert report["symbols"]["600083"]["reason"] == "no_public_version"
        assert report["symbols"]["600083"]["fields"] == {}
        assert "1200.50" not in json.dumps(report)
        assert report["symbols"]["600519"]["fields"]["total_assets"]["value"] == "5000"
    result = _run(tmp_path, "2024-05-06T01:30:00Z")["symbols"]["600083"]
    assert result["announcement"] == "2024-04-30"
    assert result["available_at"] == "2024-05-06T09:30:00+08:00"
    assert result["tier"] == "reconstructed_pit"
    assert result["reason"] == "revision_coverage_unverified"
    assert result["fields"]["total_assets"] == {
        "value": "1200.50",
        "unit": "CNY",
        "statement": "balance_sheet",
        "basis": "instant",
    }
    assert result["fields"]["revenue"]["value"] == "600"
    assert result["fields"]["operating_cash_flow"]["value"] == "-12"


def test_decision_uses_only_public_revisions_and_forward_checks_receipt(tmp_path):
    data = json.loads(SAMPLE.read_text())
    row = data["observations"][0]
    row["audit"] = {"through": "2024-05-08T17:00:00+08:00", "reference": "synthetic-ledger-a"}
    row["versions"].append(
        {
            **row["versions"][0],
            "document": "amendment-a",
            "version": 2,
            "revision": "2024-05-07T15:31:00+08:00",
            "received_at": "2024-05-07T15:32:00+08:00",
            "instant": {"total_assets": "1001.00"},
        }
    )
    path = tmp_path / "amended.json"
    path.write_text(json.dumps(data))

    def read(stamp, *extra):
        return _run(tmp_path, stamp, "--symbols", "600083", *extra, sample=path)["symbols"][
            "600083"
        ]

    before = read("2024-05-07T15:30:59+08:00")
    assert before["tier"] == "verified_pit"
    assert before["version"] == 1 and before["fields"]["total_assets"]["value"] == "1200.50"
    assert "amendment-a" not in json.dumps(before)
    after = read("2024-05-07T07:31:00Z")
    assert after["fields"]["total_assets"]["value"] == "1001.00"
    assert [entry["document"] for entry in after["history"]] == ["fixture-600083", "amendment-a"]
    assert after["history"][1]["revision"] == "2024-05-07T15:31:00+08:00"
    pending = read("2024-05-07T07:31:00Z", "--purpose", "forward")
    assert pending["reason"] == "not_received" and not pending["fields"]
    assert read("2024-05-07T07:32:00Z", "--purpose", "forward")["version"] == 2
    assert read("2024-05-09T07:32:00Z")["tier"] == "reconstructed_pit"
    assert read("2024-05-06T07:32:00Z", "--delay-sessions", "1")["reason"] == "no_public_version"
    assert read("2024-05-07T07:32:00Z", "--delay-sessions", "1")["version"] == 1


def test_current_snapshot_is_never_moved_back_to_the_first_notice(tmp_path):
    data = json.loads(SAMPLE.read_text())
    row = data["observations"][0]
    row["versions"][0].update(
        version=None, updated_on="2024-05-08", received_at="2024-05-09T10:00:00+08:00"
    )
    path = tmp_path / "current.json"
    path.write_text(json.dumps(data))
    for purpose in ("decision", "forward"):
        result = _run(tmp_path, "2024-05-09T15:00:00+08:00", "--purpose", purpose, sample=path)
        entry = result["symbols"]["600083"]
        assert entry["tier"] == "retrospective" and not entry["fields"]
        assert entry["reason"] == "unknown_original"
        assert result["symbols"]["600519"]["fields"]
    assert not _run(tmp_path, "2024-05-08T15:00:00+08:00", "--purpose", "review", sample=path)[
        "symbols"
    ]["600083"]["fields"]
    review = _run(tmp_path, "2024-05-09T15:00:00+08:00", "--purpose", "review", sample=path)
    entry = review["symbols"]["600083"]
    assert entry["fields"]["net_profit"]["value"] == "-20"
    assert entry["tier"] == "retrospective" and entry["version"] is None
    assert (
        entry["history"][0]["revision"] is None
        and entry["history"][0]["updated_on"] == "2024-05-08"
    )
    assert not entry["decision_input"]


def test_no_fallback_across_parent_consolidation_quarter_or_missing_items(tmp_path):
    data = json.loads(SAMPLE.read_text())
    row = data["observations"][0]
    row["versions"][0]["quarter"] = {"revenue": "0"}
    parent = {
        **row["versions"][0],
        "document": "parent",
        "ytd": {"net_profit": "-7"},
        "quarter": {},
    }
    data["observations"].append({**row, "company": "parent", "versions": [parent]})
    path = tmp_path / "parent.json"
    path.write_text(json.dumps(data))
    cutoff = "2024-05-07T15:31:00+08:00"
    quarter = _run(tmp_path, cutoff, "--flow", "quarter", sample=path)["symbols"]["600083"]
    assert quarter["fields"]["total_assets"]["basis"] == "instant"
    assert quarter["fields"]["revenue"]["value"] == "0"
    assert quarter["fields"]["revenue"]["basis"] == "quarter"
    assert "operating_cash_flow" in quarter["missing_fields"]
    consolidated = _run(
        tmp_path, cutoff, "--fields", "net_profit", "attributable_net_profit", sample=path
    )
    assert consolidated["report_type"] == "annual"
    fields = consolidated["symbols"]["600083"]["fields"]
    assert list(fields) == ["attributable_net_profit", "net_profit"]
    assert (
        fields["net_profit"]["value"] == "-20"
        and fields["attributable_net_profit"]["value"] == "-15"
    )
    result = _run(tmp_path, cutoff, "--company", "parent", sample=path)["symbols"]
    assert result["600083"]["fields"]["net_profit"]["value"] == "-7"
    assert result["600519"]["reason"] == "no_matching_report"


@pytest.mark.parametrize(
    "problem",
    [
        "unit",
        "invalid_date",
        "future_report",
        "calendar_gap",
        "missing_notice",
        "early_receipt",
        "sequence",
        "ambiguous",
        "source_update",
        "version_without_publication",
        "mixed_scope",
        "bad_value",
        "unbound_audit",
        "receipt_after_collection",
        "annual_flow_as_balance",
        "audit_after_collection",
        "old_convention",
        "bare_real",
    ],
)
def test_incoherent_history_cannot_claim_a_timed_value(tmp_path, problem):
    data = json.loads(SAMPLE.read_text())
    row = data["observations"][0]
    version = row["versions"][0]
    match problem:
        case "unit":
            data["units"]["revenue"] = "thousands"
        case "invalid_date":
            row["period"] = "2023-12-30"
        case "future_report":
            row["period"] = "2024-12-31"
        case "calendar_gap":
            del data["calendar"]["2024-05-01"]
        case "missing_notice":
            row["announcement"] = None
        case "early_receipt":
            version["received_at"] = "2024-04-29T15:00:00+08:00"
        case "sequence":
            row["versions"].append(
                {**version, "version": 3, "document": "v3", "revision": "2024-05-05"}
            )
        case "ambiguous":
            data["observations"].append(row)
        case "source_update":
            version["updated_on"] = "2024-05-05"
        case "version_without_publication":
            row["versions"].append({**version, "version": 2, "document": "v2"})
        case "mixed_scope":
            row["company"] = "parent"
        case "bad_value":
            version["ytd"]["net_profit"] = "NaN"
        case "unbound_audit":
            row["audit"] = {
                "through": "2024-05-09T15:31:00+08:00",
                "reference": version["document"],
            }
        case "receipt_after_collection":
            version["received_at"] = "2024-05-15T10:00:00+08:00"
        case "annual_flow_as_balance":
            version["instant"]["revenue"] = "0"
        case "audit_after_collection":
            row["audit"] = {"through": "2025-05-09T15:31:00+08:00", "reference": "future"}
        case "old_convention":
            data["convention"] = "consolidated-ytd-v1"
        case "bare_real":
            data["data_kind"] = "real"
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(data))
    result = _run(tmp_path, "2024-05-07T15:31:00+08:00", sample=path, code=2)
    assert result["status"] == "error" and "symbols" not in result


def test_unknown_notice_and_receipt_cannot_substitute_for_economic_effect(tmp_path):
    data = json.loads(SAMPLE.read_text())
    row = data["observations"][0]
    row["announcement"] = None
    row["versions"][0].update(
        version=None, updated_on=None, received_at="2023-12-31T10:00:00+08:00"
    )
    path = tmp_path / "current.json"
    path.write_text(json.dumps(data))
    _run(tmp_path, "2024-05-06T15:00:00+08:00", "--purpose", "review", sample=path, code=2)


def test_exact_original_requires_no_delay_but_forward_needs_receipt(tmp_path):
    data = json.loads(SAMPLE.read_text())
    row = data["observations"][0]
    row["announcement"] = "2024-04-30T07:31:00Z"
    row["versions"][0]["received_at"] = None
    path = tmp_path / "exact.json"
    path.write_text(json.dumps(data))
    cutoff = "2024-04-30T15:31:00+08:00"
    assert not _run(tmp_path, "2024-04-30T07:30:59Z", sample=path)["symbols"]["600083"]["fields"]
    assert _run(tmp_path, cutoff, sample=path)["symbols"]["600083"]["fields"]
    assert not _run(tmp_path, cutoff, "--purpose", "forward", sample=path)["symbols"]["600083"][
        "fields"
    ]
    _run(tmp_path, cutoff, "--sha256", "0" * 64, sample=path, code=2)


def test_absent_quarter_and_unmapped_conventions_are_not_qualified(tmp_path):
    results = _run(
        tmp_path, "2024-05-06T15:31:00+08:00", "--flow", "quarter", "--fields", "net_profit"
    )
    entry = results["symbols"]["600519"]
    assert not entry["decision_input"] and entry["missing_fields"] == ["net_profit"]
    assert entry["tier"] is None and entry["reason"] == "no_matching_fields"
    assert not results["f9_assessed"]
    _run(tmp_path, "2024-05-06T15:31:00+08:00", "--fields", "pe", code=2)


def test_filing_sample_cannot_exceed_local_evidence_limit(tmp_path):
    path = tmp_path / "large.json"
    with path.open("wb") as stream:
        stream.write(SAMPLE.read_bytes())
        for _ in range(32):
            stream.write(b" " * (1024 * 1024))
    result = _run(tmp_path, "2024-05-06T15:00:00+08:00", sample=path, code=2)
    assert "symbols" not in result
