"""#237: one-session operator evidence; invented values, no trading or Validation."""

import json
from hashlib import sha256

import pytest
from cli_helpers import data_report, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXAMPLES = repo_root() / "examples"


def _fixture(name):
    return json.loads((EXAMPLES / f"actions-{name}synthetic.json").read_bytes())


def _file(root, name, data):
    path = root / name
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    return ["--file", str(path), "--sha256", sha256(raw).hexdigest()]


def _request(root, capsys, actions=None, bars=None):
    package = _fixture("bars-") if bars is None else bars
    version = data_report(root, capsys, "import-daily", *_file(root, "bars", package))
    build = data_report(
        root, capsys, "build-daily", "--version", version["version_id"],
        "--symbols", *package["securities"], "--fields", *[k for k in package["units"] if k.endswith("close")],
        "--start", "2026-11-25", "--end", "2026-11-26", "--as-of", "2026-11-28T16:00:00+08:00",
    )
    evidence = _file(root, "terms", _fixture("") if actions is None else actions)
    return ["--build", build["build_id"], *evidence]


def test_ex_date_drop_offset_once_by_implemented_cash_not_proposal(tmp_path, capsys):
    args = _request(tmp_path, capsys)
    run = module_cli(
        "prajna_core.data", "actions-daily", "--workspace", tmp_path, *args,
        "--basis", "total_return", "--purpose", "decision", cwd=tmp_path, env=offline_env(tmp_path),
    )
    assert run.returncode == 0, run.stderr or run.stdout
    report = json.loads(run.stdout)
    assert report["data_kind"] == "synthetic" and not report["formal_validation_eligible"]
    assert report["basis"] == "total_return" and report["return"] == "0"
    assert report["cash"] == "0.50" and report["raw_close"] == "11.49"
    assert report["reference_check"] == "PASS"
    assert report["applied"] == "terms-v2" and report["excluded"] == {"plan-v1": "proposal"}


def _view(root, capsys, args, basis="total_return", purpose="decision", *options, code=0):
    return data_report(root, capsys, "actions-daily", *args, "--basis", basis,
                       "--purpose", purpose, *options, code=code)


def test_retrospective_terms_never_become_historical_inputs(tmp_path, capsys):
    packet = _fixture("")
    packet["notices"][1]["published"] = "2026-11-26"  # date-only: strictly next open day
    packet["available_at"] = packet["collected_at"] = "2026-11-26T15:20:00+08:00"
    args = _request(tmp_path, capsys, packet)
    for basis in ("total_return", "pit_adjusted"):
        blocked = _view(tmp_path, capsys, args, basis, code=3)
        assert blocked["reason"] == "action_not_available" and blocked["return"] is None
        assert "terms-v2" not in json.dumps(blocked)
    assert _view(tmp_path, capsys, args, "retrospective", code=2)["error"] == "Retrospective decision input"
    late = _view(tmp_path, capsys, args, "retrospective", "review")
    assert late["comparable_prior_close"] == "11.49" and late["return"] == "0"
    assert not late["decision_input"] and late["applied"] == "terms-v2"
    assert _view(tmp_path, capsys, args, "pit_adjusted", "review", code=3)["return"] is None


def test_raw_is_not_total_return_and_only_raw_may_separate_cash(tmp_path, capsys):
    args = _request(tmp_path, capsys)
    raw = _view(tmp_path, capsys, args, "raw", "review", "--separate-cash")
    assert raw["return"].startswith("-0.0417014")
    assert raw["separate_cash"] == "0.50" and raw["comparable_prior_close"] == "11.99"
    for basis in ("total_return", "pit_adjusted", "retrospective"):
        rejected = _view(tmp_path, capsys, args, basis, "review", "--separate-cash", code=2)
        assert "double count" in rejected["error"]
    terms = _fixture("")
    terms["notices"].pop()
    args = _request(tmp_path, capsys, terms)
    unavailable = _view(tmp_path, capsys, args, code=3)
    assert unavailable["reason"] == "no_implemented_terms" and unavailable["return"] is None
    assert unavailable["excluded"] == {"plan-v1": "proposal"}
    assert _view(tmp_path, capsys, args, "raw")["return"] == raw["return"]


def _fund():
    packet = _fixture("")
    packet.update(symbol="518880", unit="CNY/unit")
    bars = json.loads((EXAMPLES / "daily-synthetic.json").read_text().replace("513300", "518880"))
    bars["daily"].append({**bars["daily"][1], "date": "2026-11-26", "previous_close": "2.002",
                          "open": "2.002", "close": "2.002", "low": "2.002", "high": "2.002",
                          "amount": "2002.00", "available_at": "2026-11-26T15:31:00+08:00"})
    bars["status"][-1]["suspended"] = False
    packet["notices"] = [{**packet["notices"][1], "cash": "0", "reference_cash": "0", "conversion": "0.5"}]
    return packet, bars


def test_fund_conversion_is_new_units_per_old_unit_but_empty_is_not_none(tmp_path, capsys):
    packet, bars = _fund()
    args = _request(tmp_path, capsys, packet, bars)
    assert _view(tmp_path, capsys, args, "raw")["return"] == "1"
    for basis in ("pit_adjusted", "total_return"):
        converted = _view(tmp_path, capsys, args, basis)
        assert converted["unit_multiplier"] == "0.5" and converted["return"] == "0"
        assert converted["reference_check"] == "PASS"
    for response in ("empty", "failed"):
        packet.update(response=response, notices=[])
        args = _request(tmp_path, capsys, packet, bars)
        unavailable = _view(tmp_path, capsys, args, code=3)
        assert unavailable["reason"] == f"source_{response}" and unavailable["return"] is None
        assert "cash" not in unavailable and not unavailable["decision_input"]
        assert _view(tmp_path, capsys, args, "raw")["return"] == "1"


def test_stock_bonus_and_transfer_add_per_old_share_cash_differs_from_reference(tmp_path, capsys):
    terms, bars = _fixture(""), _fixture("bars-")
    terms["notices"][1].update(cash="0.59", reference_cash="0.44", bonus="0.2", transfer="0.3")
    bars["daily"][1].update(open="7.70", high="7.70", low="7.70", close="7.70",
                            previous_close="7.70", amount="770")
    args = _request(tmp_path, capsys, terms, bars)
    total = _view(tmp_path, capsys, args)
    assert total["unit_multiplier"] == "1.5" and total["cash"] == "0.59"
    assert total["return"].startswith("0.0125104")
    assert _view(tmp_path, capsys, args, "pit_adjusted")["return"] == "0"
    for ref in (None, "7.71"):
        bars["daily"][1]["previous_close"] = ref
        args = _request(tmp_path, capsys, terms, bars)
        blocked = _view(tmp_path, capsys, args, code=3)
        assert blocked["reference_check"] == "BLOCKED" and not blocked["decision_input"]
        assert blocked["return"] is None and blocked["expected_reference"] == "7.70"
        assert "return" in _view(tmp_path, capsys, args, "raw")


def test_notice_contract_rejects_ambiguous_units_duplicates_and_impossible_timing(tmp_path, capsys):
    args = _request(tmp_path, capsys)
    assert "digest" in _view(tmp_path, capsys, [*args[:-1], "0" * 64], code=2)["error"]
    for bad in (
        {"unit": "CNY/10 shares"}, {"data_kind": "real"}, {"license": {}},
        {"source": ""}, {"date": "2026-11-27"}, {"response": "empty"},
        {"collected_at": "2026-11-25T10:00:00+08:00"},
    ):
        args = [*args[:2], *_file(tmp_path, "terms", {**_fixture(""), **bad})]
        assert _view(tmp_path, capsys, args, code=2)["status"] == "error"
    for bad in (
        {"cash": "NaN"}, {"id": "plan-v1"}, {"status": "paid-ish"}, {"conversion": "0.1"},
        {"published": "2026-11-26T11:00:00+08:00"}, {"rights": "0.1"}, {"cash": -1},
    ):
        packet = _fixture("")
        packet["notices"][1].update(bad)
        assert _view(tmp_path, capsys, [*args[:2], *_file(tmp_path, "terms", packet)], code=2)["status"] == "error"
    for status in ("cancelled", "implemented"):
        packet = _fixture("")
        packet["notices"][0]["status"] = status
        assert _view(tmp_path, capsys, [*args[:2], *_file(tmp_path, "terms", packet)], code=2)["status"] == "error"


def test_reported_actions_version_only_corroborates_the_ex_date_in_review(tmp_path, capsys):
    request = _request(tmp_path, capsys)
    bars = _fixture("bars-")
    bars["securities"]["000066"]["listing"] = "2026-11-24"
    other_listing = _request(tmp_path, capsys, bars=bars)
    assert _view(tmp_path, capsys, other_listing, "total_return", "review")["return"] == "0"
    packs = EXAMPLES / "init-packs"
    plan = json.loads((packs / "synthetic.json").read_text())
    snapshot = json.loads((packs / "actions.json").read_text())
    source = plan["packs"]["actions"][0]["sources"][0]
    catalog = tmp_path / "catalog.json"
    for day, cash, reason in (
        ("2026-11-26", "0.50", None),
        ("2026-11-26", "5", "reported_cash_conflict"),
        ("2026-11-25", "0.50", "missing_reported_cash"),
    ):
        snapshot["observations"][0].update(date=day, value=cash)
        content = json.dumps(snapshot).encode()
        (tmp_path / source["file"]).write_bytes(content)
        source.update(bytes=len(content), sha256=sha256(content).hexdigest())
        catalog.write_text(json.dumps(plan))
        packs_report = data_report(tmp_path, capsys, "init-packs", "--catalog", catalog, "--pack", "actions")
        version = packs_report["packs"]["actions"][0]["version_id"]
        options = [*request, "--reported-version", version]
        result = _view(tmp_path, capsys, options, "total_return", "review", code=3 if reason else 0)
        assert result["reported_version"] == version
        if reason:
            assert result["reason"] == reason and result["return"] is None
        else:
            assert result["reported_cash_check"] == "PASS" and result["return"] == "0"
            mismatch = _view(tmp_path, capsys, [*other_listing, "--reported-version", version],
                             "total_return", "review", code=3)
            assert mismatch["reason"] == "reported_identity_conflict"
            assert mismatch["reported_cash_check"] == "BLOCKED" and mismatch["return"] is None
            review = _view(tmp_path, capsys, options, "total_return", "review", "--assess-use", "review")
            assert review["evidence_level"] == "L3" and review["assessments"][0]["available"]
            conflict = _view(tmp_path, capsys, [*other_listing, "--reported-version", version],
                             "total_return", "review", "--assess-use", "review")
            row, = conflict["assessments"]
            assert not row["available"] and row["evidence_level"] == "L4"
            assert row["findings"] == [{"reason": "reported_identity_conflict", "impact": "invalid"}]
        assert _view(tmp_path, capsys, options, code=2)["status"] == "error"

    bars = _fixture("bars-")
    bars["securities"]["000067"] = bars["securities"].pop("000066")
    for row in bars["daily"] + bars["status"]:
        row["symbol"] = "000067"
    other = _request(tmp_path, capsys, dict(_fixture(""), symbol="000067"), bars)
    missing = _view(tmp_path, capsys, [*other, "--reported-version", version],
                    "total_return", "review", "--assess-use", "review")
    row, = missing["assessments"]
    assert not row["available"] and row["evidence_level"] == "L3"
    assert row["findings"][0]["reason"] == "missing_reported_identity"


def test_stale_receipt_missing_close_and_unknown_full_history_remain_blocked(tmp_path, capsys):
    packet = _fixture("")
    packet["collected_at"] = "2026-11-26T15:31:01+08:00"
    args = _request(tmp_path, capsys, packet)
    assert _view(tmp_path, capsys, args, code=3)["reason"] == "action_not_available"
    assert _view(tmp_path, capsys, args, "total_return", "label")["return"] == "0"
    bars = _fixture("bars-")
    bars["daily"][1].update(available_at="2026-11-26T15:31:01+08:00")
    args = _request(tmp_path, capsys, bars=bars)
    assert _view(tmp_path, capsys, args, code=3)["reason"] == "missing_timely_close"
    assert _view(tmp_path, capsys, args, "retrospective", "review")["return"] == "0"
    run = module_cli("prajna_core.discovery", "actions-daily", *args, cwd=tmp_path)
    assert run.returncode == 2 and "terms-v2" not in run.stdout
    run = module_cli("prajna_core.data", "diagnose", "--fields", "pit_adjusted_close",
                     "etf_conversion_history", "etf_dividend_history", "total_return_history",
                     "bonus_transfer_history", cwd=tmp_path)
    assert run.returncode == 0
    assert all(f["reserved_reason"] and not f["uses"] for f in json.loads(run.stdout)["fields"].values())


def test_rounded_reference_never_replaces_gross_cash_in_total_return(tmp_path, capsys):
    packet = _fixture("")
    packet["notices"][1].update(cash="0.497", reference_cash="0.497")
    request = _request(tmp_path, capsys, packet)
    report = _view(tmp_path, capsys, request)
    assert report["cash"] == "0.497" and report["expected_reference"] == "11.49"
    assert report["return"].startswith("-0.0002502")
    assert _view(tmp_path, capsys, request, "pit_adjusted")["return"] == "0"
    # A warehoused retrospective series cannot be smuggled into this corrected day.
    packet["notices"][1].update(adjusted_close="11.49")
    request = _request(tmp_path, capsys, packet)
    assert _view(tmp_path, capsys, request, code=2)["status"] == "error"


def test_use_grade_does_not_relabel_retrospective_or_fabricate_missing_valuation(tmp_path, capsys):
    args = _request(tmp_path, capsys)
    review = _view(tmp_path, capsys, args, "retrospective", "review", "--assess-use", "review")
    assert review["evidence_level"] == "L3"  # reference match alone is not independent terms coverage
    assert review["assessments"][0]["available"]
    rejected = _view(tmp_path, capsys, args, "retrospective", "review", "--assess-use", "decision")
    assert rejected["evidence_digest"] == review["evidence_digest"]
    assert rejected["evidence_level"] == "L4"
    assert rejected["affected_decisions"] == ["retrospective"]
    assert rejected["affected_dates"] == ["2026-11-26"]
    assert "terms-v2" not in json.dumps(rejected)
    assert "error" in _view(tmp_path, capsys, args, "total_return", "review",
                            "--assess-use", "valuation", code=2)

    packet = dict(_fixture(""), notices=[], response="failed")
    missing = _view(tmp_path, capsys, _request(tmp_path, capsys, packet),
                    "total_return", "valuation", "--assess-use", "valuation")
    assert missing["evidence_level"] == "L3" and not missing["formal_validation_eligible"]
    assert not missing["assessments"][0]["available"]
    assert missing["assessments"][0]["findings"][0]["reason"] == "source_failed"
