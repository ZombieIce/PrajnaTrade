"""#239 public operator seam: invented prices, filings and share counts only."""

import json
from hashlib import sha256

import pytest
from cli_helpers import data_report, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXAMPLES = repo_root() / "examples"


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _base(tmp_path, capsys, events=None, day="2024-04-29"):
    daily = EXAMPLES / "directory-synthetic.json"
    version = data_report(tmp_path, capsys, "import-daily", "--file", daily, "--sha256", _digest(daily))
    path = EXAMPLES / "capital-synthetic.json"
    if events is not None:
        path = tmp_path / "events.json"
        path.write_text(json.dumps(events))
    return ["--version", version["version_id"], "--file", path, "--sha256", _digest(path),
            "--date", day, "--as-of", day + "T16:00:00+08:00"]


def test_public_caps_separate_share_conflict_from_total(tmp_path, capsys):
    events = json.loads((EXAMPLES / "capital-synthetic.json").read_text())
    events["events"][1]["value"] = 11000
    result = module_cli("prajna_core.data", "indicators", *_base(tmp_path, capsys, events),
                        cwd=tmp_path, env=offline_env(tmp_path))
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["data_kind"] == "synthetic" and not report["formal_validation_eligible"]
    assert report["price_source"] == "prajna-invented-intervals"
    assert report["event_source"] == "prajna-invented-events"
    definition = report["definitions"]["total_market_cap"]
    assert (definition["formula"], definition["unit"]) == ("unadjusted_A_close * total_shares", "CNY")
    stock = report["symbols"]["600083"]
    assert stock["events"]["circulating_a_shares"]["value"] == 11000
    items = stock["indicators"]
    assert items["total_market_cap"]["value"] == "200020"
    assert items["circulating_a_market_cap"]["value"] is None
    assert items["circulating_a_market_cap"]["reason"] == "exceeds_total_shares"
    assert items["free_float_market_cap"]["status"] == "RESERVED"


FILINGS = EXAMPLES / "indicators-filings-synthetic.json"


def _query(tmp_path, capsys, filings=None, *extra, day="2024-04-29", period="2023-12-31", events=None, code=0):
    path = FILINGS
    if filings is not None:
        path = tmp_path / "filings.json"
        path.write_text(json.dumps(filings))
    return data_report(tmp_path, capsys, "indicators", *_base(tmp_path, capsys, events, day=day),
                       "--filings", path, "--filings-sha256", _digest(path), "--period", period, *extra, code=code)


def test_multiple_bases_auditable_to_signed_consolidated_fields(tmp_path, capsys):
    report = _query(tmp_path, capsys)
    assert report["filings"]["source"] == "prajna-invented-filings"
    assert report["filings"]["sample_sha256"] == _digest(FILINGS)
    assert report["filings"]["period"] == "2023-12-31"
    assert report["definitions"]["pe_annual"]["denominator"] == "attributable_net_profit"
    stock = report["symbols"]["600083"]
    assert stock["filing"]["version"] == 1
    assert stock["filing"]["available_at"] == "2024-04-29T15:45:00+08:00"
    assert stock["filing"]["reason"] == "revision_coverage_unverified"
    items = stock["indicators"]
    assert items["circulating_a_market_cap"]["value"] == "160000"
    assert items["pe_annual"]["value"] == "-20"
    assert items["pe_annual"]["denominator_value"] == "-10001"
    assert items["pe_annual"]["flags"] == ["negative_denominator", "revision_coverage_unverified"]
    assert items["pb_period"]["value"] == "2"
    assert items["ps_annual"]["value"] == "4"
    assert items["net_margin_ytd"]["value"] == "0.1"
    assert items["pe_ttm"]["status"] == "RESERVED"
    other = report["symbols"]["000004"]["indicators"]
    assert other["pe_annual"]["reason"] == "no_public_version"
    after = _query(tmp_path, capsys, day="2024-04-30")["symbols"]["000004"]["indicators"]
    assert after["pe_annual"]["value"] is None and after["pe_annual"]["reason"] == "zero_denominator"
    assert after["pb_period"]["reason"] == "missing_attributable_equity"
    assert after["ps_annual"]["value"] == "2.5"


def test_selected_formulas_at_an_interim_date_do_not_annualize_or_assume_ttm(tmp_path, capsys):
    data = json.loads(FILINGS.read_text())
    data["observations"][0]["period"] = "2024-03-31"
    report = _query(tmp_path, capsys, data, "--fields", "pe_annual", "pb_period", "net_margin_ytd",
                    period="2024-03-31")
    items = report["symbols"]["600083"]["indicators"]
    assert set(items) == set(report["definitions"]) == {"pe_annual", "pb_period", "net_margin_ytd"}
    assert items["pe_annual"]["reason"] == "requires_annual_report"
    assert items["pe_annual"]["denominator_value"] is items["pe_annual"]["value"] is None
    assert items["pb_period"]["value"] == "2" and items["net_margin_ytd"]["value"] == "0.1"
    for fields in (["pe"], ["pb_period", "pb_period"]):
        assert _query(tmp_path, capsys, None, "--fields", *fields, code=2)["status"] == "error"


def test_stale_filing_packet_cannot_claim_updated_values(tmp_path, capsys):
    data = json.loads(FILINGS.read_text())
    data["collected_at"] = "2024-04-29T15:59:59+08:00"
    report = _query(tmp_path, capsys, data)
    items = report["symbols"]["600083"]["indicators"]
    assert items["total_market_cap"]["value"] == "200020"
    assert items["pe_annual"]["status"] == "STALE"
    assert items["pe_annual"]["reason"] == "stale_filing_snapshot"
    assert items["pe_annual"]["value"] is None
    assert items["pe_ttm"]["status"] == "RESERVED"


def test_revision_is_atomic_and_margin_does_not_depend_on_quotes(tmp_path, capsys):
    data = json.loads(FILINGS.read_text())
    row = data["observations"][0]
    correction = dict(row["versions"][0], version=2, document="restatement",
                      revision="2024-04-29T16:00:01+08:00", instant={},
                      ytd={"net_profit": "-2", "revenue": "3"}, quarter={"attributable_net_profit": "10"})
    row["versions"].append(correction)
    before = _query(tmp_path, capsys, data)["symbols"]["600083"]
    assert before["indicators"]["pe_annual"]["value"] == "-20" and "restatement" not in json.dumps(before)
    correction["revision"] = "2024-04-29T16:00:00+08:00"
    row["audit"] = {"through": "2024-04-29T16:00:00+08:00", "reference": "audit"}
    after = _query(tmp_path, capsys, data)["symbols"]["600083"]
    assert after["filing"]["history"][-1]["document"] == "restatement"
    assert after["filing"]["tier"] == "verified_pit"
    assert after["indicators"]["pe_annual"]["reason"] == "missing_attributable_net_profit"
    assert after["indicators"]["pb_period"]["value"] is None
    assert after["indicators"]["ps_annual"]["flags"] == []
    late = _query(tmp_path, capsys, data, "--delay-sessions", "1")["symbols"]["600083"]
    assert late["indicators"]["pe_annual"]["reason"] == "no_public_version"
    next_day = _query(tmp_path, capsys, data, day="2024-04-30")["symbols"]["600083"]["indicators"]
    assert next_day["ps_annual"]["reason"] == "missing_total_market_cap"
    assert next_day["net_margin_ytd"]["value"] == "-0." + "6" * 49 + "7"


@pytest.mark.parametrize("case,reason", [
    ("listing", "identity_conflict"),
    ("calendar", "calendar_conflict"),
    ("retrospective", "unknown_original"),
    ("parent", "no_matching_report"),
])
def test_bad_or_unverified_join_does_not_poison_other_indicators(tmp_path, capsys, case, reason):
    data = json.loads(FILINGS.read_text())
    row = data["observations"][1]
    if case == "listing":
        data["securities"]["000004"]["listing"] = "2024-04-25"
    elif case == "calendar":
        data["calendar"]["2024-04-29"] = ["SSE"]
    elif case == "retrospective":
        row["versions"][0].update(version=None, updated_on="2024-04-30")
    else:
        row["company"] = "parent"
        row["versions"][0]["ytd"] = {"revenue": "20000"}
    report = _query(tmp_path, capsys, data, day="2024-04-30")
    items = report["symbols"]["000004"]["indicators"]
    assert items["ps_annual"]["reason"] == reason and items["ps_annual"]["value"] is None
    assert items["total_market_cap"]["value"] == "50000"
    assert report["symbols"]["600083"]["indicators"]["net_margin_ytd"]["value"] == "0.1"


@pytest.mark.parametrize("case", ["scope", "unit", "parent_equity", "flow_equity", "digest", "link"])
def test_reject_incompatible_pins_and_scopes(tmp_path, capsys, case):
    data = json.loads(FILINGS.read_text())
    row = data["observations"][0]
    if case == "scope":
        data["data_kind"] = "replay"
    elif case == "unit":
        data["units"]["attributable_equity"] = "thousand CNY"
    elif case == "parent_equity":
        row["company"] = "parent"
        row["versions"][0]["ytd"] = {}
    elif case == "flow_equity":
        row["versions"][0]["quarter"] = {"attributable_equity": "2000"}
    else:
        path = FILINGS
        if case == "link":
            path = tmp_path / "linked.json"
            path.symlink_to(FILINGS)
        bad = data_report(tmp_path, capsys, "indicators", *_base(tmp_path, capsys), "--filings", path,
                          "--filings-sha256", _digest(path) if case == "link" else "0" * 64,
                          "--period", "2023-12-31", code=2)
        assert bad["status"] == "error" and "symbols" not in bad
        return
    assert _query(tmp_path, capsys, data, code=2)["status"] == "error"


def test_filing_calendar_gap_is_not_a_price_gap(tmp_path, capsys):
    data = json.loads(FILINGS.read_text())
    data["calendar"] = {"2024-04-29": ["SSE", "SZSE"]}
    items = _query(tmp_path, capsys, data, day="2024-04-30")["symbols"]["000004"]["indicators"]
    assert items["ps_annual"]["reason"] == "filing_calendar_not_covered"
    assert items["ps_annual"]["value"] is None and items["total_market_cap"]["value"] == "50000"


def test_raw_basis_retained_for_negative_equity_and_signed_zero(tmp_path, capsys):
    data = json.loads(FILINGS.read_text())
    version = data["observations"][0]["versions"][0]
    version["instant"]["attributable_equity"] = "-100010"
    version["ytd"]["revenue"] = "-0.00"
    report = _query(tmp_path, capsys, data)
    assert report["price_collected_at"] == "2024-05-08T17:00:00+08:00"
    assert report["definitions"]["pb_period"]["denominator_unit"] == "CNY"
    stock = report["symbols"]["600083"]
    assert stock["filing"]["fields"]["revenue"]["value"] == "-0.00"
    assert stock["filing"]["fields"]["attributable_equity"]["basis"] == "instant"
    assert stock["indicators"]["pb_period"]["value"] == "-2"
    assert "negative_denominator" in stock["indicators"]["pb_period"]["flags"]
    for name in ("ps_annual", "net_margin_ytd"):
        assert stock["indicators"][name]["reason"] == "zero_denominator"
        assert stock["indicators"][name]["value"] is None


def test_use_grade_depends_on_exact_formula_not_other_missing_fields(tmp_path, capsys):
    audited = json.loads(FILINGS.read_text())
    audited["observations"][0]["audit"] = {
        "through": "2024-04-29T16:00:00+08:00", "reference": "independent-audit",
    }
    options = ("--assess-use", "decision", "--fields", "net_margin_ytd", "pe_annual")
    report = _query(tmp_path, capsys, audited, *options)
    assert report["scope"] == "use_assessment" and report["data_kind"] == "synthetic"
    assert not report["formal_validation_eligible"] and not report["full_market_verified"]
    assert report["evidence_level"] == "L3"
    findings = {(r["symbols"][0], r["decision"]): r for r in report["assessments"]}
    margin = findings["600083", "net_margin_ytd"]
    assert margin["evidence_level"] == "L1"
    assert margin["dependencies"] == ["net_profit", "revenue"]
    assert margin["available"] and not margin["findings"]
    multiple = findings["600083", "pe_annual"]
    assert multiple["available"] and multiple["evidence_level"] == "L3"
    assert multiple["findings"][0]["reason"] == "event_coverage_unverified"
    assert multiple["dependencies"] == ["raw_close", "total_shares", "attributable_net_profit"]
    assert not findings["000004", "net_margin_ytd"]["available"]
    assert report["affected_dates"] == ["2024-04-29"]
    assert report["affected_symbols"] == ["000004", "600083"]
    assert report == _query(tmp_path, capsys, audited, *options)


def test_known_late_receipt_invalid_for_forward_not_backdated_or_approximated(tmp_path, capsys):
    audited = json.loads(FILINGS.read_text())
    row = audited["observations"][0]
    row["audit"] = {"through": "2024-04-29T16:00:00+08:00", "reference": "audit"}

    def margin():
        report = _query(tmp_path, capsys, audited, "--assess-use", "forward", "--fields", "net_margin_ytd")
        return next(r for r in report["assessments"] if r["symbols"] == ["600083"])

    assert margin()["evidence_level"] == "L3"
    row["versions"][0]["received_at"] = "2024-04-29T16:00:01+08:00"
    assert margin()["evidence_level"] == "L4"
    row["versions"][0]["received_at"] = "2024-04-29T16:00:00+08:00"
    assert margin()["evidence_level"] == "L1"


def test_assessment_known_undefined_ratio_not_approximate_or_usable(tmp_path, capsys):
    report = _query(tmp_path, capsys, None, "--fields", "pe_annual", "--assess-use", "decision",
                    day="2024-04-30")
    assert report["evidence_level"] == "L4" and report["use_limit"] == "diagnosis_only"
    undefined, missing = report["assessments"]
    assert undefined["findings"][0]["reason"] == "zero_denominator"
    assert not undefined["available"] and undefined["evidence_level"] == "L4"
    assert missing["evidence_level"] == "L3" and missing["use_limit"] == "exploration_only"


def test_forward_grade_checks_only_consumed_share_event_receipts(tmp_path, capsys):
    events = json.loads((EXAMPLES / "capital-synthetic.json").read_text())
    events["events"][0]["received_at"] = "2024-04-29T16:00:01+08:00"
    report = data_report(tmp_path, capsys, "indicators", *_base(tmp_path, capsys, events),
                         "--assess-use", "forward", "--fields", "total_market_cap", "circulating_a_market_cap")
    rows = {r["decision"]: r for r in report["assessments"] if r["symbols"] == ["600083"]}
    assert rows["total_market_cap"]["evidence_level"] == "L4"
    assert rows["circulating_a_market_cap"]["evidence_level"] == "L3"


def test_zero_total_does_not_hide_simultaneous_float_conflict(tmp_path, capsys):
    packet = json.loads((EXAMPLES / "capital-synthetic.json").read_text())
    packet["events"][0]["value"] = 0
    args = [*_base(tmp_path, capsys, packet), "--fields", "total_market_cap", "circulating_a_market_cap"]
    stock = data_report(tmp_path, capsys, "indicators", *args)["symbols"]["600083"]
    assert stock["events"]["total_shares"]["value"] == 0
    assert stock["events"]["circulating_a_shares"]["value"] == 8000
    assert stock["reasons"]["total_shares"] == "nonpositive_total_shares"
    assert stock["reasons"]["circulating_a_shares"] == "exceeds_total_shares"
    for item in stock["indicators"].values():
        assert item["value"] is None and item["status"] == "UNAVAILABLE"
    report = data_report(tmp_path, capsys, "indicators", *args, "--assess-use", "decision")
    for row in report["assessments"]:
        if row["symbols"] == ["600083"]:
            assert row["evidence_level"] == "L4" and not row["available"]

    packet["events"][0]["value"] = 10001
    packet["events"][1]["value"] = 0
    report = data_report(tmp_path, capsys, "indicators", *_base(tmp_path, capsys, packet))
    item = report["symbols"]["600083"]["indicators"]["circulating_a_market_cap"]
    assert item["status"] == "READY" and item["value"] == "0"


def test_bad_total_is_invalid_for_every_consuming_ratio_but_not_margin(tmp_path, capsys):
    events = json.loads((EXAMPLES / "capital-synthetic.json").read_text())
    events["events"][0]["value"] = 0
    audited = json.loads(FILINGS.read_text())
    audited["observations"][0]["audit"] = {
        "through": "2024-04-29T16:00:00+08:00", "reference": "independent-audit",
    }
    affected = ["total_market_cap", "pe_annual", "ps_annual", "pb_period"]
    report = _query(tmp_path, capsys, audited, "--fields", *affected, "net_margin_ytd",
                    "--assess-use", "decision", events=events)
    rows = {r["decision"]: r for r in report["assessments"] if r["symbols"] == ["600083"]}
    for name in affected:
        assert not rows[name]["available"] and rows[name]["evidence_level"] == "L4"
        assert any(f["reason"] == "nonpositive_total_shares" and f["impact"] == "invalid"
                   for f in rows[name]["findings"])
    assert rows["net_margin_ytd"]["available"] and rows["net_margin_ytd"]["evidence_level"] == "L1"


@pytest.mark.parametrize("conflict,reason,level", [
    (True, "identity_conflict", "L4"),
    (False, "missing_filing_identity", "L3"),
])
def test_grade_distinguishes_conflicting_and_missing_filing_identity(tmp_path, capsys, conflict, reason, level):
    filings = json.loads(FILINGS.read_text())
    filings["observations"][0]["audit"] = {
        "through": "2024-04-29T16:00:00+08:00", "reference": "independent-audit",
    }
    if conflict:
        filings["securities"]["000004"]["listing"] = "2024-04-25"
    else:
        del filings["securities"]["000004"]
        filings["observations"].pop()
    report = _query(tmp_path, capsys, filings, "--fields", "net_margin_ytd", "ps_annual",
                    "total_market_cap", "--assess-use", "decision")
    rows = {(r["symbols"][0], r["decision"]): r for r in report["assessments"]}
    for formula in ("net_margin_ytd", "ps_annual"):
        row = rows["000004", formula]
        assert not row["available"] and row["evidence_level"] == level
        assert row["findings"][0]["reason"] == reason
    cap = rows["000004", "total_market_cap"]
    assert cap["available"] and cap["evidence_level"] == "L3"  # unverified event coverage only
    assert rows["600083", "net_margin_ytd"]["evidence_level"] == "L1"
