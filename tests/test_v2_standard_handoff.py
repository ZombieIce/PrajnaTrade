"""End-to-end Standard handoff via public CLI, with invented licensed controls only."""

import json
from hashlib import sha256

import pytest
from cli_helpers import data_report, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXAMPLES = repo_root() / "examples"
OPEN = ["2024-04-29", "2024-04-30", "2024-05-06", "2024-05-07", "2024-05-08"]
DAYS = ["2024-04-29", "2024-04-30", *[f"2024-05-0{i}" for i in range(1, 9)]]
LISTING = "2010-01-05"
DELISTING = "2024-05-07"
LICENSE = ("--archive-reference", "fixture-v1")


def table(columns, rows):
    return {"fields": columns.split(","), "rows": rows, "error_code": "0"}


def file_input(root, name, packet):
    raw = root / name
    raw.write_text(json.dumps(packet))
    return raw, sha256(raw.read_bytes()).hexdigest()


def commit(root, capsys, args, *, code=0, extra=()):
    plan = data_report(root, capsys, *args, "--preview")
    return data_report(root, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"],
                       *extra, code=code)


def board(root, capsys, issue):
    paths, hashes = [], []
    for i, shard in enumerate((DAYS[:5], DAYS[5:])):
        bars = {}
        for day in shard:
            if day not in OPEN:
                continue
            rows = [
                [day, symbol, "10", "11", "8", "9", "9", "100", "950", "0" if issue == "basis" else "3",
                 "" if issue == "turnover" and day == OPEN[0] else "0.25", "1", "", "", "", "", "", "0"]
                for symbol in ["sz.000066", *(["sh.600083"] if day < DELISTING else [])]
            ]
            if issue == "known_halt" and day == OPEN[1]:
                rows[0][2:12] = ["9", "9", "9", "9", "9", "", "", "3", "", "0"]
            bars[day] = table(
                "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,"
                "pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST",
                rows,
            )
        packet = {
            "calendar": table("calendar_date,is_trading_day", [[d, str(int(d in OPEN))] for d in shard]),
            "directory": table("code,code_name,ipoDate,outDate,type,status", [
                ["sh.600083", "Invented historical retirement", LISTING, DELISTING, "1", "0"],
                ["sz.000066", "Invented ongoing", LISTING, "", "1", "1"],
            ]),
            "bars": bars,
        }
        path, fingerprint = file_input(root, f"all-a-{i}", packet)
        paths.append(path)
        hashes.append(fingerprint)
    args = ("init-packs", "--source", "synthetic-baostock-sdk", "--market", "cn_main_board", "--pack", "daily",
            "--start", DAYS[0], "--end", DAYS[-1], "--synthetic-sha256", *hashes)
    plan = data_report(root, capsys, *args, "--preview")
    built = data_report(root, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"],
                        *LICENSE, "--synthetic-sdk", *paths, code=3 if issue == "known_halt" else 0)
    for path in paths:
        path.unlink()
    assert data_report(root, capsys, *args, "--offline", "--confirm-private-archive", plan["plan_id"], *LICENSE,
                       code=3 if issue == "known_halt" else 0)["collection_id"] == built["collection_id"]
    return built


def share(root, capsys, shard, kind, issue=None):
    day = shard["plan"]["interval"]["start"]
    if day == "2024-05-04":
        day = "2024-05-06"
    issuers = {
        "600083": {"exchange": "SSE", "delisting": DELISTING},
        "000066": {"exchange": "SZSE", "delisting": None},
    }
    if kind == "events":
        packet = json.loads((EXAMPLES / "capital-synthetic.json").read_bytes())
        template = packet["events"][0]
        effective = "2024-05-09" if issue == "future_event" else day
        if day == OPEN[0] and issue == "late_effective_event":
            effective = OPEN[1]
        packet["events"] = [
            dict(template, symbol=symbol, listing=LISTING, effective=effective,
                 document=f"fixture-original-{symbol}", published=day, received_at=None)
            for symbol in issuers
        ]
        packet["collected_at"] = "2024-05-10T18:00:00+08:00"
    else:
        packet = json.loads((EXAMPLES / "init-packs/universe.json").read_bytes())
        packet["calendar"] = {day: ["SSE", "SZSE"]}
        if issue in ("same_share_source", "same_share_source_case"):
            packet["source"] = json.loads((EXAMPLES / "capital-synthetic.json").read_bytes())["source"]
            if issue.endswith("_case"):
                packet["source"] = packet["source"].upper()
        packet["units"] = {"total_shares": "shares"}
        packet["securities"] = {
            symbol: {**item, "listing": LISTING, "board": "main", "security_type": "stock",
                     "delisting_announced_at": None} for symbol, item in issuers.items()
        }
        packet["collected_at"] = "2024-05-10T18:00:00+08:00"
        packet["observations"] = [
            {"available_at": f"{day}T18:00:00+08:00", "date": day, "field": "total_shares",
             "symbol": symbol, "value": 100001}
            for symbol in issuers if issue != "report_gap" or symbol == "000066"
        ]
    raw, checksum = file_input(root, f"{kind}-{day}", packet)
    result = commit(root, capsys, ("init-packs", "--pack", "universe", f"--local-share-{kind}", raw,
                    "--directory-version", shard["version_id"], "--input-source", packet["source"],
                    "--sha256", checksum, *LICENSE, "--expect-data-kind", "synthetic"))
    raw.unlink()
    return result["event_version" if kind == "events" else "version_id"]


def etf_price(root, capsys, issue):
    packet = json.loads((EXAMPLES / "sdk-daily-synthetic.json").read_bytes())
    fund = "sh.511260"
    dates = OPEN if issue not in ("calendar", "etf_gap") else [d for d in OPEN if d != "2024-05-07"]
    packet["calendar"] = table("calendar_date,is_trading_day", [
        [day, str(int(day in (dates if issue == "calendar" else OPEN)))] for day in DAYS
    ])
    row = packet["bars"][fund]["rows"][0]
    funds = ("--symbol", fund[3:])
    prices = {fund: {**packet["bars"][fund], "rows": [[day, *row[1:]] for day in dates]}}
    if issue == "etf_one_halt":
        prices[fund]["rows"][1] = [dates[1], fund, "", "", "", "", "", "0", "0", "3", "0"]
    directory = {fund: packet["directory"][fund]}
    if issue in ("late_listed_etf", "status_only_etf"):
        second = "sh.513300"
        funds += ("--symbol", second[3:])
        directory[second] = packet["directory"][second]
        prices[second] = packet["bars"][second]
        if issue == "late_listed_etf":
            directory[second]["rows"][0][2] = "2024-05-09"
            prices[second]["rows"] = []
        else:
            prices[second]["rows"] = [[day, second, "", "", "", "", "", "0", "0", "3", "0"] for day in OPEN]
    packet["bars"], packet["directory"] = prices, directory
    raw, checksum = file_input(root, "ETF", packet)
    args = ("minimal-etf", *funds, "--start", DAYS[0], "--end", DAYS[-1], "--synthetic-sha256", checksum)
    plan = data_report(root, capsys, *args, "--preview")
    result = data_report(root, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"],
                         *LICENSE, "--synthetic-sdk", raw)
    raw.unlink()
    return result["version_id"]


def selected(root, capsys, issue=None):
    markets = board(root, capsys, issue)
    shards = markets["packs"]["daily"]
    events = [share(root, capsys, shard, "events", issue) for shard in shards]
    reports = [share(root, capsys, shard, "report", issue) for shard in shards if issue != "no_report"]
    share_args = ("--share-report-versions", *reports) if reports else ()
    stock = commit(root, capsys, ("init-packs", "--daily-collection", markets["collection_id"],
                   "--share-event-versions", *events, *share_args), code=3)
    etf = etf_price(root, capsys, issue)
    prices = ("--etf-price-versions", etf) if issue != "no_etf" else ()
    etfs = ("511260", "513300") if issue in ("late_listed_etf", "status_only_etf") else ("511260",)
    chosen = commit(root, capsys, ("init-packs", "--stock-reference", stock["standard_version"],
                    "--etf-symbols", *etfs, *prices), code=3)
    return chosen["selected_standard_version"], [d["version_id"] for d in shards], events, reports, etf


def handoff(reference, kind="synthetic"):
    return ("init-packs", "--publish-standard", reference, "--expect-data-kind", kind)


@pytest.mark.parametrize("issue", [None, "known_halt", "etf_one_halt"])
def test_governed_handoff_preserves_licensed_typed_versions_and_exact_halt_boundary(tmp_path, capsys, issue):
    reference, board_ids, events, reports, etf = selected(tmp_path, capsys, issue)
    args = handoff(reference)
    preview = data_report(tmp_path, capsys, *args, "--preview")
    assert preview["status"] == "planned" and preview["requests"] == 0
    pre = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", "1" * 64, code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == pre
    result = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", preview["plan_id"])
    assert result["status"] == "recorded" and not result["decision_ready"]
    assert not result["formal_validation_eligible"] and not result["historical_coverage_verified"]
    assert result["data_kind"] == "synthetic"
    plan = result["plan"]
    assert plan["interval"] == {"start": DAYS[0], "end": DAYS[-1]} and plan["open_sessions"] == len(OPEN)
    assert [item["version_id"] for item in plan["stock_shards"]] == board_ids
    assert [item["event_version"] for item in plan["stock_shards"]] == events
    assert [item["report_version"] for item in plan["stock_shards"]] == reports
    assert [item["version_id"] for item in plan["etf_prices"]] == [etf]
    assert sum(s["status_only_halts"] for s in plan["stock_shards"]) == int(issue == "known_halt")
    fund = plan["etf_prices"][0]["etf_coverage"]["511260"]
    assert fund == {"in_scope_sessions": len(OPEN), "settled_quotes": len(OPEN) - int(issue == "etf_one_halt"),
                    "status_only_halts": int(issue == "etf_one_halt")}
    version = result["standard_handoff_version"]
    offline = ("init-packs", "--standard-handoff-version", version, "--expect-data-kind", "synthetic", "--offline")
    assert data_report(tmp_path, capsys, *offline) == result
    data_report(tmp_path, capsys, *handoff(reference, "real"), "--preview", code=2)
    data_report(tmp_path, capsys, *offline[:-2], "real", "--offline", code=2)


@pytest.mark.parametrize("issue", [
    "calendar", "etf_gap", "turnover", "future_event", "late_effective_event", "report_gap", "no_report", "no_etf",
])
def test_incomplete_or_wrong_scope_cannot_publish_handoff(tmp_path, capsys, issue):
    reference, *_ = selected(tmp_path, capsys, issue)
    pre = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    result = data_report(tmp_path, capsys, *handoff(reference), "--preview", code=3)
    assert result["status"] == "partial" and "standard_handoff_version" not in result
    assert result["gaps"] and "plan_id" not in result
    result = data_report(tmp_path, capsys, *handoff(reference), "--execute",
                         "--confirm-private-archive", "1" * 64, code=3)
    assert "standard_handoff_version" not in result
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == pre


def test_verified_offline_handoff_rechecks_exact_roster_share_approval_and_price_capture(tmp_path, capsys):
    reference, _stock, events, reports, etf = selected(tmp_path, capsys)
    result = commit(tmp_path, capsys, handoff(reference))
    version = result["standard_handoff_version"]
    reopen = ("init-packs", "--standard-handoff-version", version, "--expect-data-kind", "synthetic", "--offline")
    capture = data_report(tmp_path, capsys, "version", "--version", etf)["acquisition"]["capture_sha256"]
    report = data_report(tmp_path, capsys, "version", "--version", reports[-1])
    lake = tmp_path / "PrajnaData" / "market_data"
    first = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    copied = tmp_path / "shadow-lake"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", copied)
    for family, hashed in (
        ("pack_receipts", reference), ("pack_receipts", events[0]), ("pack_receipts", report["share_approval_id"]),
        ("daily_sources", capture),
    ):
        raw = lake / family / hashed[:2] / hashed
        body = raw.read_bytes()
        raw.unlink()
        data_report(tmp_path, capsys, *reopen, code=2)
        data_report(tmp_path, capsys, "storage", "space", code=2)
        assert not raw.exists()
        assert data_report(tmp_path, capsys, *reopen, "--data-root", copied) == result
        raw.write_bytes(body)
    assert data_report(tmp_path, capsys, *reopen) == result
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == first


def test_standard_offline_wrong_etf_type_does_not_read_its_bound_daily_payload(tmp_path, capsys, monkeypatch):
    from prajna_core.data import acquisition, capture_validation, market_versions

    _, _, _, reports, _ = selected(tmp_path, capsys)
    options = (
        "init-packs", "--standard-source", "synthetic-baostock-sdk", "--start", OPEN[0], "--end", OPEN[1],
        "--etf-symbols", "511260", "--etf-archive-reference", "fixture-v1",
        "--synthetic-sha256", "0" * 64, "1" * 64,
    )
    plan = data_report(tmp_path, capsys, *options, "--preview")

    def deny(*_args, **_kwargs):
        pytest.fail("Wrong market version type must be rejected by metadata alone")

    monkeypatch.setattr(market_versions, "_verify_payload", deny)
    monkeypatch.setattr(acquisition, "archived_pack", deny)
    monkeypatch.setattr(capture_validation, "archived_pack", deny)
    result = data_report(tmp_path, capsys, *options, "--confirm-private-archive", plan["plan_id"],
                         "--etf-price-version", reports[0], "--offline", code=3)
    assert result["packages"]["etf"]["reason"] == "exact_reference_not_verified"
    assert result["requests"] == 0


def test_standard_clock_and_historical_delisting_stay_observational(tmp_path, capsys):
    reference, board_ids, events, reports, etf = selected(tmp_path, capsys)
    result = commit(tmp_path, capsys, handoff(reference))
    early, late = result["plan"]["stock_shards"]
    assert early["dated_delisting_identities"] == late["dated_delisting_identities"] == 1
    assert early["clock_basis"] == late["clock_basis"] == "actual_receipt_only"
    assert early["last_evidence_at"]["close"] == early["collected_at"]
    assert late["event"]["source_assurance"] == "declaration_only"
    assert late["reported_reference"]["source_assurance"] == "declaration_only"
    assert not late["reported_reference"]["decision_input"] and not late["reported_reference"]["independence_verified"]
    assert late["reported_reference"]["declared_sources_distinct"]
    assert late["reported_reference"]["same_declared_grant"]
    assert result["plan"]["structural_coverage_start"] == OPEN[0] and result["reliable_start"] is None
    # #223 diagnostics are per underlying exact version, not a new decision capability.
    quote = data_report(tmp_path, capsys, "diagnose", "--version", board_ids[0], "--symbols", "600083",
                        "--fields", "close", "--purpose", "review")
    assert quote["publication"]["source_assurance"] == "synthetic_capture"
    assert len(events) == len(reports) == 2 and result["plan"]["etf_prices"][0]["version_id"] == etf
    data_report(tmp_path, capsys, "build-daily", "--version", result["standard_handoff_version"],
                "--symbols", "000066", "--fields", "close", "--start", OPEN[0], "--end", OPEN[1],
                "--as-of", "2024-04-30T18:00:00+08:00", code=2)


@pytest.mark.parametrize("issue, reason", [
    ("late_listed_etf", "etf_no_in_scope_sessions"),
    ("status_only_etf", "etf_no_settled_quote"),
    ("same_share_source", "same_declared_share_source"),
    ("same_share_source_case", "same_declared_share_source"),
])
def test_strict_handoff_refuses_pooled_etf_evidence_and_same_declared_share_origin(tmp_path, capsys, issue, reason):
    reference, *_ = selected(tmp_path, capsys, issue)
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    result = data_report(tmp_path, capsys, *handoff(reference), "--preview", code=3)
    gap = next(gap for gap in result["gaps"] if gap["code"] == reason)
    if issue in ("late_listed_etf", "status_only_etf"):
        assert gap["symbol"] == "513300"
        assert gap["status_only_halts"] == (len(OPEN) if issue == "status_only_etf" else 0)
        assert gap["settled_quotes"] == 0
    else:
        assert gap["same_declared_grant"]
    assert "standard_handoff_version" not in result
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
