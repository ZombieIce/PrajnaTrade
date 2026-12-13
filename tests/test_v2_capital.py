"""Synthetic shares and bars, never the private 45-name reference."""

import json
from hashlib import sha256

import pytest
from cli_helpers import data_report, module_cli, offline_env, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXAMPLES = repo_root() / "examples"
SAMPLE = EXAMPLES / "capital-synthetic.json"


def _version(tmp_path, capsys, daily=None):
    path = EXAMPLES / "directory-synthetic.json"
    if daily is not None:
        path = tmp_path / "daily.json"
        path.write_text(json.dumps(daily))
    return data_report(tmp_path, capsys, "import-daily", "--file", path,
                       "--sha256", sha256(path.read_bytes()).hexdigest())["version_id"]


def _args(version, path=SAMPLE, day="2024-04-29"):
    return ["--version", version, "--file", path, "--sha256", sha256(path.read_bytes()).hexdigest(),
            "--date", day, "--as-of", day + "T16:00:00+08:00"]


def test_independent_share_bases_and_only_published_events(tmp_path, capsys):
    version = _version(tmp_path, capsys)
    result = module_cli("prajna_core.data", "capital", *_args(version), cwd=tmp_path, env=offline_env(tmp_path))
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["data_kind"] == "synthetic" and report["version_id"] == version
    assert report["units"]["total_market_cap"] == "CNY" and report["price_basis"] == "unadjusted"
    assert report["formal_validation_eligible"] is False
    assert sorted(report["symbols"]) == ["000004", "600083"]
    stock = report["symbols"]["600083"]
    assert stock["raw_close"] == "20" and stock["total_market_cap"] == "200020"
    assert stock["total_shares"] == 10001 and stock["circulating_a_shares"] == 8000
    assert stock["free_float_shares"] is None
    assert stock["reasons"]["free_float_shares"] == "unverified_free_float_definition"
    assert stock["events"]["free_float_shares"]["value"] == 7000
    assert report["symbols"]["000004"]["total_market_cap"] == "50000"
    assert "delayed" not in result.stdout


def _query(tmp_path, capsys, version, packet, day="2024-04-29", *extra, code=0):
    path = tmp_path / "shares.json"
    path.write_text(json.dumps(packet))
    return data_report(tmp_path, capsys, "capital", *_args(version, path, day), *extra, code=code)


def test_late_annual_report_and_later_corrections_cannot_rewrite_the_signal(tmp_path, capsys):
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    daily["securities"]["600083"]["listing"] = "2015-01-05"
    version = _version(tmp_path, capsys, daily)
    packet = json.loads(SAMPLE.read_text())
    original = dict(packet["events"][0], listing="2015-01-05", effective="2017-11-15",
                    published="2017-11-08", document="prior")
    annual = dict(original, effective="2023-12-31", basis="filing", document="annual",
                  value=40000, published="2024-04-30")
    packet["events"] = [
        dict(annual, version=2, document="corrected", published="2024-05-06T16:00:01+08:00", value=50000),
        dict(original, effective="2024-05-08", document="future", value=60000),
        dict(original, effective="2024-03-31", basis="retrospective", document="estimate",
             published=None, version=None, value=70000),
        original, annual,
    ]
    for day in ("2024-04-29", "2024-04-30", "2024-05-06", "2024-05-07"):
        stock = _query(tmp_path, capsys, version, packet, day)["symbols"]["600083"]
        assert stock["events"]["total_shares"]["document"] == {
            "2024-04-29": "prior", "2024-04-30": "prior", "2024-05-06": "annual", "2024-05-07": "corrected",
        }[day]
        if day != "2024-04-29":
            assert stock["raw_close"] is stock["total_market_cap"] is None


def _reported(tmp_path, capsys):
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    package = json.loads((EXAMPLES / "init-packs/universe.json").read_text())
    package.update(calendar=daily["calendar"], collected_at=daily["collected_at"])
    package["securities"] = {
        symbol: {k: v for k, v in info.items() if k not in ("listing_announced_at", "first_trade", "last_trade")}
        for symbol, info in daily["securities"].items() if symbol in ("600083", "000004")
    }
    package["securities"]["000004"]["delisting_announced_at"] = None
    package["units"]["circulating_a_shares"] = "shares"
    package["observations"] = [
        {"symbol": symbol, "date": "2024-04-29", "field": field, "value": value,
         "available_at": "2024-04-30T09:00:00+08:00"}
        for symbol, field, value in [
            ("600083", "total_shares", 10001), ("600083", "total_market_cap", "200019.99"),
            ("600083", "circulating_a_shares", 9000), ("000004", "total_market_cap", "52000"),
        ]
    ]
    return _publish_reported(tmp_path, capsys, package)


def _publish_reported(tmp_path, capsys, package):
    raw = json.dumps(package).encode()
    (tmp_path / "universe.json").write_bytes(raw)
    plan = json.loads((EXAMPLES / "init-packs/synthetic.json").read_text())
    pack = plan["packs"]["universe"][0]
    pack["sources"][0].update(sha256=sha256(raw).hexdigest(), bytes=len(raw))
    scope = {k: package[k] for k in ("schema", "data_kind", "calendar", "securities", "units")}
    pack["scope_sha256"] = sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps(plan))
    report = data_report(tmp_path, capsys, "init-packs", "--pack", "universe", "--catalog", catalog)
    return report["packs"]["universe"][0]["version_id"]


def test_reported_snapshot_is_only_an_explicit_separate_audit_not_a_backfill(tmp_path, capsys):
    version, reported = _version(tmp_path, capsys), _reported(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_text())
    packet["events"] = packet["events"][:3]
    report = _query(tmp_path, capsys, version, packet, "2024-04-29", "--reported-version", reported)
    assert report["symbols"]["000004"]["total_market_cap"] is None
    assert report["symbols"]["600083"]["total_market_cap"] == "200020"
    audit = report["review_only"]
    assert audit["version_id"] == reported and audit["decision_input"] is False
    assert audit["symbols"]["000004"]["total_market_cap"]["difference"] is None
    comparison = audit["symbols"]["600083"]
    assert comparison["total_shares"]["difference"] == "0"
    assert comparison["total_market_cap"]["difference"] == "0.01"
    assert comparison["circulating_a_shares"]["difference"] == "-1000"


def test_zero_total_and_incoherent_float_are_visible_but_not_usable(tmp_path, capsys):
    version = _version(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_text())
    packet["events"][1]["value"] = 11000
    packet["events"][3]["value"] = 0
    stocks = _query(tmp_path, capsys, version, packet)["symbols"]
    assert stocks["600083"]["total_market_cap"] == "200020"
    assert stocks["600083"]["circulating_a_shares"] is None
    assert stocks["600083"]["reasons"]["circulating_a_shares"] == "exceeds_total_shares"
    assert stocks["000004"]["events"]["total_shares"]["value"] == 0
    assert stocks["000004"]["total_market_cap"] is stocks["000004"]["total_shares"] is None
    assert stocks["000004"]["reasons"]["total_shares"] == "nonpositive_total_shares"


def test_declared_gap_counts_do_not_shrink_the_denominator(tmp_path, capsys):
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    daily["daily"][0]["available_at"] = "2024-04-29T16:00:01+08:00"
    daily["securities"]["600083"]["listing_announced_at"] = None
    version = _version(tmp_path, capsys, daily)
    packet = json.loads(SAMPLE.read_text())
    report = _query(tmp_path, capsys, version, packet)
    assert report["symbols"]["000004"]["raw_close"] is None
    assert report["unresolved_listings"] == ["600083"]
    assert report["effective_count"] == 2 and report["reconstructed_count"] == 0
    assert report["missing_market_cap"] == ["000004"]
    packet["collected_at"] = "2024-04-30T17:00:00+08:00"
    stale = _query(tmp_path, capsys, version, packet, "2024-05-06")
    assert stale["symbols"]["000004"]["total_shares"] is None
    assert stale["symbols"]["000004"]["reasons"]["total_shares"] == "stale_event_snapshot"


def test_unverified_backfill_not_a_share_event_and_no_lookahead(tmp_path, capsys):
    version = _version(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_text())
    packet["events"] = [
        dict(packet["events"][0], basis="retrospective", version=None, published=None),
        dict(packet["events"][3], published="2024-04-29T08:00:00Z", received_at=None),
    ]
    report = _query(tmp_path, capsys, version, packet)
    assert report["symbols"]["600083"]["total_market_cap"] is None
    assert report["symbols"]["000004"]["total_market_cap"] == "50000"
    assert report["excluded_basis"] == ["retrospective"]
    assert "new-listing" not in json.dumps(report)
    packet["events"][0]["received_at"] = "2026-01-01T00:00:00Z"
    _query(tmp_path, capsys, version, packet, code=2)


def test_35_reported_gaps_and_ten_controls_by_public_cli_synthetic(tmp_path, capsys):
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    packet = json.loads(SAMPLE.read_text())
    package = json.loads((EXAMPLES / "init-packs/universe.json").read_text())
    package.update(calendar=daily["calendar"], collected_at=daily["collected_at"], observations=[], securities={})
    identity = daily["securities"]["600083"]
    price, status, change = daily["daily"][1], daily["status"][1], packet["events"][0]
    daily.update(securities={}, daily=[], status=[])
    packet["events"] = []
    for index in range(45):
        symbol = f"601{index:03}"
        daily["securities"][symbol] = identity
        daily["daily"].append(dict(price, symbol=symbol))
        daily["status"].append(dict(status, symbol=symbol))
        packet["events"].extend([
            dict(change, symbol=symbol, value=100 + index),
            dict(change, symbol=symbol, published="2024-04-30", version=2, document="later", value=1000),
        ])
        if index < 10:
            package["securities"][symbol] = {k: v for k, v in identity.items()
                                             if k not in ("listing_announced_at", "first_trade", "last_trade")}
            for field, value in (("total_shares", 100 + index), ("total_market_cap", str(2000 + 20 * index))):
                package["observations"].append(dict(symbol=symbol, date="2024-04-29", field=field,
                                                    value=value, available_at="2024-04-29T16:00:00+08:00"))
    version = _version(tmp_path, capsys, daily)
    reported = _publish_reported(tmp_path, capsys, package)
    report = _query(tmp_path, capsys, version, packet, "2024-04-29", "--reported-version", reported)
    assert report["reconstructed_count"] == 45 and report["symbols"]["601044"]["total_market_cap"] == "2880"
    audit = report["review_only"]
    assert audit["caps_without_reference"] == 35
    assert audit["exact_cap_matches"] == 10 and audit["exact_total_share_matches"] == 10
    assert "later" not in json.dumps(report)


def test_capital_is_operator_only_and_never_reads_managed_files_as_events(tmp_path, capsys):
    version = _version(tmp_path, capsys)
    private = tmp_path / "PrajnaData" / "other.json"
    private.write_bytes(SAMPLE.read_bytes())
    error = data_report(tmp_path, capsys, "capital", *_args(version, private), code=2)
    assert "managed" in error["error"]
    for module, extra in (("prajna_core.discovery", []), ("prajna_core.data", ["--version", version])):
        result = module_cli(module, "capital", *_args(version), *extra, cwd=tmp_path, env=offline_env(tmp_path))
        assert result.returncode == 2 and "600083" not in result.stdout + result.stderr


@pytest.mark.parametrize("change", [
    {"listing": "2010-01-01"}, {"field": "float_shares"}, {"value": True}, {"value": 1.0},
    {"version": 2}, {"published": "2024-02-30"}, {"received_at": "2024-04-25T10:00:00+08:00"},
    {"basis": "filing", "published": "2024-04-29"}, {"basis": "estimate"}, {"published": None},
])
def test_reject_ambiguous_or_unproven_sources(tmp_path, capsys, change):
    version = _version(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_text())
    packet["events"][0].update(change)
    assert "symbols" not in _query(tmp_path, capsys, version, packet, code=2)


def test_pinned_units_permissions_and_ambiguous_chains(tmp_path, capsys):
    version = _version(tmp_path, capsys)
    packet = json.loads(SAMPLE.read_text())
    for invalid in (
        dict(packet, data_kind="real"), dict(packet, license=dict(packet["license"], scope="unknown")),
        dict(packet, units=dict(packet["units"], total_shares="lots")),
        dict(packet, events=[*packet["events"], packet["events"][0]]),
        dict(packet, events=[*packet["events"], dict(packet["events"][0], version=2, document="same-day")]),
    ):
        _query(tmp_path, capsys, version, invalid, code=2)
    args = _args(version)
    args[5] = "0" * 64
    assert "digest" in data_report(tmp_path, capsys, "capital", *args, code=2)["error"]
    for closed in ("2024-05-01", "2024-05-09"):
        _query(tmp_path, capsys, version, packet, closed, code=2)


def test_raw_close_exact_through_full_catalog_precision(tmp_path, capsys):
    daily = json.loads((EXAMPLES / "directory-synthetic.json").read_text())
    price = "0.123456789012"
    daily["daily"][1].update(open=price, low=price, close=price, high=price, amount="24.6913578024")
    version = _version(tmp_path, capsys, daily)
    packet = json.loads(SAMPLE.read_text())
    packet["events"][0]["value"] = 9223372036854775807
    report = _query(tmp_path, capsys, version, packet)
    assert report["symbols"]["600083"]["total_market_cap"] == "1138687895533160744.889361032684"
