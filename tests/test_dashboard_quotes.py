"""Offline observations for one shared dashboard quote book."""
from datetime import datetime

from test_acquired_etf_day import archived  # noqa: F401
from test_v2_etf_handoff import FUNDS, LAST

from prajna_core.data.dashboard_quotes import QuoteBook


def clock():
    return datetime.fromisoformat("2026-12-22T02:00:03+00:00")


def quote(token, price="1.01", stamp="20261222100000"):
    fields = ["1", "基金", token[2:], price] + [""] * 26 + [stamp]
    return f'v_{token}="{"~".join(fields)}";\n'.encode("gbk")


def test_ten_portfolios_send_only_distinct_etf_codes_and_keep_exchange_time():
    requests = []

    def fetch(tokens, timeout):
        requests.append((tokens, timeout))
        return quote("sz159915") + quote("sh511260", "2.1") + quote("sh518880")

    result = QuoteBook(fetch=fetch, clock=clock).refresh(["511260", "159915"] * 10)
    assert requests == [(("sh511260", "sz159915"), 7)]
    assert set(result) == {"511260", "159915"}
    assert result["511260"] == {
        "price": 2.1, "at": "2026-12-22T10:00:00+08:00",
        "received_at": "2026-12-22T10:00:03+08:00", "status": "ok",
    }
    assert result["159915"]["price"] == 1.01


def test_partial_delay_outage_and_recovery_do_not_restamp_or_rewind_values():
    times = iter(datetime.fromisoformat("2026-12-22T10:00:" + second + "+08:00")
                 for second in ("03", "17", "31", "40"))
    responses = iter([
        quote("sh511260") + quote("sz159915", stamp="20261221150000"),
        TimeoutError(), quote("sh511260", "4", "20261222095959"),
        quote("sh511260", "1.1", "20261222100039"),
    ])

    def fetch(tokens, timeout):
        item = next(responses)
        if isinstance(item, Exception):
            raise item
        return item

    book = QuoteBook(fetch=fetch, clock=lambda: next(times))
    symbols = ["511260", "159915", "518880"]
    first = book.refresh(symbols)
    assert first["159915"]["status"] == "stale"
    assert first["518880"] == {"price": None, "at": None, "status": "missing",
                                "received_at": "2026-12-22T10:00:03+08:00"}
    first["511260"]["price"] = 99
    for _ in range(2):
        old = book.refresh(symbols)
        assert old["511260"] == {**first["511260"], "price": 1.01, "status": "stale"}
    assert book.refresh(["511260"]) == {
        "511260": {"price": 1.1, "at": "2026-12-22T10:00:39+08:00",
                   "received_at": "2026-12-22T10:00:40+08:00", "status": "ok"}
    }


def test_invalid_records_are_local_to_their_symbol():
    for invalid in (
        quote("sh518880", "0"), quote("sh518880", "nan"), quote("sh518880", "inf"),
        quote("sh518880", stamp="20261222100009"), quote("sh518880", stamp="20261232100000"),
        quote("sh518880").replace(b"~518880~", b"~511260~"), b'v_sh518880="bad";',
        quote("sh518880") + quote("sh518880", "3"),
    ):
        book = QuoteBook(fetch=lambda *_, invalid=invalid: invalid + quote("sh511260"), clock=clock)
        result = book.refresh(["511260", "518880"])
        assert result["511260"]["status"] == "ok"
        assert result["518880"]["status"] == "missing"


def test_default_transport_only_sends_selected_codes_and_refuses_redirects(monkeypatch):
    from http import client

    calls = []

    class Endpoint:
        status = 302

        def __init__(self, host, *, timeout):
            assert host == "qt.gtimg.cn" and 0 < timeout <= 7

        def request(self, method, path, *, headers):
            calls.append((method, path))
            assert headers == {"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"}

        def getresponse(self):
            return self

        def read(self, capacity):
            assert self.status == 200 and 0 < capacity <= 1_000_000
            return quote("sh511260")

        def close(self):
            pass

    monkeypatch.setattr(client, "HTTPSConnection", Endpoint)
    book = QuoteBook(clock=clock)
    assert book.refresh([]) == {}
    assert book.refresh(["511260"])["511260"]["status"] == "missing"
    Endpoint.status = 200
    assert book.refresh(["511260"])["511260"]["status"] == "ok"
    assert calls == [("GET", "/q=sh511260")] * 2


def test_multiple_batches_fail_independently_and_never_send_arbitrary_input():
    import pytest

    calls = []
    symbols = [str(511000 + i) for i in range(65)]

    def fetch(tokens, timeout):
        calls.append(tokens)
        if len(calls) == 1:
            raise ConnectionError()
        return quote("sh511064")

    book = QuoteBook(fetch=fetch, clock=clock)
    with pytest.raises(ValueError):
        book.refresh([*symbols, "511260?name=test"])
    assert not calls
    result = book.refresh(symbols * 2)
    assert [len(batch) for batch in calls] == [64, 1]
    assert result["511000"]["status"] == "missing"
    assert result["511064"]["status"] == "ok"


def test_settled_review_uses_only_requested_pair_and_no_invented_facts(archived):  # noqa: F811
    from prajna_core.data.dashboard_quotes import read_dashboard_day

    roots, version, receipt, reads = archived
    result = read_dashboard_day(
        roots, version, receipt, day=LAST, symbols=FUNDS, expected_data_kind="synthetic",
        archive_reference="fixture-v1", before_read=lambda: None,
    )
    assert result["day"] == LAST and result["data_kind"] == "synthetic"
    assert result["requests"] == 0 and not result["decision_ready"]
    assert set(result["rows"]) == set(FUNDS)
    assert result["rows"]["511260"] == {
        "daily_open": "10", "close": "9", "vendor_reference": "9",
        "suspended": False, "available_at": "2024-05-06T08:00:00+08:00",
        "opening_status": None, "share_events": None, "previous_close": None,
    }
    assert [(d, table) for d, table, _ in reads] == [(LAST, "daily"), (LAST, "status")]


def test_review_reuses_existing_multiday_sources_and_never_refreshes_current_day(archived):  # noqa: F811
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    import pytest

    from prajna_core.data.dashboard_quotes import update_dashboard_day

    roots, version, receipt, reads = archived
    source = {"version_id": version, "receipt_id": receipt, "symbols": list(FUNDS)}

    def review(**changes):
        args = dict(day=LAST, symbols=FUNDS * 10, sources=[source] * 10, expected_data_kind="synthetic",
                    archive_reference="fixture-v1", before_read=lambda: None)
        return update_dashboard_day(roots, **{**args, **changes})

    future = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)).isoformat()
    waiting = review(day=future, sources=[])
    assert waiting["status"] == "pending" and waiting["reason"] == "through_yesterday_only"
    assert waiting["requests"] == 0 and not waiting["rows"] and not reads
    with pytest.raises(ValueError):
        review(sources=[dict(source, version_id="a"*64)])
    assert not reads
    checked = review()
    assert checked["requests"] == 0 and checked["status"] == "checked"
    assert not checked["decision_ready"] and checked["sources"] == [source]
    assert len(reads) == 2

    def revoked():
        if len(reads) == 3:
            raise ValueError("withdrawn")

    with pytest.raises(ValueError, match="withdrawn"):
        review(before_read=revoked)
    assert len(reads) == 3


def test_one_approved_missing_fund_is_added_then_reused_without_transfer_or_new_receipt(
    archived, tmp_path, monkeypatch,  # noqa: F811
):
    import json
    from argparse import Namespace
    from hashlib import sha256

    import pytest
    from cli_helpers import repo_root

    from prajna_core.data import acquisition
    from prajna_core.data.dashboard_quotes import update_dashboard_day

    roots, version, receipt, reads = archived
    source = {"version_id": version, "receipt_id": receipt, "symbols": list(FUNDS)}
    target = [*FUNDS, "510300"]
    fixture = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
    fixture["calendar"]["rows"] = fixture["calendar"]["rows"][-1:]
    for name in ("directory", "bars"):
        record = fixture[name]["sh.511260"]
        record["rows"] = record["rows"][-1:]
        fixture[name] = {"sh.510300": record}
    raw = json.dumps(fixture).replace("sh.511260", "sh.510300").encode()
    path = tmp_path / "one-new-member.json"
    path.write_bytes(raw)
    args = Namespace(mode="execute", asset="etf", profile="minimal", market=None, start=LAST, end=LAST,
                     symbols=["510300"], synthetic_sdk=path, synthetic_sha256=sha256(raw).hexdigest(),
                     archive_reference="fixture-v1")
    args.confirm_private_archive = acquisition.plan_daily_acquisition(args)["plan_id"]

    def run(sources, approved):
        return update_dashboard_day(
            roots, day=LAST, symbols=target * 10, sources=sources, expected_data_kind="synthetic",
            archive_reference="fixture-v1", before_read=lambda: None, acquisition=approved,
        )

    partial = run([source], None)
    assert partial["status"] == "pending" and partial["missing"] == ["510300"]
    with pytest.raises(ValueError):
        run([source], Namespace(**{**vars(args), "symbols": target}))
    first = run([source], args)
    assert first["status"] == "checked" and first["requests"] == 0
    assert first["sources"][1]["symbols"] == ["510300"]
    assert set(first["rows"]) == set(target)
    path.unlink()
    reads.clear()
    monkeypatch.setattr(acquisition, "acquire_daily", lambda *_: pytest.fail("no reacquisition"))
    assert run(first["sources"], args) == first
    assert [(d, table) for d, table, _ in reads] == [(LAST, "daily"), (LAST, "status")] * 2


def test_paired_quotes_require_real_previous_session_and_do_not_reread_bodies(archived):  # noqa: F811
    from prajna_core.data.dashboard_quotes import SessionPrices

    roots, version, receipt, reads = archived
    now = datetime.fromisoformat("2024-05-06T01:30:00+00:00")
    book = QuoteBook(fetch=lambda *_: quote("sh511260", "10.5", "20240430150000"), clock=lambda: now)
    prices = SessionPrices(roots, version, receipt, archive_reference="fixture-v1", symbols=FUNDS,
                           expected_data_kind="synthetic", before_read=lambda: None, book=book)
    first = prices.refresh(["511260", "511260"])
    assert first["day"] == "2024-04-30" and first["prior"] == "2024-04-29"
    assert first["baseline"] == {"511260": 9.0}
    assert first["quotes"]["511260"]["status"] == "stale"
    assert first["differences"] == ["511260"]
    prices.refresh(["511260"])
    assert len(reads) == 4
    book._fetch = lambda *_: quote("sh511260", "11", "20240506093000")
    assert not prices.refresh(["511260"])["baseline"]


def test_live_refresh_refuses_changed_source_before_request(archived):  # noqa: F811
    import pytest

    from prajna_core.data.dashboard_quotes import SessionPrices
    from prajna_core.data.market_objects import market_key, market_lake

    roots, version, receipt, reads = archived
    book = QuoteBook(fetch=lambda *_: pytest.fail("no request after replacement"))
    prices = SessionPrices(roots, version, receipt, archive_reference="fixture-v1", symbols=FUNDS,
                           expected_data_kind="synthetic", before_read=lambda: None, book=book)
    path = market_lake(roots.data) / market_key("pack_receipts", receipt)
    original = path.read_bytes()
    path.unlink()
    path.write_bytes(original)
    with pytest.raises(ValueError, match="changed"):
        prices.refresh(["511260"])
    assert len(reads) == 4


def test_gaps_do_not_become_single_day_profit():
    from prajna_core.data.dashboard_quotes import previous_mark_day

    assert previous_mark_day("2026-12-23", "2026-12-25", "2026-12-25", {"missing_sessions": 12}) is None
    assert previous_mark_day("2026-12-23", "2026-12-25", "2026-12-25", {}) is None
    assert previous_mark_day("2026-12-18", "2026-12-21", "2026-12-21", {}) == "2026-12-18"
    assert previous_mark_day("2026-12-24", "2026-12-25", "2026-12-29", {}) is None
    coverage = {"missing_sessions": 0, "latest_settled": "2024-05-06"}
    assert previous_mark_day("2024-04-30", "2024-05-06", "2024-05-06", coverage) == "2024-04-30"


def test_nonhalt_zero_volume_and_optional_vendor_reference(monkeypatch):
    import pytest

    from prajna_core.data import etf_handoff
    from prajna_core.data.dashboard_quotes import read_dashboard_day

    bar = {"symbol": "511260", "open": "10", "close": "9", "volume": 0, "previous_close": None,
           "available_at": "2024-05-06T08:00:00+08:00"}
    status = {"symbol": "511260", "suspended": False}
    monkeypatch.setattr(etf_handoff, "read_acquired_etf_day",
                        lambda *a, **kw: {"daily": [bar], "status": [status]})

    def read():
        return read_dashboard_day(None, None, None, day=LAST, symbols=["511260"],
                                  expected_data_kind="synthetic", archive_reference="fixture-v1",
                                  before_read=lambda: None)["rows"]["511260"]

    assert read()["vendor_reference"] is None and not read()["suspended"]
    status["suspended"] = True
    bar["volume"] = 1
    with pytest.raises(ValueError, match="status or volume"):
        read()


def test_verified_friday_close_on_weekend_needs_a_received_matching_quote():
    from prajna_core.data.dashboard_quotes import weekend_closes

    now = datetime.fromisoformat("2026-12-26T16:04:00+08:00")
    ticks = {"511260": {"price": 9, "at": "2026-12-25T15:00:00+08:00", "status": "stale"},
             "518880": {"price": 8, "at": "2026-12-25T15:00:00+08:00", "status": "stale"}}
    closed = {"511260": 9, "518880": 9}
    assert weekend_closes(now, LAST, closed, ticks, set()) == []
    assert weekend_closes(now, "2026-12-25", closed, ticks, set()) == ["511260"]
    assert weekend_closes(now, "2026-12-25", closed, ticks, {"511260"}) == []
    ticks["511260"]["at"] = "2026-12-25T14:59:00+08:00"
    assert weekend_closes(now, "2026-12-25", closed, ticks, set()) == []


def _publish_days(roots, path, days, *, close="9", symbols=FUNDS, missing=(), start=None):
    """Publish an exact synthetic Minimal request using the ordinary acquisition path."""
    import json
    from argparse import Namespace
    from hashlib import sha256

    from cli_helpers import repo_root

    from prajna_core.data.acquisition import acquire_daily, plan_daily_acquisition

    data = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
    from datetime import date, timedelta

    first, last = date.fromisoformat(start or days[0]), date.fromisoformat(days[-1])
    dates = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    data["calendar"]["rows"] = [[day, "1" if day in days else "0"] for day in dates]
    for key in ("directory", "bars"):
        data[key] = {k: v for k, v in data[key].items() if k[3:] in symbols}
    for table in data["bars"].values():
        row = table["rows"][0]
        table["rows"] = [[day, *row[1:5], close, *row[6:]] for day in days if day not in missing]
    path.write_text(json.dumps(data))
    args = Namespace(mode="execute", asset="etf", profile="minimal", market=None,
                     symbols=symbols, start=first.isoformat(), end=days[-1],
                     synthetic_sdk=path, synthetic_sha256=sha256(path.read_bytes()).hexdigest(),
                     archive_reference="fixture-v1")
    args.confirm_private_archive = plan_daily_acquisition(args)["plan_id"]
    report = acquire_daily(roots, args)
    assert report["status"] == "recorded" and report["requests"] == 0
    return report


def _start_tracker(tmp_path, monkeypatch, *, follow=True):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.data import market_versions
    from prajna_core.data.dashboard_quotes import SessionPrices
    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    roots = resolve_workspace(tmp_path)
    path = tmp_path / "update.json"
    anchor = _publish_days(roots, path, ["2024-04-24", "2024-04-25"])
    reads = []
    partition = market_versions._partition_rows

    def read(lake, part, *args, **kwargs):
        reads.append((part["date"], part["table"]))
        return partition(lake, part, *args, **kwargs)

    monkeypatch.setattr(market_versions, "_partition_rows", read)
    book = QuoteBook(fetch=lambda *_: quote("sh511260", "10.5", "20240429100000"), clock=clock)
    prices = SessionPrices(roots, anchor["version_id"], anchor["receipt_id"],
                           archive_reference="fixture-v1", symbols=FUNDS, expected_data_kind="synthetic",
                           before_read=lambda: None, book=book, follow_updates=follow)
    return roots, path, prices, reads, anchor


def test_follow_new_session_preserves_anchor_and_reuses_verified_closes(
    tmp_path, isolated_market_roots, monkeypatch,
):
    roots, path, prices, reads, _ = _start_tracker(tmp_path, monkeypatch)
    first = prices.refresh(["511260"])
    assert not first["baseline"] and len(reads) == 4
    _publish_days(roots, path, ["2024-04-26"], close="10")
    reads.clear()
    updated = prices.refresh(["511260"])
    assert updated["day"] == "2024-04-29" and updated["prior"] == "2024-04-26"
    assert updated["baseline"] == {"511260": 10.0}
    assert updated["initial_prices"] == first["initial_prices"] == {"511260": 9.0}
    assert updated["anchor"] == first["anchor"] == "2024-04-24"
    assert reads == [("2024-04-26", "daily"), ("2024-04-26", "status")]
    assert prices.refresh(["511260"]) == updated
    assert len(reads) == 2


def test_follow_rejects_conflicts_and_replacement_before_reusing_a_mark(
    tmp_path, isolated_market_roots, monkeypatch,
):
    import pytest

    from prajna_core.data.market_objects import market_key, market_lake, read_daily_version_header

    roots, path, prices, reads, _ = _start_tracker(tmp_path, monkeypatch)
    first = _publish_days(roots, path, ["2024-04-26"])
    prices.refresh(["511260"])
    _publish_days(roots, path, ["2024-04-26"], close="10")
    reads.clear()
    with pytest.raises(ValueError, match="Conflicting"):
        prices.refresh(["511260"])
    parts = read_daily_version_header(roots.data, first["version_id"])["partitions"]
    key = next(part["sha256"] for part in parts if part["table"] == "daily")
    (market_lake(roots.data) / market_key("daily_parquet", key)).write_bytes(b"damaged")
    with pytest.raises(ValueError, match="changed"):
        prices.refresh(["511260"])
    assert not reads


def test_follow_skips_other_purpose_members_and_unneeded_days_and_pins_original_binding(
    tmp_path, isolated_market_roots, monkeypatch,
):
    import pytest

    from prajna_core.data.market_objects import market_key, market_lake
    from prajna_core.data.market_versions import archive_pack_receipt

    roots, path, prices, reads, original = _start_tracker(tmp_path, monkeypatch)
    report = _publish_days(roots, path, ["2024-04-30"])
    _publish_days(roots, path, ["2024-04-26"], symbols=FUNDS[:-1])
    other = {**report, "retention": {**report["retention"], "reference": "other"},
             "plan": {**report["plan"], "interval": {"start": "2024-04-26", "end": "2024-04-26"}}}
    archive_pack_receipt(roots.data, other)
    reads.clear()
    assert not prices.refresh(["511260"])["baseline"]
    assert not reads
    key = market_key("daily_acquisition_commits", original["request_id"])
    (market_lake(roots.data) / key).unlink()
    with pytest.raises(ValueError, match="changed"):
        prices.refresh(["511260"])
    assert not reads


def test_follow_only_reads_requested_settlement_and_predecessor_from_later_window(
    tmp_path, isolated_market_roots, monkeypatch,
):
    from prajna_core.data import market_versions

    roots, path, prices, reads, _ = _start_tracker(tmp_path, monkeypatch)
    _publish_days(roots, path, ["2024-04-26", "2024-04-29", "2024-04-30"])
    reads.clear()
    reviewed = prices.refresh(["511260"])
    assert reviewed["settled"] == reviewed["baseline"] == {"511260": 9.0}
    assert reads == [(day, table) for day in ("2024-04-26", "2024-04-29") for table in ("daily", "status")]

    def unexpected(*args, **kwargs):
        raise AssertionError("Repeated inventory scan on an unchanged receipt store")

    monkeypatch.setattr(market_versions, "minimal_etf_receipts", unexpected)
    reads.clear()
    assert prices.refresh(["511260"]) == reviewed and not reads


def test_follow_off_keeps_single_version_scope(tmp_path, isolated_market_roots, monkeypatch):
    roots, path, prices, reads, _ = _start_tracker(tmp_path, monkeypatch, follow=False)
    _publish_days(roots, path, ["2024-04-26"])
    reads.clear()
    assert not prices.refresh(["511260"])["baseline"] and not reads


def test_follow_no_future_collection_or_same_day_body_before_it_is_settled(
    tmp_path, isolated_market_roots, monkeypatch,
):
    from zoneinfo import ZoneInfo

    import pytest

    from prajna_core.data import dashboard_quotes

    roots, path, prices, reads, _ = _start_tracker(tmp_path, monkeypatch)
    _publish_days(roots, path, ["2024-04-29"])
    reads.clear()

    class LocalTime(datetime):
        current = "2024-04-29T10:00:00+08:00"

        @classmethod
        def now(cls, tz=None):
            assert tz == ZoneInfo("Asia/Shanghai")
            return cls.fromisoformat(cls.current)

    monkeypatch.setattr(dashboard_quotes, "datetime", LocalTime)
    assert not prices.refresh(["511260"])["settled"] and not reads
    LocalTime.current = "2024-04-30T10:00:00+08:00"
    with pytest.raises(ValueError, match="available"):
        prices.refresh(["511260"])
    assert not reads


def test_follow_does_not_return_if_receipt_set_changes_during_read(
    tmp_path, isolated_market_roots, monkeypatch,
):
    import pytest

    from prajna_core.data import market_versions

    roots, path, prices, _, _ = _start_tracker(tmp_path, monkeypatch)
    _publish_days(roots, path, ["2024-04-26"])
    read = market_versions._partition_rows

    def publish(*args, **kwargs):
        rows = read(*args, **kwargs)
        market_versions.archive_pack_receipt(roots.data, {"scope": "synthetic-concurrent-publication"})
        return rows

    monkeypatch.setattr(market_versions, "_partition_rows", publish)
    with pytest.raises(ValueError, match="inventory changed"):
        prices.refresh(["511260"])


def test_follow_skips_closed_weekdays_and_keeps_a_proven_prior_close(
    tmp_path, isolated_market_roots, monkeypatch,
):
    roots, path, prices, reads, _ = _start_tracker(tmp_path, monkeypatch)
    _publish_days(roots, path, ["2024-04-26", "2024-04-29", "2024-04-30", "2024-05-06"], close="10")
    prices._book._fetch = lambda *_: quote("sh511260", "11", "20240506150000")
    reads.clear()
    marks = prices.refresh(["511260"])
    assert marks["day"] == "2024-05-06" and marks["prior"] == "2024-04-30"
    assert marks["baseline"] == marks["settled"] == {"511260": 10.0}
    assert marks["initial_prices"] == {"511260": 9.0}
    assert reads == [(day, table) for day in ("2024-04-30", "2024-05-06") for table in ("daily", "status")]
    reads.clear()
    assert prices.refresh(["511260"]) == marks and not reads


def test_follow_missing_open_session_keeps_valuation_without_fabricating_a_prior(
    tmp_path, isolated_market_roots, monkeypatch,
):
    roots, path, prices, reads, _ = _start_tracker(tmp_path, monkeypatch)
    report = _publish_days(roots, path, ["2024-04-30", "2024-05-03", "2024-05-06"],
                           missing={"2024-05-03"})
    assert report["coverage"]["missing_sessions"] == len(FUNDS)
    prices._book._fetch = lambda *_: quote("sh511260", "11", "20240506150000")
    reads.clear()
    marks = prices.refresh(["511260"])
    assert marks["prior"] is None and not marks["baseline"]
    assert marks["settled"] == {"511260": 9.0} and marks["quotes"]["511260"]["price"] == 11
    assert reads == [("2024-05-06", "daily"), ("2024-05-06", "status")]


def test_follow_holiday_cannot_hide_missing_declared_prior_entity(
    tmp_path, isolated_market_roots, monkeypatch,
):
    import pytest

    from prajna_core.data.market_objects import market_key, market_lake, read_daily_version_header

    roots, path, prices, reads, _ = _start_tracker(tmp_path, monkeypatch)
    report = _publish_days(roots, path, ["2024-04-30", "2024-05-06"])
    parts = read_daily_version_header(roots.data, report["version_id"])["partitions"]
    key = next(p["sha256"] for p in parts if p["table"] == "status" and p["date"] == "2024-04-30")
    (market_lake(roots.data) / market_key("daily_parquet", key)).unlink()
    prices._book._fetch = lambda *_: quote("sh511260", "11", "20240506150000")
    reads.clear()
    with pytest.raises(FileNotFoundError):
        prices.refresh(["511260"])
    assert not reads


def _settlement_reader(roots, original):
    from prajna_core.data.dashboard_quotes import SessionPrices

    return SessionPrices(
        roots, original["version_id"], original["receipt_id"],
        archive_reference="fixture-v1", symbols=FUNDS, expected_data_kind="synthetic",
        before_read=lambda: None, follow_updates=True, defer_closes=True,
        book=QuoteBook(fetch=lambda *_: quote("sh511260", "11", "20240422100000"), clock=clock),
    )


def test_closed_days_six_day_seed_rolls_without_quote_and_restarts_at_seal(
    tmp_path, isolated_market_roots, monkeypatch,
):
    roots, path, _, reads, _ = _start_tracker(tmp_path, monkeypatch)
    days = ["2024-05-06", "2024-05-07", "2024-05-08", "2024-05-09", "2024-05-10", "2024-05-13"]
    original = _publish_days(roots, path, days)
    reads.clear()
    prices = _settlement_reader(roots, original)
    assert not reads
    rows = prices.closed_days()
    assert [r["day"] for r in rows] == days and [r["prior"] for r in rows] == [None, *days[:-1]]
    assert rows[-1] == {"day": days[-1], "prior": days[-2], "version": original["version_id"],
                        "receipt": original["receipt_id"], "closes": dict.fromkeys(FUNDS, 9.0),
                        "available_at": original["collected_at"], "physical_digest": rows[-1]["physical_digest"]}
    assert reads == [(d, t) for d in days for t in ("daily", "status")]
    reads.clear()
    rows[0]["closes"].clear()
    assert prices.closed_days()[0]["closes"] == dict.fromkeys(FUNDS, 9.0)
    prices.check()
    assert not reads

    addition = _publish_days(roots, path, ["2024-05-14"], close="10")
    reads.clear()
    extension = prices.closed_days(since=days[-1])
    assert extension == [rows[-1], {"day": "2024-05-14", "prior": days[-1],
                         "version": addition["version_id"], "receipt": addition["receipt_id"],
                         "available_at": addition["collected_at"], "closes": dict.fromkeys(FUNDS, 10.0),
                         "physical_digest": extension[-1]["physical_digest"]}]
    assert reads == [("2024-05-14", "daily"), ("2024-05-14", "status")]
    reads.clear()
    prices = _settlement_reader(roots, original)
    pins = {r["day"]: r["physical_digest"] for r in rows + extension}
    assert prices.closed_days(since="2024-05-14", pins=pins) == extension[-1:]
    assert reads == [("2024-05-14", "daily"), ("2024-05-14", "status")]
    reads.clear()
    snapshot = prices.quote_snapshot(["511260"])
    assert not snapshot["cached"] and snapshot["quotes"]["511260"]["price"] == 11
    prices.check()
    assert not reads


def test_closed_days_rejects_missing_pin_and_same_length_damage_to_skipped_day(
    tmp_path, isolated_market_roots, monkeypatch,
):
    import pytest

    from prajna_core.data.market_objects import market_key, market_lake, read_daily_version_header

    roots, _, _, reads, original = _start_tracker(tmp_path, monkeypatch)
    prices = _settlement_reader(roots, original)
    rows = prices.closed_days()
    pins = {r["day"]: r["physical_digest"] for r in rows}
    since = rows[-1]["day"]
    reads.clear()
    with pytest.raises(ValueError, match="physical"):
        _settlement_reader(roots, original).closed_days(since=since, pins={since: pins[since]})
    parts = read_daily_version_header(roots.data, original["version_id"])["partitions"]
    key = next(p["sha256"] for p in parts if p["table"] == "daily" and p["date"] == rows[0]["day"])
    file = market_lake(roots.data) / market_key("daily_parquet", key)
    with file.open("r+b") as target:
        target.write(b"not!")
    with pytest.raises(ValueError, match="changed"):
        prices.check()
    with pytest.raises(ValueError, match="physical"):
        _settlement_reader(roots, original).closed_days(since=since, pins=pins)
    file.unlink()
    with pytest.raises(OSError):
        _settlement_reader(roots, original).closed_days(since=since, pins=pins)
    assert not reads


def test_closed_days_does_not_skip_across_unproven_gap_or_advance_during_snapshot(
    tmp_path, isolated_market_roots, monkeypatch,
):
    import pytest

    roots, path, _, reads, original = _start_tracker(tmp_path, monkeypatch)
    prices = _settlement_reader(roots, original)
    seed = prices.closed_days()
    _publish_days(roots, path, ["2024-04-29"])
    with pytest.raises(ValueError, match="inventory changed"):
        prices.check()
    reads.clear()
    assert prices.closed_days() == seed and not reads
    with pytest.raises(ValueError, match="Missing sealed"):
        prices.closed_days(since="2024-04-29")
    _publish_days(roots, path, ["2024-04-26"])
    reads.clear()
    joined = prices.closed_days()
    assert [r["day"] for r in joined] == ["2024-04-24", "2024-04-25", "2024-04-26", "2024-04-29"]
    assert reads == [(d, t) for d in ("2024-04-26", "2024-04-29") for t in ("daily", "status")]
    reads.clear()

    def changed(*_):
        from prajna_core.data.market_versions import archive_pack_receipt

        archive_pack_receipt(roots.data, {"scope": "invented publication"})
        return quote("sh511260")

    prices._book._fetch = changed
    with pytest.raises(ValueError, match="inventory changed"):
        prices.quote_snapshot(["511260"])
    assert not reads


def test_closed_days_holiday_within_one_version_needs_complete_evidence(
    tmp_path, isolated_market_roots, monkeypatch,
):
    roots, path, _, reads, _ = _start_tracker(tmp_path, monkeypatch)
    days = ["2024-04-30", "2024-05-06", "2024-05-07"]
    complete = _publish_days(roots, path, days)
    rows = _settlement_reader(roots, complete).closed_days()
    assert [r["prior"] for r in rows] == [None, *days[:-1]]
    later = _publish_days(roots, path, ["2024-05-13", "2024-05-14", "2024-05-15", "2024-05-16"],
                          missing={"2024-05-14"})
    reads.clear()
    rows = _settlement_reader(roots, later).closed_days()
    assert [r["day"] for r in rows] == ["2024-05-13"]
    assert reads == [("2024-05-13", "daily"), ("2024-05-13", "status")]


def test_initial_month_scope_ignores_later_bodies_and_recovers_an_inventory_change(
    tmp_path, isolated_market_roots, monkeypatch,
):
    import pytest

    from prajna_core.data.dashboard_quotes import ReceiptInventoryChanged, SessionPrices

    roots, path, _, reads, _ = _start_tracker(tmp_path, monkeypatch)
    original = _publish_days(roots, path, ["2024-04-30", "2024-05-06", "2024-05-07"])
    reads.clear()
    prices = SessionPrices(
        roots, original["version_id"], original["receipt_id"],
        archive_reference="fixture-v1", symbols=FUNDS, expected_data_kind="synthetic",
        before_read=lambda: None, follow_updates=True, defer_closes=True, first_month_only=True,
    )
    date = "2024-04-30"
    assert [d["day"] for d in prices.closed_days()] == [date]
    assert reads == [(date, "daily"), (date, "status")]
    _publish_days(roots, path, ["2024-05-08"])
    reads.clear()
    with pytest.raises(ReceiptInventoryChanged):
        prices.check()
    assert [d["day"] for d in prices.closed_days()] == [date]
    prices.check()
    assert not reads


def test_month_end_weekend_request_with_only_next_month_payload_is_outside_sample(
    tmp_path, isolated_market_roots, monkeypatch,
):
    from prajna_core.data.dashboard_quotes import SessionPrices

    roots, path, _, reads, _ = _start_tracker(tmp_path, monkeypatch)
    original = _publish_days(roots, path, ["2024-06-27", "2024-06-28"])
    prices = SessionPrices(
        roots, original["version_id"], original["receipt_id"],
        archive_reference="fixture-v1", symbols=FUNDS, expected_data_kind="synthetic",
        before_read=lambda: None, follow_updates=True, defer_closes=True, first_month_only=True,
    )
    seed = prices.closed_days()
    _publish_days(roots, path, ["2024-07-01"], start="2024-06-29")
    reads.clear()
    assert prices.closed_days() == seed and not reads
