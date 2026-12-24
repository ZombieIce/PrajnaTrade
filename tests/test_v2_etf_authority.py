"""Synthetic, transport-level checks of the ETF authority archive."""

import json
import sys
from calendar import monthrange
from datetime import date
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pyarrow.parquet as pq
import pytest
import yaml
from cli_helpers import module_cli
from test_etf_sync_cli import build_test_pdf

from prajna_core.contracts.data import DataRequirement
from prajna_core.data.etf_authority import acquire_supporting_archive
from prajna_core.data.provider_build import provider_build_writer

COLLECTED = "2025-01-08T15:20:00+08:00"
SSE_PDF = "/disclosure/fund/announcement/c/2025-01-01/560001_listing.pdf"
SZSE_PDF = "/disk03/finalpage/2025-01-02/test-listing.PDF"
HUB = "/www.sse.com.cn/disclosure/dealinstruc/closed/"
ANNUAL = "/www.sse.com.cn/disclosure/announcement/general/c/c_20241223_123456.shtml"
SSE_QUERY = "/query.sse.com.cn/commonQuery.do"
SZSE_QUERY = "/www.szse.cn/api/disc/announcement/annList"


@pytest.fixture
def authority(monkeypatch):
    responses = {
        HUB: '<a href="/disclosure/announcement/general/c/c_20241223_123456.shtml">'
             '关于上海证券交易所2025年全年休市安排的通知</a>',
        ANNUAL: "<h1>关于上海证券交易所2025年全年休市安排的通知</h1>"
                "<p>元旦：1月1日（星期三）休市，1月2日（星期四）起照常开市。</p>"
                "<p>清明节：4月4日（星期五）至4月6日（星期日）休市，4月7日起照常开市。</p>",
        SSE_QUERY: {
            "pageHelp": {"pageNo": 1, "pageCount": 1, "total": 1, "data": [
                {"TITLE": "合成基金上市交易公告书", "URL": SSE_PDF, "SSEDATE": "2025-01-01",
                 "SECURITY_CODE": "560001"},
            ]},
        },
        "/www.sse.com.cn" + SSE_PDF: build_test_pdf(
            "合成基金上市交易公告书 基金代码：560001 上市地点：上海证券交易所 上市交易日期：2025年1月2日",
        ),
        SZSE_QUERY: {"announceCount": 1, "data": [
            {"title": "合成基金上市交易公告书", "attachPath": SZSE_PDF, "publishTime": "2025-01-02 18:00:00",
             "secCode": ["159601"], "id": "synthetic-listing"},
        ]},
        "/disc.static.szse.cn/download" + SZSE_PDF: build_test_pdf(
            "合成基金上市交易公告书 基金代码：159601 上市地点：深圳证券交易所 上市交易日期：2025年1月3日",
        ),
        "/www.szse.cn/api/report/ShowReport/data": [
            {"metadata": {"catalogid": "1798", "tabkey": "tab1", "pagecount": 1, "recordcount": 1},
             "data": [{"zqdm": "159601", "tpsj": "1小时", "tpkssj": "2025-01-06 开市",
                       "fpkssj": "2025-01-06 10:30"}]},
        ],
        "/www.szse.cn/api/report/exchange/onepersistenthour/monthList": {"data": [
            {"jyrq": d.isoformat(), "jybz": str(int(d.weekday() < 5 and i not in (1, 7)))}
            for i in range(1, monthrange(2025, 1)[1] + 1) if (d := date(2025, 1, i))
        ]},
    }
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self._reply(body)

        def do_GET(self):
            self._reply(None)

        def _reply(self, body):
            target = urlsplit(self.path)
            params = {key: values[0] for key, values in parse_qs(target.query).items()}
            requests.append((target.path, params, body))
            fallback = responses.get((target.path, params.get("pageHelp.pageNo")), responses.get(target.path))
            value = responses.get((target.path, params.get("SECURITY_CODE")), fallback)
            if target.path.endswith("/fqkline/get") and "param" in params:
                code, _, start, stop, *_ = params["param"].split(",")
                days = responses.get(("test_quotes", code), [])
                value = {"code": 0, "data": {code: {"day": [day for day in days if start <= day[0] <= stop]}}}
            if target.path.endswith(("qfq.js", "hfq.js")):
                code, kind = target.path.split("/")[-2], target.path.split("/")[-1][:3]
                value = f'var {code}{kind}={{"total":1,"data":[{{"d":"1900-01-01","f":"1","s":"1","u":"0"}}]}};'
            if value is None:
                self.send_error(404)
                return
            if not isinstance(value, bytes):
                value = (value if isinstance(value, str) else json.dumps(value)).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(value)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv("PRAJNATRADE_TEST_PROVIDER_URL", f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setenv("PRAJNATRADE_TEST_ISOLATED", "1")
        try:
            yield responses, requests
        finally:
            server.shutdown()
            thread.join()


def _requirement():
    return DataRequirement(
        universe=["560001", "159601"], market="cn_etf", frequency="1d",
        price_basis="unadjusted", data_kinds=["bars", "status", "corporate_actions"],
        history_range="auto",
    )


def test_manifest_only_acquisition_imports_independent_authority_evidence(authority, tmp_path):
    _, requests = authority
    archived = []
    with provider_build_writer(tmp_path / "data") as writer:
        def archive(descriptor, raw, collected_at):
            archived.append((descriptor, raw))
            return writer.archive(descriptor, raw, collected_at)

        path = acquire_supporting_archive(
            _requirement(), tmp_path / "incoming", collected_at=COLLECTED, archive=archive,
        )
        manifest = json.loads(path.read_bytes())
        evidence = writer.import_evidence(path, manifest["evidence"])

    assert manifest["data_kind"] == "synthetic"
    assert manifest["stock_pool"]["securities"] == [
        {"symbol": "159601", "exchange": "SZSE", "lot_size": 100},
        {"symbol": "560001", "exchange": "SSE", "lot_size": 100},
    ]
    profiles = {e.metadata["request"]["symbol"]: e.payload for e in evidence
                if e.metadata["kind"] == "security_profile"}
    assert {symbol: row["listing_date"] for symbol, row in profiles.items()} == {
        "560001": "2025-01-02", "159601": "2025-01-03",
    }
    assert all("price_limit_rate" not in row for row in profiles.values())
    calendars = {e.metadata["request"]["exchange"]: e.payload["sessions"] for e in evidence
                 if e.metadata["kind"] == "exchange_calendar"}
    assert calendars == {
        "SSE": ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"],
        "SZSE": ["2025-01-02", "2025-01-03", "2025-01-06"],
    }
    status = {e.metadata["request"]["symbol"]: e for e in evidence if e.metadata["kind"] == "trading_status"}
    assert status["560001"].payload["records"] == []
    assert status["159601"].payload["records"] == [{
        "date": "2025-01-06", "status": "partial_halt",
        "halt": {"start": "2025-01-06T09:30:00+08:00", "end": "2025-01-06T10:30:00+08:00"},
    }]
    coverage = status["159601"].payload["authority_coverage"]
    assert coverage["through"] == "2025-01-07"
    assert len(archived) == len(requests)
    assert all(descriptor["data_kind"] == "synthetic" for descriptor, _ in archived)
    assert set(coverage["disclosure_sha256"]) <= {sha256(raw).hexdigest() for _, raw in archived}
    assert all(body["seDate"][1] == "2025-01-07" for _, _, body in requests if body)


def _sse_notice(responses, title, day, text):
    query = responses[SSE_QUERY]["pageHelp"]
    filename = f"/disclosure/fund/announcement/c/{day}/560001_{query['total']}.pdf"
    query["data"].append({"TITLE": title, "URL": filename, "SSEDATE": day, "SECURITY_CODE": "560001"})
    query["total"] += 1
    responses["/www.sse.com.cn" + filename] = build_test_pdf(text)
    return responses["/www.sse.com.cn" + filename]


def test_action_archive_keeps_issuer_terms_and_does_not_require_prelisting_conversion_ratio(authority, tmp_path):
    responses, _ = authority
    _sse_notice(
        responses, "基金份额折算公告", "2025-01-01",
        "基金代码：560001 基金份额折算日：2025年1月1日 折算结果另行公告",
    )
    dividend = _sse_notice(
        responses, "基金分红公告", "2025-01-03",
        "基金代码：560001 本次分红方案（单位：元/10份）0.5\n"
        "权益登记日2025年1月6日 除息日2025年1月7日 现金红利发放日2025年1月8日（场内）",
    )
    split = _sse_notice(
        responses, "基金份额拆分公告", "2025-01-03",
        "基金代码：560001 基金份额折算日：2025年1月6日 拆分比例：2.0",
    )
    _sse_notice(
        responses, "基金临时停牌公告", "2025-01-03",
        "基金代码：560001 本基金将于2025年1月6日全天停牌。",
    )
    page = responses[SSE_QUERY]["pageHelp"]
    page["pageCount"] = 2
    responses[(SSE_QUERY, "2")] = {"pageHelp": {**page, "pageNo": 2, "data": [page["data"].pop()]}}
    with provider_build_writer(tmp_path / "data") as writer:
        path = acquire_supporting_archive(
            _requirement(), tmp_path / "incoming", collected_at=COLLECTED, archive=writer.archive,
        )
        evidence = writer.import_evidence(path, json.loads(path.read_bytes())["evidence"])
    cash, = [item for item in evidence if item.metadata["kind"] == "dividend_announcement"]
    shares, = [item for item in evidence if item.metadata["kind"] == "share_adjustment_announcement"]
    assert cash.metadata["source_role"] == "issuer_announcement"
    assert cash.payload["record_date"] == "2025-01-06"
    assert cash.payload["ex_date"] == "2025-01-07"
    assert cash.payload["pay_date"] == "2025-01-08"
    assert cash.payload["amount"] == 0.5 and cash.payload["amount_unit"] == "per_10_shares"
    assert shares.payload["ratio"] == 2 and shares.payload["ex_date"] == "2025-01-06"
    assert cash.metadata["original"]["sha256"] == sha256(dividend).hexdigest()
    assert shares.metadata["original"]["sha256"] == sha256(split).hexdigest()
    sse_status, = [e for e in evidence if e.metadata["kind"] == "trading_status"
                   and e.metadata["request"]["symbol"] == "560001"]
    assert sse_status.payload["records"][0]["status"] == "suspended"
    assert not any(e.payload.get("symbol") == "560001" and e.metadata["kind"] == "dividend_query"
                   for e in evidence)


@pytest.mark.parametrize("amount", ["", "0.0"])
def test_nonpositive_or_missing_dividend_amount_does_not_publish_zero_coverage(authority, tmp_path, amount):
    responses, _ = authority
    _sse_notice(
        responses, "合成基金分红公告", "2025-01-03",
        f"基金代码：560001 本次分红方案（单位：元/10份）\n{amount}\n"
        "现金红利发放日2025年1月8日（场内） 权益登记日2025年1月6日 除息日2025年1月7日",
    )
    destination = tmp_path / "incoming"
    with provider_build_writer(tmp_path / "data") as writer:
        with pytest.raises(ValueError, match="Unsupported dividend_announcement terms; cannot verify action coverage"):
            acquire_supporting_archive(_requirement(), destination, collected_at=COLLECTED, archive=writer.archive)
    assert not (destination / "supporting-archive.json").exists()


def test_sync_restarts_incomplete_mutable_disclosure_enumeration(authority, tmp_path):
    responses, requests = authority
    configure_both_venues(responses)
    add_three_sse_fixtures(responses)
    strategies, data = tmp_path / "strategies", tmp_path / "data"
    strategies.mkdir()
    define = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                        "--pool", "560001", "560002", "560003", "560004", "159601",
                        "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path)
    assert define.returncode == 0, define.stderr
    args = ("--strategies-root", strategies, "--data-root", data, "--strategy", "etf_daily",
            "--collected-at", COLLECTED)

    page_one = responses[SSE_QUERY]["pageHelp"]
    page_one.update(total=2, pageCount=2)
    responses[SSE_QUERY, "2"] = None
    failed = module_cli("prajna_core.data", "sync", *args, cwd=tmp_path)
    report = json.loads(failed.stdout)
    assert failed.returncode == 2 and report["status"] == "blocked", report
    assert [params["pageHelp.pageNo"] for path, params, _ in requests
            if path == SSE_QUERY and params["SECURITY_CODE"] == "560001"] == ["1", "2"]

    # A publisher can correct an earlier page without changing metadata.
    # After the outage the complete enumeration must use the corrected listing.
    corrected_pdf = SSE_PDF.replace("_listing.pdf", "_corrected_listing.pdf")
    responses["/www.sse.com.cn" + corrected_pdf] = responses["/www.sse.com.cn" + SSE_PDF]
    page_one["data"][0]["URL"] = corrected_pdf
    responses[SSE_QUERY, "2"] = {"pageHelp": {**page_one, "pageNo": 2, "data": [
        {**page_one["data"][0], "TITLE": "合成基金例行报告", "URL": SSE_PDF},
    ]}}
    requests.clear()
    recovered = module_cli("prajna_core.data", "sync", *args, cwd=tmp_path)
    report = json.loads(recovered.stdout)
    assert recovered.returncode == 0 and report["status"] == "ready", report
    assert [params["pageHelp.pageNo"] for path, params, _ in requests
            if path == SSE_QUERY and params["SECURITY_CODE"] == "560001"] == ["1", "2"]
    assert any(path == "/www.sse.com.cn" + corrected_pdf for path, _, _ in requests)
    assert not any(path in {"/www.sse.com.cn" + SSE_PDF, SZSE_QUERY, ANNUAL} for path, _, _ in requests)


@pytest.mark.parametrize("failure", ["empty_disclosures", "truncated_disclosures", "missing_sse_year", "missing_szse_day"])
def test_incomplete_authority_does_not_publish_coverage(authority, tmp_path, failure):
    responses, _ = authority
    match = {
        "empty_disclosures": r"SSE 560001 disclosures.*coverage is unconfirmed",
        "truncated_disclosures": r"SSE 560001 disclosures.*received 1 of 2",
        "missing_sse_year": "SSE calendar.*annual closure notice for 2025",
        "missing_szse_day": "SZSE calendar.*calendar is incomplete",
    }[failure]
    if failure == "empty_disclosures":
        responses[SSE_QUERY]["pageHelp"].update(total=0, pageCount=0, data=[])
    elif failure == "truncated_disclosures":
        responses[SSE_QUERY]["pageHelp"]["total"] = 2
    elif failure == "missing_sse_year":
        responses[HUB] = "<p>Not a closure index</p>"
    else:
        responses["/www.szse.cn/api/report/exchange/onepersistenthour/monthList"]["data"].pop()
    originals = []

    def archive(descriptor, raw, collected_at):
        originals.append(descriptor["source"])
        return {}

    destination = tmp_path / "incoming"
    with pytest.raises(ValueError, match=match):
        acquire_supporting_archive(_requirement(), destination, collected_at=COLLECTED, archive=archive)
    assert "https://query.sse.com.cn/commonQuery.do" in originals
    assert not (destination / "supporting-archive.json").exists()


@pytest.mark.parametrize("is_extension", [False, True])
def test_sse_supplemental_closure_changes_only_its_own_calendar(authority, tmp_path, is_extension):
    responses, _ = authority
    extra = "/disclosure/announcement/general/c/c_20250106_123456.shtml"
    responses[HUB] += f'<a href="{extra}">关于2025年临时休市安排的通知</a>'
    if is_extension:
        responses[ANNUAL] += "<p>春节：1月6日休市。</p>"
        responses["/www.sse.com.cn" + extra] = "<p>春节休市时间延长至1月7日（星期二）。</p>"
    else:
        responses["/www.sse.com.cn" + extra] = "<p>1月6日临时休市。</p>"
    with provider_build_writer(tmp_path / "data") as writer:
        path = acquire_supporting_archive(
            _requirement(), tmp_path / "incoming", collected_at=COLLECTED, archive=writer.archive,
        )
        evidence = writer.import_evidence(path, json.loads(path.read_bytes())["evidence"])
    calendars = {item.metadata["request"]["exchange"]: item.payload["sessions"] for item in evidence
                 if item.metadata["kind"] == "exchange_calendar"}
    assert "2025-01-06" not in calendars["SSE"]
    assert "2025-01-06" in calendars["SZSE"]
    assert ("2025-01-07" not in calendars["SSE"]) == is_extension


def test_empty_szse_halt_report_cannot_override_issuer_halt_notice(authority, tmp_path):
    responses, _ = authority
    halt_pdf = "/disk03/finalpage/2025-01-03/test-halt.PDF"
    responses[SZSE_QUERY]["data"].append({
        "title": "基金临时停牌公告", "attachPath": halt_pdf, "publishTime": "2025-01-03 18:00:00",
        "secCode": ["159601"], "id": "synthetic-halt",
    })
    responses[SZSE_QUERY]["announceCount"] = 2
    responses["/disc.static.szse.cn/download" + halt_pdf] = build_test_pdf(
        "基金代码：159601 本基金将于2025年1月6日开市起至当日10:30停牌。",
    )
    report, = responses["/www.szse.cn/api/report/ShowReport/data"]
    report["metadata"].update(recordcount=0, pagecount=0)
    report["data"].clear()
    with provider_build_writer(tmp_path / "data") as writer:
        with pytest.raises(ValueError, match="SZSE 159601.*1798 report lacks.*2025-01-06"):
            acquire_supporting_archive(
                _requirement(), tmp_path / "incoming", collected_at=COLLECTED, archive=writer.archive,
            )


def configure_both_venues(responses):
    """Give the isolated transport fixture one common cross-venue interval."""
    calendar = responses["/www.szse.cn/api/report/exchange/onepersistenthour/monthList"]["data"]
    next(row for row in calendar if row["jyrq"] == "2025-01-07")["jybz"] = "1"
    for code, days in {"sh560001": (2, 3, 6, 7), "sz159601": (3, 6, 7)}.items():
        responses["test_quotes", code] = [
            [f"2025-01-{day:02}", "1.001", "1.002", "1.003", "1.000", "100"] for day in days
        ]


def test_public_manifest_to_dev_without_handcrafted_authority(authority, tmp_path):
    responses, requests = authority
    configure_both_venues(responses)
    strategies, data = tmp_path / "strategies", tmp_path / "PrajnaData"
    strategies.mkdir()
    define = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                        "--pool", "560001", "159601", "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path)
    assert define.returncode == 0, define.stderr
    args = ("--strategies-root", strategies, "--data-root", data, "--strategy", "etf_daily",
            "--collected-at", COLLECTED)
    plan = module_cli("prajna_core.data", "plan", *args, cwd=tmp_path)
    assert plan.returncode == 0, plan.stderr
    assert not requests and not data.exists()
    assert json.loads(plan.stdout)["common_interval"] is None
    sync = module_cli("prajna_core.data", "sync", *args, cwd=tmp_path)
    receipt = json.loads(sync.stdout)
    assert sync.returncode == 0, receipt
    assert receipt["status"] == "ready" and receipt["data_kind"] == "synthetic"
    assert receipt["scope"] == "authority"
    archive = data / "market_data/auto_history/builds" / receipt["build_id"] / "manifest.json"
    original = json.loads(archive.read_bytes())
    assert (original["scope"], original["data_kind"]) == ("authority", "synthetic")
    assert receipt["symbols"]["560001"]["history"]["sessions"] == 4
    assert receipt["symbols"]["159601"]["history"]["sessions"] == 3
    assert receipt["common_interval"] == {"start": "2025-01-03", "end": "2025-01-07", "sessions": 3}
    bars = pq.read_table(data / "dev_snapshots" / receipt["dev_snapshot_id"] / "bars.parquet").to_pylist()
    assert {row["date"] for row in bars} == {"2025-01-03", "2025-01-06"}
    assert len(bars) == 4
    assert all(row["open"] == 1.001 and row["volume"] == 10_000 for row in bars)
    assert any(path.endswith("/fqkline/get") for path, _, _ in requests)
    requests.clear()
    again = module_cli("prajna_core.data", "sync", *args, cwd=tmp_path)
    assert again.returncode == 0, again.stdout
    assert json.loads(again.stdout)["dev_snapshot_id"] == receipt["dev_snapshot_id"]
    assert not any(path.endswith("/fqkline/get") for path, _, _ in requests)
    requests.clear()
    replay_root = tmp_path / "ReplayData"
    rebuilt = module_cli("prajna_core.data", "rebuild", "--strategies-root", strategies,
                         "--data-root", data, "--build", receipt["build_id"],
                         "--replay-data-root", replay_root, cwd=tmp_path)
    assert rebuilt.returncode == 0, rebuilt.stdout
    assert json.loads(rebuilt.stdout) == {
        "status": "reproduced", "scope": "replay", "data_kind": "synthetic",
        "build_id": receipt["build_id"], "snapshot_id": receipt["snapshot_id"],
    }
    assert not requests
    assert next((replay_root / "market_data/auto_history/builds").glob("*/raw_bars.parquet")).is_file()
    saved_replay = replay_root / "market_data/auto_history/replays" / f"{receipt['build_id']}.json"
    assert json.loads(saved_replay.read_bytes()) == json.loads(rebuilt.stdout)



@pytest.mark.parametrize(("posted", "visible"), [("2025-01-03 18:00:00", True), ("2025-01-07 18:00:00", False)])
def test_matched_szse_halt_uses_issuer_availability_only_when_timely(authority, tmp_path, posted, visible):
    responses, _ = authority
    configure_both_venues(responses)
    halt_pdf = "/disk03/finalpage/2025-01-03/test-halt.PDF"
    responses[SZSE_QUERY]["data"].append({
        "title": "基金临时停牌公告", "attachPath": halt_pdf, "publishTime": posted,
        "secCode": ["159601"], "id": "synthetic-halt",
    })
    responses[SZSE_QUERY]["announceCount"] = 2
    responses["/disc.static.szse.cn/download" + halt_pdf] = build_test_pdf(
        "基金代码：159601 本基金将于2025年1月6日开市起至当日10:30停牌。",
    )
    strategies, data = tmp_path / "strategies", tmp_path / "PrajnaData"
    strategies.mkdir()
    define = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                        "--pool", "560001", "159601", "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path)
    assert define.returncode == 0, define.stderr
    sync = module_cli("prajna_core.data", "sync", "--strategies-root", strategies, "--data-root", data,
                      "--strategy", "etf_daily", "--collected-at", COLLECTED, cwd=tmp_path)
    assert sync.returncode == 0, sync.stdout or sync.stderr
    receipt = json.loads(sync.stdout)
    root = data / "dev_snapshots" / receipt["dev_snapshot_id"]
    rows = pq.read_table(root / "bars.parquet").to_pylist()
    assert any(x["symbol"] == "159601" and x["date"] == "2025-01-06" for x in rows)
    status = pq.read_table(root / "trading_status.parquet").to_pylist()
    halt = [x for x in status if x["symbol"] == "159601" and x["date"] == "2025-01-06"]
    if visible:
        assert halt[0]["trading_status"] == "partial_halt"
        assert halt[0]["status_available_at"] == "2025-01-03T18:00:00+08:00"
        assert halt[0]["halt"]["end"] == "2025-01-06T10:30:00+08:00"
    else:
        assert not halt



def test_failed_authority_retry_keeps_prior_verified_coverage_and_current_blocker(authority, tmp_path):
    responses, requests = authority
    configure_both_venues(responses)
    strategies, data = tmp_path / "strategies", tmp_path / "PrajnaData"
    strategies.mkdir()
    define = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                        "--pool", "560001", "159601", "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path)
    assert define.returncode == 0, define.stderr
    args = ("--strategies-root", strategies, "--data-root", data, "--strategy", "etf_daily",
            "--collected-at", COLLECTED)
    ready = module_cli("prajna_core.data", "sync", *args, cwd=tmp_path)
    assert ready.returncode == 0, ready.stdout or ready.stderr
    verified = json.loads(ready.stdout)

    del responses[SSE_QUERY]
    refresh_args = (*args[:-2], "--collected-at", "2025-01-08T15:45:00+08:00")
    retry = module_cli("prajna_core.data", "sync", *refresh_args, cwd=tmp_path)
    assert retry.returncode == 2
    assert json.loads(retry.stdout)["stage"] == "authority"
    requests.clear()
    planned = module_cli("prajna_core.data", "plan", *refresh_args, cwd=tmp_path)
    assert planned.returncode == 0, planned.stdout or planned.stderr
    report = json.loads(planned.stdout)
    assert "build_id" not in report and "dev_snapshot_id" not in report
    assert report["previous_ready"]["build_id"] == verified["build_id"]
    assert report["previous_coverage"]["common_interval"] == verified["common_interval"]
    assert report["previous_coverage"]["symbols"]["560001"]["observed"] == [["2025-01-02", "2025-01-07"]]
    assert report["last_sync_status"] == "blocked"
    assert report["blockers"][0]["category"] == "authority_evidence_unverified"
    assert not requests


def test_manifest_recovery_and_archive_replay_preserve_observed_time(authority, tmp_path):
    responses, requests = authority
    configure_both_venues(responses)
    for exchange_code in ("sh560001", "sz159601"):
        responses["test_quotes", exchange_code].extend(
            [[f"2025-01-{d:02}", "1.001", "1.003", "1.004", "1.000", "100"] for d in (8, 9, 10)]
        )
    key = ("test_quotes", "sh560001")
    day = "2025-01-06"
    quote = next(row for row in responses[key] if row[0] == day)
    responses[key].remove(quote)
    strategies, data = tmp_path / "strategies", tmp_path / "PrajnaData"
    strategies.mkdir()
    define = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                        "--pool", "560001", "159601", "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path)
    assert define.returncode == 0, define.stderr
    roots = ("--strategies-root", strategies, "--data-root", data)
    args = (*roots, "--strategy", "etf_daily")
    incomplete = module_cli("prajna_core.data", "sync", *args,
                            "--collected-at", "2025-01-11T15:20:00+08:00", cwd=tmp_path)
    assert incomplete.returncode == 2, incomplete.stdout or incomplete.stderr
    assert json.loads(incomplete.stdout)["symbols"]["560001"]["missing_dates"] == [day]

    responses[key].append(quote)
    responses[key].sort()
    collected = "2025-01-11T15:29:00+08:00"
    requests.clear()
    recovered = module_cli("prajna_core.data", "sync", *args, "--collected-at", collected, cwd=tmp_path)
    assert recovered.returncode == 2, recovered.stdout or recovered.stderr
    receipt = json.loads(recovered.stdout)
    assert receipt["symbols"]["560001"]["missing_dates"] == []
    assert receipt["status"] == "valuation_incomplete"
    artifact = receipt["exploratory"]
    assert [query["param"].split(",")[:4] for path, query, _ in requests if path.endswith("/fqkline/get")] == [
        ["sh560001", "day", day, day]
    ]
    build = data / "market_data/auto_history/builds" / artifact["build_id"] / "raw_bars.parquet"
    raw = next(row for row in pq.read_table(build).to_pylist() if row["symbol"] == "560001" and row["date"] == day)
    assert raw["open"] == 1.001 and raw["available_at"] == collected
    dev = data / "dev_snapshots" / artifact["dev_snapshot_id"] / "bars.parquet"
    assert not any(row["symbol"] == "560001" and row["date"] == day for row in pq.read_table(dev).to_pylist())
    status = pq.read_table(dev.with_name("trading_status.parquet")).to_pylist()
    next_day = next(row for row in status if row["symbol"] == "560001" and row["date"] == "2025-01-07")
    assert next_day["previous_close"] is None
    assert next_day["previous_close_available_at"] is None

    requests.clear()
    replay = tmp_path / "ReplayData"
    result = module_cli("prajna_core.data", "rebuild", *roots, "--build", artifact["build_id"],
                        "--replay-data-root", replay, cwd=tmp_path)
    assert result.returncode == 0, result.stdout or result.stderr
    assert json.loads(result.stdout)["build_id"] == artifact["build_id"]
    replayed = replay / build.relative_to(data)
    assert pq.read_table(replayed).to_pylist() == pq.read_table(build).to_pylist()
    assert not requests


def add_three_sse_fixtures(responses):
    for symbol in ("560002", "560003", "560004"):
        pdf = f"/disclosure/fund/announcement/c/2025-01-01/{symbol}_listing.pdf"
        responses[SSE_QUERY, symbol] = {"pageHelp": {"pageNo": 1, "pageCount": 1, "total": 1, "data": [
            {"TITLE": "合成基金上市交易公告书", "URL": pdf, "SSEDATE": "2025-01-01",
             "SECURITY_CODE": symbol},
        ]}}
        responses["/www.sse.com.cn" + pdf] = build_test_pdf(
            f"合成基金上市交易公告书 基金代码：{symbol} 上市地点：上海证券交易所 上市交易日期：2025年1月2日",
        )
        responses["test_quotes", "sh" + symbol] = [
            [f"2025-01-{day:02}", "1.001", "1.002", "1.003", "1.000", "100"] for day in (2, 3, 6, 7, 8)
        ]


def test_outage_keeps_incremental_prices_and_existing_build(authority, tmp_path):
    responses, requests = authority
    configure_both_venues(responses)
    add_three_sse_fixtures(responses)
    strategies, data = tmp_path / "strategies", tmp_path / "PrajnaData"
    strategies.mkdir()
    define = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                        "--pool", "560001", "560002", "560003", "560004", "159601", "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path)
    assert define.returncode == 0, define.stderr
    args = ("--strategies-root", strategies, "--data-root", data, "--strategy", "etf_daily")
    original = module_cli("prajna_core.data", "sync", *args, "--collected-at", COLLECTED, cwd=tmp_path)
    assert original.returncode == 0, original.stdout
    old = json.loads(original.stdout)
    old_projection = data / "dev_snapshots" / old["dev_snapshot_id"] / "projection.json"
    old_bytes = old_projection.read_bytes()

    listing = responses.pop(SZSE_QUERY)
    next_time = "2025-01-08T15:45:00+08:00"
    # SSE annual calendar also covers Jan 8; no authoritative data for SZSE
    # Jan 8 are available while the disclosure endpoint is down.
    responses["test_quotes", "sh560001"].append(["2025-01-08", "1.001", "1.002", "1.003", "1.000", "100"])
    responses["test_quotes", "sz159601"].append(["2025-01-08", "1.001", "1.002", "1.003", "1.000", "100"])
    requests.clear()
    partial = module_cli("prajna_core.data", "sync", *args, "--collected-at", next_time, cwd=tmp_path)
    receipt = json.loads(partial.stdout)
    assert partial.returncode in (2, 3), receipt
    assert old_projection.read_bytes() == old_bytes
    assert "dev_snapshot_id" not in receipt
    assert receipt["previous_ready"]["build_id"] == old["build_id"]
    assert receipt["previous_ready"]["scope"] == "authority"
    assert receipt["previous_ready"]["data_kind"] == "synthetic"
    price_calls = [query["param"].split(",")[:4] for path, query, _ in requests if path.endswith("/fqkline/get")]
    assert ["sh560001", "day", "2025-01-08", "2025-01-08"] in price_calls
    assert receipt["symbols"]["560001"]["observed"][-1][-1] == "2025-01-08"
    assert any(row["symbol"] == "159601" for row in receipt["blockers"])

    responses[SZSE_QUERY] = listing
    requests.clear()
    recovered = module_cli("prajna_core.data", "sync", *args, "--collected-at", next_time, cwd=tmp_path)
    assert recovered.returncode == 0, recovered.stdout
    latest = json.loads(recovered.stdout)
    assert latest["common_interval"]["end"] == "2025-01-08"
    assert not any(query.get("param", "").startswith("sh560001,") for _, query, _ in requests)
    assert old_projection.read_bytes() == old_bytes
    assert not any(path == SSE_QUERY or path.startswith("/www.sse.com.cn/") for path, _, _ in requests)
    requests.clear()
    unchanged = module_cli("prajna_core.data", "sync", *args, "--collected-at", next_time, cwd=tmp_path)
    assert unchanged.returncode == 0, unchanged.stdout
    assert json.loads(unchanged.stdout)["build_id"] == latest["build_id"]
    assert not requests


def test_sync_resume_reuses_verified_venue_downloads(authority, tmp_path):
    responses, requests = authority
    configure_both_venues(responses)
    add_three_sse_fixtures(responses)
    strategies, data = tmp_path / "strategies", tmp_path / "data"
    strategies.mkdir()
    define = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                        "--pool", "560001", "560002", "560003", "560004", "159601",
                        "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path)
    assert define.returncode == 0, define.stderr
    args = ("--strategies-root", strategies, "--data-root", data, "--strategy", "etf_daily")
    first_pdf = "/www.sse.com.cn" + SSE_PDF
    later_pdf = first_pdf.replace("_listing.pdf", "_listing2.pdf")
    page = responses[SSE_QUERY]["pageHelp"]
    page["total"] = 2
    page["data"].append({**page["data"][0], "URL": later_pdf.removeprefix("/www.sse.com.cn")})
    failed = module_cli("prajna_core.data", "sync", *args, "--collected-at", COLLECTED, cwd=tmp_path)
    receipt = json.loads(failed.stdout)
    assert failed.returncode == 2 and receipt["status"] == "blocked", receipt
    assert all(any(path == expected for path, _, _ in requests) for expected in (first_pdf, later_pdf))

    responses[later_pdf] = responses[first_pdf]
    requests.clear()
    recovered = module_cli("prajna_core.data", "sync", *args, "--collected-at", COLLECTED, cwd=tmp_path)
    assert recovered.returncode == 0, recovered.stdout or recovered.stderr
    assert [path for path, _, _ in requests if path.startswith(("/www.sse.com.cn/", "/query.sse.com.cn/"))] == [later_pdf]

    responses["test_quotes", "sh560001"].append(["2025-01-08", "1.001", "1.002", "1.003", "1.000", "100"])
    responses["test_quotes", "sz159601"].append(["2025-01-08", "1.001", "1.002", "1.003", "1.000", "100"])
    requests.clear()
    advanced = module_cli("prajna_core.data", "sync", *args, "--collected-at", "2025-01-08T15:45:00+08:00", cwd=tmp_path)
    assert advanced.returncode == 0, advanced.stdout or advanced.stderr
    assert any(path == SSE_QUERY for path, _, _ in requests), "Mutable listings still require revalidation"
    assert not any(path in {first_pdf, later_pdf, ANNUAL} for path, _, _ in requests)


def test_narrow_package_reuses_cached_bars_without_expanding_authorized_history(authority, tmp_path):
    responses, requests = authority
    configure_both_venues(responses)
    add_three_sse_fixtures(responses)
    strategies, data = tmp_path / "strategies", tmp_path / "data"
    strategies.mkdir()
    args = ("--strategies-root", strategies, "--data-root", data, "--collected-at", COLLECTED)
    for name in ("wide", "narrow"):
        define = module_cli("prajna_core.registry.define", "--strategies-root", strategies, "--strategy-id", name,
                            "--pool", "560001", "560002", "560003", "560004", "159601", "--frequency", "1d", "--date-axis", "authority",
                            "--confirm", cwd=tmp_path)
        assert define.returncode == 0, define.stderr

    wide = module_cli("prajna_core.data", "sync", *args, "--strategy", "wide", cwd=tmp_path)
    assert wide.returncode == 0, wide.stdout or wide.stderr
    manifest = strategies / "narrow" / "manifest.yaml"
    version = yaml.safe_load(manifest.read_text())
    version["data_requirements"][0]["history_range"] = {"start": "2025-01-03", "end": "2025-01-06"}
    manifest.write_text(yaml.safe_dump(version))
    requests.clear()
    narrow = module_cli("prajna_core.data", "sync", *args, "--strategy", "narrow", cwd=tmp_path)
    result = json.loads(narrow.stdout)
    assert narrow.returncode == 0, result
    assert result["common_interval"] == {"start": "2025-01-03", "end": "2025-01-06", "sessions": 2}
    assert not any(path.endswith("/fqkline/get") for path, _, _ in requests)
    rows = pq.read_table(data / "market_data/auto_history/builds" / result["build_id"] / "raw_bars.parquet")
    assert set(rows.column("date").to_pylist()) == {"2025-01-03", "2025-01-06"}
    replay = module_cli("prajna_core.data", "rebuild", "--strategies-root", strategies, "--data-root", data,
                        "--build", result["build_id"], "--replay-data-root", tmp_path / "replayed", cwd=tmp_path)
    assert replay.returncode == 0, replay.stdout or replay.stderr
    assert json.loads(replay.stdout)["build_id"] == result["build_id"]

    # A later refresh adds a new disjoint cache fragment. Nothing in the
    # narrow package changed, so its archive identity must remain stable.
    for code in ("sh560001", "sz159601"):
        responses["test_quotes", code].append(["2025-01-08", "1.001", "1.002", "1.003", "1.000", "100"])
    advanced = module_cli("prajna_core.data", "sync", *args[:-2], "--collected-at", "2025-01-08T15:45:00+08:00",
                          "--strategy", "wide", cwd=tmp_path)
    assert advanced.returncode == 0, advanced.stdout or advanced.stderr
    rerun = module_cli("prajna_core.data", "sync", *args, "--strategy", "narrow", cwd=tmp_path)
    assert rerun.returncode == 0, rerun.stdout or rerun.stderr
    assert json.loads(rerun.stdout)["build_id"] == result["build_id"]


@pytest.mark.parametrize("ex_date", ["2025-01-03", "2025-01-07"])
def test_explicit_history_scopes_dividend_economics_not_archived_evidence(authority, tmp_path, ex_date):
    responses, requests = authority
    configure_both_venues(responses)
    add_three_sse_fixtures(responses)
    original = _sse_notice(
        responses, "基金分红公告", "2025-01-02",
        "基金代码：560001 本次分红方案（单位：元/10份）0.5\n"
        f"权益登记日2025年1月{2 if ex_date.endswith('03') else 6}日 "
        f"除息日2025年1月{int(ex_date[-2:])}日 现金红利发放日2025年1月8日（场内）",
    )
    strategies, data = tmp_path / "strategies", tmp_path / "data"
    strategies.mkdir()
    defined = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                         "--pool", "560001", "560002", "560003", "560004", "159601", "--frequency", "1d", "--date-axis", "authority",
                         "--confirm", cwd=tmp_path)
    assert defined.returncode == 0, defined.stderr
    manifest = strategies / "etf_daily" / "manifest.yaml"
    package = yaml.safe_load(manifest.read_text())
    package["data_requirements"][0]["history_range"] = {"start": "2025-01-06", "end": "2025-01-07"}
    manifest.write_text(yaml.safe_dump(package))
    roots = ("--strategies-root", strategies, "--data-root", data)
    synced = module_cli("prajna_core.data", "sync", *roots, "--strategy", "etf_daily",
                        "--collected-at", COLLECTED, cwd=tmp_path)
    result = json.loads(synced.stdout)
    if ex_date == "2025-01-07":
        # Neutral-only vendor factors cannot corroborate the in-window issuer terms.
        assert synced.returncode == 2 and result["status"] == "blocked", result
        assert any("lacks matching Sina factor evidence" in b["reason"] for b in result["blockers"])
        assert "build_id" not in result
        return

    # A pre-start entitlement with an in-window payment is not a cash event
    # for a portfolio started inside this authorized research interval.
    assert synced.returncode == 0 and result["status"] == "ready", result
    # Two authorized sessions only; no quote required for the earlier ex-date.
    assert result["common_interval"] == {"start": "2025-01-06", "end": "2025-01-07", "sessions": 2}
    build = data / "market_data/auto_history/builds" / result["build_id"]
    archive = json.loads((build / "manifest.json").read_bytes())
    dividend, = [r for r in archive["build"]["evidence"] if r["kind"] == "dividend_announcement"]
    assert dividend["original"]["sha256"] == sha256(original).hexdigest()
    assert pq.read_table(build / "corporate_actions.parquet").num_rows == 0
    assert pq.read_table(build / "dividend_facts.parquet").num_rows == 0
    assert all(query.get("param", "").split(",")[2] >= "2025-01-06"
               for path, query, _ in requests if path.endswith("/fqkline/get"))
    requests.clear()
    replay = module_cli("prajna_core.data", "rebuild", *roots, "--build", result["build_id"],
                        "--replay-data-root", tmp_path / "replay", cwd=tmp_path)
    assert replay.returncode == 0 and json.loads(replay.stdout)["build_id"] == result["build_id"], replay.stdout
    assert not requests


def test_previous_ready_is_bound_to_the_source_corpus(authority, tmp_path):
    responses, _ = authority
    configure_both_venues(responses)
    add_three_sse_fixtures(responses)
    strategies, data = tmp_path / "strategies", tmp_path / "data"
    strategies.mkdir()
    define = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                        "--pool", "560001", "560002", "560003", "560004", "159601",
                        "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path)
    assert define.returncode == 0, define.stderr
    args = ("--strategies-root", strategies, "--data-root", data, "--strategy", "etf_daily",
            "--collected-at", COLLECTED)
    initial = module_cli("prajna_core.data", "sync", *args, cwd=tmp_path)
    ready = json.loads(initial.stdout)
    assert initial.returncode == 0 and ready["status"] == "ready", ready

    class Unavailable(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_error(503)

        def do_POST(self):
            self.send_error(503)

    with ThreadingHTTPServer(("127.0.0.1", 0), Unavailable) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            unavailable = module_cli("prajna_core.data", "sync", *args, cwd=tmp_path, env={
                "PRAJNATRADE_TEST_PROVIDER_URL": f"http://127.0.0.1:{server.server_port}",
            })
        finally:
            server.shutdown()
            thread.join()
    blocked = json.loads(unavailable.stdout)
    assert unavailable.returncode == 2 and blocked["status"] == "blocked", blocked
    assert "previous_ready" not in blocked
    original = module_cli("prajna_core.data", "plan", *args, cwd=tmp_path)
    assert original.returncode == 0 and json.loads(original.stdout)["build_id"] == ready["build_id"]


def test_complete_calendar_and_traded_closes_survive_a_halt_source_outage(authority, tmp_path):
    responses, requests = authority
    configure_both_venues(responses)
    add_three_sse_fixtures(responses)
    strategies, data = tmp_path / "strategies", tmp_path / "PrajnaData"
    strategies.mkdir()
    pools = ["560001", "560002", "560003", "560004", "159601"]
    define = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                        "--pool", *pools, "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path)
    assert define.returncode == 0, define.stderr
    roots = ("--strategies-root", strategies, "--data-root", data)
    args = (*roots, "--strategy", "etf_daily")
    first = module_cli("prajna_core.data", "sync", *args, "--collected-at", COLLECTED, cwd=tmp_path)
    assert first.returncode == 0, first.stdout
    old = json.loads(first.stdout)
    old_manifest = data / "market_data/auto_history/builds" / old["build_id"] / "manifest.json"
    first_bytes = old_manifest.read_bytes()
    del responses["/www.szse.cn/api/report/ShowReport/data"]
    for code in ("sh560001", "sz159601"):
        responses["test_quotes", code].append(["2025-01-08", "1.001", "1.002", "1.003", "1.000", "100"])

    result = module_cli("prajna_core.data", "sync", *args,
                        "--collected-at", "2025-01-08T15:45:00+08:00", cwd=tmp_path)
    receipt = json.loads(result.stdout)
    assert result.returncode == 0, receipt
    assert receipt["status"] == "scoring_only"
    assert receipt["evidence_quality"]["full_interval_scoring"] is True
    assert receipt["previous_ready"]["build_id"] == old["build_id"]
    assert old_manifest.read_bytes() == first_bytes
    assert receipt["evidence_quality"]["status_coverage"]["159601"] == "unknown"
    statuses = data / "dev_snapshots" / receipt["dev_snapshot_id"] / "trading_status.parquet"
    day = "2025-01-06"
    szse, = [r for r in pq.read_table(statuses).to_pylist() if r["symbol"] == "159601" and r["date"] == day]
    assert szse["trading_status"] == "unknown"
    marks = pq.read_table(statuses.with_name("bars.parquet")).to_pylist()
    close, = [r for r in marks if r["symbol"] == "159601" and r["date"] == day]
    assert close["open"] is None and close["close"] == 1.002

    def data_state():
        return {path.relative_to(data): (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
                for path in data.rglob("*")}

    saved = data_state()
    requests.clear()
    preview = module_cli("prajna_core.data", "plan", *args,
                         "--collected-at", "2025-01-08T15:45:00+08:00", cwd=tmp_path)
    report = json.loads(preview.stdout)
    assert preview.returncode == 0 and report["last_sync_status"] == "scoring_only", report
    for key in ("scope", "data_kind", "build_id", "snapshot_id", "dev_snapshot_id", "snapshot_receipt_id",
                "common_interval", "evidence_quality", "symbols", "previous_ready"):
        assert report[key] == receipt[key], key
    assert report["build_id"] != old["build_id"] and report["previous_ready"]["build_id"] == old["build_id"]
    assert not requests and data_state() == saved

    replay = module_cli("prajna_core.data", "rebuild", *roots, "--build", receipt["build_id"],
                        "--replay-data-root", tmp_path / "replay", cwd=tmp_path)
    assert replay.returncode == 0, replay.stdout
    assert json.loads(replay.stdout)["build_id"] == receipt["build_id"]
    assert not requests



def test_missing_holding_valuation_does_not_replace_ready_build(authority, tmp_path):
    responses, _ = authority
    configure_both_venues(responses)
    add_three_sse_fixtures(responses)
    strategies, data = tmp_path / "strategies", tmp_path / "PrajnaData"
    strategies.mkdir()
    define = module_cli("prajna_core.registry.define", "--strategies-root", strategies,
                        "--pool", "560001", "560002", "560003", "560004", "159601",
                        "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path)
    assert define.returncode == 0, define.stderr
    roots = ("--strategies-root", strategies, "--data-root", data)
    args = (*roots, "--strategy", "etf_daily")
    first = module_cli("prajna_core.data", "sync", *args, "--collected-at", COLLECTED, cwd=tmp_path)
    assert first.returncode == 0, first.stdout
    old = json.loads(first.stdout)
    projection = data / "dev_snapshots" / old["dev_snapshot_id"] / "projection.json"
    old_bytes = projection.read_bytes()
    for code in ("sh560001", "sh560002", "sh560003", "sh560004", "sz159601"):
        if code in ("sh560001", "sz159601"):
            responses["test_quotes", code].append(["2025-01-08", "1.001", "1.002", "1.003", "1.000", "100"])
        responses["test_quotes", code].append(["2025-01-09", "1.001", "1.002", "1.003", "1.000", "100"])
    responses["test_quotes", "sh560001"] = [
        row for row in responses["test_quotes", "sh560001"] if row[0] != "2025-01-08"
    ]

    result = module_cli("prajna_core.data", "sync", *args, "--collected-at", "2025-01-09T15:45:00+08:00", cwd=tmp_path)
    report = json.loads(result.stdout)
    assert report["status"] == "valuation_incomplete"
    assert report["previous_ready"]["build_id"] == old["build_id"]
    assert report["common_interval"]["end"] == "2025-01-09"
    assert report["symbols"]["560001"]["missing_dates"] == ["2025-01-08"]
    assert report["evidence_quality"]["full_interval_scoring"] is False
    assert "build_id" not in report and "dev_snapshot_id" not in report
    assert report["exploratory"]["build_id"] != old["build_id"]
    assert projection.read_bytes() == old_bytes


@pytest.mark.parametrize("discovery", [
    False,
    pytest.param(True, marks=[
        pytest.mark.isolation, pytest.mark.skipif(sys.platform != "darwin", reason="real macOS Discovery identity"),
    ]),
])
def test_operator_snapshot_receipts_keep_each_authorized_split_after_refresh(authority, tmp_path, discovery):
    responses, requests = authority
    configure_both_venues(responses)
    add_three_sse_fixtures(responses)
    strategies, data = tmp_path / "strategies", tmp_path / "PrajnaData"
    strategies.mkdir()
    define = module_cli(
        "prajna_core.registry.define", "--strategies-root", strategies, "--pool",
        "560001", "560002", "560003", "560004", "159601", "--frequency", "1d", "--date-axis", "authority", "--confirm", cwd=tmp_path,
    )
    assert define.returncode == 0, define.stderr
    roots = ("--data-root", data, "--strategies-root", strategies)

    def sync(at):
        result = module_cli(
            "prajna_core.data", "sync", *roots, "--strategy", "etf_daily", "--collected-at", at, cwd=tmp_path,
        )
        assert result.returncode == 0, result.stdout or result.stderr
        return json.loads(result.stdout)

    def receipt(receipt_id):
        result = module_cli("prajna_core.data", "receipt", *roots, "--receipt", receipt_id, cwd=tmp_path)
        assert result.returncode == 0, result.stdout or result.stderr
        return json.loads(result.stdout)

    old = sync(COLLECTED)
    old_receipt = receipt(old["snapshot_receipt_id"])
    assert (old_receipt["scope"], old_receipt["data_kind"]) == ("authority", "synthetic")
    assert old_receipt["authorized_interval"] == {"start": "2025-01-03", "end": "2025-01-07"}
    assert old_receipt["development_interval"] == {"start": "2025-01-03", "end": "2025-01-06"}
    assert old_receipt["development_sessions"] == 2
    old_build = data / "market_data/auto_history/builds" / old["build_id"] / "manifest.json"
    old_build_bytes = old_build.read_bytes()
    old_projection = data / "dev_snapshots" / old["dev_snapshot_id"] / "projection.json"
    old_projection_bytes = old_projection.read_bytes()
    for code in ("sh560001", "sh560002", "sh560003", "sh560004", "sz159601"):
        bars = responses["test_quotes", code]
        present = {row[0] for row in bars}
        bars.extend([day, "1.001", "1.002", "1.003", "1.000", "100"]
                    for day in ("2025-01-08", "2025-01-09") if day not in present)
    halt_response, = responses["/www.szse.cn/api/report/ShowReport/data"]
    halt_response["data"].append({
        "zqdm": "159601", "tpsj": "1小时", "tpkssj": "2025-01-07 开市", "fpkssj": "2025-01-07 10:30",
    })
    halt_response["metadata"]["recordcount"] = 2
    halt_pdf = "/disk03/finalpage/2025-01-08/test-late-halt.PDF"
    responses[SZSE_QUERY]["data"].append({
        "title": "基金临时停牌公告", "attachPath": halt_pdf, "publishTime": "2025-01-08 18:00:00",
        "secCode": ["159601"], "id": "synthetic-late-halt",
    })
    responses[SZSE_QUERY]["announceCount"] = 2
    responses["/disc.static.szse.cn/download" + halt_pdf] = build_test_pdf(
        "基金代码：159601 本基金将于2025年1月7日开市起至当日10:30停牌。",
    )
    updated = sync("2025-01-09T15:45:00+08:00")
    assert updated["snapshot_receipt_id"] != old["snapshot_receipt_id"]
    requests.clear()
    stored = {path: path.read_bytes() for path in data.rglob("*") if path.is_file()}
    assert receipt(old["snapshot_receipt_id"]) == old_receipt
    new_receipt = receipt(updated["snapshot_receipt_id"])
    assert new_receipt["authorized_interval"] == {"start": "2025-01-03", "end": "2025-01-09"}
    assert new_receipt["development_interval"] == {"start": "2025-01-03", "end": "2025-01-07"}
    assert new_receipt["development_sessions"] == 3
    assert new_receipt["split_identity"] != old_receipt["split_identity"]
    for key in ("snapshot_id", "build_id", "dev_snapshot_id"):
        assert old_receipt[key] == old[key] and new_receipt[key] == updated[key]
    assert old_build.read_bytes() == old_build_bytes
    assert old_projection.read_bytes() == old_projection_bytes
    assert not requests
    assert stored == {path: path.read_bytes() for path in data.rglob("*") if path.is_file()}

    projection = data / "dev_snapshots" / updated["dev_snapshot_id"]
    day_key = {"date": "2025-01-07", "symbol": "159601"}
    assert any(day_key.items() <= row.items() for row in pq.read_table(projection / "bars.parquet").to_pylist())
    assert not any(day_key.items() <= row.items()
                   for row in pq.read_table(projection / "trading_status.parquet").to_pylist())

    if discovery:
        script = tmp_path / "check_refreshed_discovery.py"
        private = [
            old_build.relative_to(data).as_posix(),
            f'market_data/auto_history/snapshot_receipts/{updated["snapshot_receipt_id"]}.json',
        ]
        script.write_text(
            "import errno, json\n"
            "from pathlib import Path\n"
            "from prajna_core.adapters.ml4t_research import ML4TResearchAdapter\n"
            "root = Path(DEV_SNAPSHOT)\n"
            "bars = ML4TResearchAdapter(root).frame('bars')\n"
            "denied = []\n"
            f"for path in {private!r}:\n"
            "    try:\n"
            "        (root.parents[1] / path).read_text()\n"
            "        denied.append(False)\n"
            "    except OSError as error:\n"
            "        denied.append(error.errno in (errno.EACCES, errno.EPERM))\n"
            "print(json.dumps({'dates': sorted(set(bars['date'])), 'trusted_reads_denied': denied}))\n"
        )
        result = module_cli(
            "prajna_core.data", "discover", *roots, "--dev-snapshot", updated["dev_snapshot_id"],
            "--run", "refreshed-snapshot", "--script", script, cwd=tmp_path,
        )
        assert result.returncode == 0, result.stdout or result.stderr
        assert json.loads(json.loads(result.stdout)["stdout"]) == {
            "dates": ["2025-01-03", "2025-01-06", "2025-01-07"], "trusted_reads_denied": [True, True],
        }
