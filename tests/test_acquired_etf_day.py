"""Synthetic Minimal ETF intake, exact target-day reads under an existing scope."""
from datetime import datetime

import pytest
import test_real_forward_economics as economics
from test_etf_real_delayed_series import case  # noqa: F401
from test_real_forward_economics import invented_runner  # noqa: F401
from test_v2_etf_handoff import FIRST, FUNDS, LAST, acquire

from prajna_core.data import etf_handoff, market_versions
from prajna_core.workspace.roots import resolve_workspace


@pytest.fixture
def archived(tmp_path, capsys, isolated_market_roots, monkeypatch):
    from test_v2_factor_fixed import record_workspace

    record_workspace(tmp_path)
    receipts = []
    from prajna_core.data import acquisition

    class SyntheticClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat("2024-05-06T08:00:00+08:00").astimezone(tz)

    monkeypatch.setattr(acquisition, "datetime", SyntheticClock)
    store = acquisition.archive_pack_receipt

    def track(root, receipt):
        key = store(root, receipt)
        receipts.append(key)
        return key

    monkeypatch.setattr(acquisition, "archive_pack_receipt", track)
    version = acquire(tmp_path, capsys, FIRST, LAST)
    roots = resolve_workspace(tmp_path)
    reads = []
    partition = market_versions._partition_rows

    def observe(lake, part, columns, *args, **kwargs):
        reads.append((part["date"], part["table"], tuple(columns)))
        return partition(lake, part, columns, *args, **kwargs)

    monkeypatch.setattr(market_versions, "_partition_rows", observe)
    monkeypatch.setattr(market_versions, "_verify", lambda *_: pytest.fail("unbounded source scan"))
    monkeypatch.setattr(acquisition, "collect_sdk", lambda *_: pytest.fail("unexpected transfer"))
    return roots, version, receipts[0], reads


def test_read_existing_day_without_history_scan(archived):
    roots, version, receipt, reads = archived
    def read(**changes):
        args = dict(day=LAST, symbols=FUNDS, expected_data_kind="synthetic", archive_reference="fixture-v1", before_read=lambda: None)
        return etf_handoff.read_acquired_etf_day(roots, version, receipt, **{**args, **changes})

    for change in ({"day": "2024-05-01"}, {"symbols": FUNDS[:-1]}, {"expected_data_kind": "real"}):
        with pytest.raises(ValueError):
            read(**change)
    assert not reads
    first = read(day=FIRST)
    second = read()
    assert first != second == read()
    assert sorted(row["symbol"] for row in second["daily"]) == list(FUNDS)
    assert reads == [(day, table, fields) for day in (FIRST, LAST, LAST) for table, fields in (
        ("daily", ("date", "symbol", "available_at", "open", "close", "previous_close", "volume")),
        ("status", ("date", "symbol", "available_at", "suspended")),
    )]


def test_reject_wrong_receipt_withdrawal_damage_and_partial_pair(archived):
    roots, version, receipt, reads = archived
    from prajna_core.data.market_objects import market_key, market_lake, read_daily_version_header

    def call(before_read, key=receipt):
        return etf_handoff.read_acquired_etf_day(
            roots, version, key, day=LAST, symbols=FUNDS, archive_reference="fixture-v1",
            expected_data_kind="synthetic", before_read=before_read,
        )

    with pytest.raises((OSError, ValueError)):
        call(lambda: None, "a"*64)
    header = read_daily_version_header(roots.data, version)
    status = next(p for p in header["partitions"] if p["date"] == LAST and p["table"] == "status")
    path = market_lake(roots.data) / market_key("daily_parquet", status["sha256"])
    saved = path.read_bytes()
    path.unlink()
    with pytest.raises(ValueError):
        call(lambda: None)
    assert not reads
    path.write_bytes(saved)

    def current():
        if reads:
            raise ValueError("revoked after quote")

    with pytest.raises(ValueError, match="revoked after quote"):
        call(current)
    assert [r[1] for r in reads] == ["daily"]
    path.write_bytes(b"bad")
    with pytest.raises(ValueError):
        call(lambda: None)


def test_delayed_consumer_requires_independent_purpose_before_read(archived):
    from prajna_core.data import etf_real_delayed_series as series

    roots, version, receipt, reads = archived
    with pytest.raises(ValueError, match="independent"):
        series._read_acquired_delayed_day(
            roots, purpose=series.FORWARD, day=LAST, members=list(FUNDS), calendar=[FIRST, LAST],
            reference={"version_id": version, "receipt_id": receipt}, verify_entry=None,
            checkpoint=lambda: None,
        )
    assert not reads


def test_single_header_and_no_acquisition_call(archived, monkeypatch):
    roots, version, receipt, reads = archived
    headers = []
    for module in (etf_handoff, market_versions):
        original = module.read_daily_version_header

        def observe(*args, original=original):
            headers.append(args[1])
            return original(*args)

        monkeypatch.setattr(module, "read_daily_version_header", observe)
    monkeypatch.setattr(etf_handoff, "acquire_daily", lambda *_: pytest.fail("acquire"))
    etf_handoff.read_acquired_etf_day(roots, version, receipt, day=LAST, symbols=FUNDS,
        expected_data_kind="synthetic", archive_reference="fixture-v1", before_read=lambda: None)
    assert headers == [version] and len(reads) == 2


def _reference(roots, version, receipt, purpose, day, previous, members, read_at):
    from prajna_core.contracts.schema import digest
    from prajna_core.data.etf_delayed_acquired import ACQUIRED, acquired_pin

    facts = {"day": day, "purpose": purpose, "received_at": read_at, "read_at": read_at,
             "rows": {member: {"opening_status": "normal", "effective_at": day+"T09:30:00+08:00",
                       "reference_session": previous, "previous_close": "9", "close_version": digest(previous),
                       "close_receipt": digest([previous]), "available_at": previous+"T16:00:00+08:00",
                       "share_events": [], "coverage_through": day} for member in members}}
    meta = market_versions.read_daily_version_header(roots.data, version)
    ref = {"scope": ACQUIRED, "purpose": purpose, "day": day, "members": members,
           "version_id": version, "receipt_id": receipt, "archive_reference": "fixture-v1",
           "basis": "vendor_reference", "raw_read_at": read_at, "facts_digest": digest(facts),
           **{p["table"]: p["sha256"] for p in meta["partitions"] if p["date"] == day}}
    return {"acquired": ref, "packet_pin": acquired_pin(roots, ref)}, facts


def _synthetic_only(monkeypatch):
    from prajna_core.data import etf_delayed_acquired

    def read(*args, **kwargs):
        # Only the test substitutes a synthetic origin at the real-only boundary.
        assert kwargs["expected_data_kind"] == "real" and kwargs["archive_reference"] == "fixture-v1"
        kwargs["expected_data_kind"] = "synthetic"
        return etf_handoff.read_acquired_etf_day(*args, **kwargs)

    monkeypatch.setattr(etf_delayed_acquired, "read_acquired_etf_day", read)


def test_same_acquired_version_reaches_three_books_without_another_read(
    archived, tmp_path, monkeypatch, invented_runner,  # noqa: F811
):
    from prajna_core.data import etf_real_delayed_series as series
    from prajna_core.data.etf_delayed_daily import checked_settled_daily_packet
    from prajna_core.registry.portfolio import create_portfolio_package
    from prajna_core.shadow.delayed_forward import calculate_daily_close

    roots, version, receipt, reads = archived
    now = datetime.fromisoformat("2024-05-06T08:30:00+08:00")
    calendar = ["2024-04-26", FIRST, LAST, "2024-05-06"]
    monkeypatch.setattr(series, "_now", lambda: now)
    _synthetic_only(monkeypatch)
    members = list(FUNDS)
    package = create_portfolio_package(tmp_path, "acquired_fixture", members, template="fixed")
    identity = dict(economics._identity(package), data_kind="synthetic", mode="forward_drill",
                    tracking_mode="daily_delayed", warmup_sessions=1)

    def packet(day, at=now):
        previous = calendar[calendar.index(day)-1]
        entry, facts = _reference(roots, version, receipt, series.HISTORY, day, previous, members, now.isoformat())
        body = series._read_acquired_delayed_day(
            roots, purpose=series.HISTORY, day=day, members=members, calendar=calendar,
            reference=entry, verify_entry=lambda *args: lambda: facts, checkpoint=lambda: None)
        return checked_settled_daily_packet(body, day=day, source_version=version, calendar=calendar,
                                             members=members, checked_at=at)

    history, target = packet(FIRST), packet(LAST)
    assert [day for day, *_ in reads] == [FIRST, FIRST, LAST, LAST]
    series._check_history_closes([history, target])
    with monkeypatch.context() as change:
        change.setitem(target["rows"][members[0]], "previous_close", "8")
        with pytest.raises(ValueError, match="prior close"):
            series._check_history_closes([history, target])
    result = calculate_daily_close(identity, package, None, packet=target, history=[history],
        previous=None, prefix=[], calendar=calendar, checked_at=now, checkpoint=lambda: None)
    assert result["plan"]["status"] == "locked"
    assert set(result["snapshot"]["accounts"]) == {"candidate", "benchmark", "buy_hold"}
    assert len(reads) == 4
    assert packet(LAST) == target
    assert not packet(LAST, now.replace(hour=10))["can_lock_today"]


def test_independent_facts_not_guessed_or_substituted(archived, monkeypatch):
    from prajna_core.contracts.schema import digest
    from prajna_core.data import etf_real_delayed_series as series

    roots, version, receipt, reads = archived
    members = list(FUNDS)
    _synthetic_only(monkeypatch)
    entry, facts = _reference(roots, version, receipt, series.FORWARD, LAST, FIRST, members,
                              "2024-05-06T08:12:00+08:00")
    ref = entry["acquired"]

    def consume(purpose=series.FORWARD):
        return series._read_acquired_delayed_day(
            roots, purpose=purpose, day=LAST, members=members, calendar=[FIRST, LAST],
            reference=entry, verify_entry=lambda *args: lambda: facts, checkpoint=lambda: None)

    with pytest.raises(ValueError):
        consume(series.HISTORY)
    with pytest.raises(ValueError, match="preceding session.*"+LAST):
        series._read_acquired_delayed_day(
            roots, purpose=series.FORWARD, day=LAST, members=members, calendar=[LAST],
            reference=entry, verify_entry=lambda *_: pytest.fail("no facts"), checkpoint=lambda: None)
    with monkeypatch.context() as m:
        m.setitem(ref, "daily", ref["status"])
        with pytest.raises(ValueError):
            consume()
    assert not reads
    fact = facts["rows"][members[0]]
    for key, value in (("opening_status", "unknown"), ("effective_at", LAST+"T10:30:00+08:00"),
                       ("share_events", None), ("available_at", LAST+"T09:10:00+08:00"),
                       ("close_version", version), ("reference_session", LAST)):
        with monkeypatch.context() as m:
            m.setitem(fact, key, value)
            m.setitem(ref, "facts_digest", digest(facts))
            with pytest.raises(ValueError):
                consume()
    fact.update(previous_close="8", opening_status="suspended")
    with pytest.raises(ValueError, match="proof"):
        consume()
    ref["facts_digest"] = digest(facts)
    row = consume()["rows"][members[0]]
    assert row["previous_close"] == "8" and row["open"] is None
    ref["basis"] = "actual_close"
    with pytest.raises(ValueError, match="basis"):
        consume()


@pytest.mark.parametrize("fault", ("none", "withdraw-before-publish", "withdraw-before-commit", "lost-response"))
def test_incremental_registered_references_no_republication(case, monkeypatch, capsys, fault):  # noqa: F811
    """Exercise only F. Supply the H index as metadata, never synthesize 121 prices."""
    from contextlib import contextmanager

    from test_etf_real_delayed_series import FIRST as START
    from test_etf_real_delayed_series import MEMBERS, grant, installed, lease, prepare, publish

    from prajna_core.contracts.schema import digest
    from prajna_core.data import acquisition
    from prajna_core.data import etf_real_delayed_series as series
    from prajna_core.data.market_objects import market_key, market_lake

    roots, _, _, state, calendar, _, provenance, _ = case
    installed(case)
    _synthetic_only(monkeypatch)
    days = calendar[121:]
    assert days[0] == START
    receipts, selected, facts_reads, writes, published = [], [], [], [], {}
    store = acquisition.archive_pack_receipt

    def record(root, receipt):
        key = store(root, receipt)
        receipts.append(key)
        return key

    monkeypatch.setattr(acquisition, "archive_pack_receipt", record)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return state["now"].astimezone(tz)

    def packet_for_day(packet):
        packet["calendar"]["rows"] = [[day, "1"]]
        for code in MEMBERS:
            market = ("sz." if code.startswith("1") else "sh.") + code
            for group, row in (
                ("bars", [day, market, "10", "11", "8", "9", "9", "100", "950", "3", "1"]),
                ("directory", [market, "fund", "2020-01-06", "", "5", "1"]),
            ):
                packet[group][market] = dict(packet[group]["sh.511260"], rows=[row])

    with monkeypatch.context() as m:
        m.setattr(acquisition, "datetime", Clock)
        for day, received in zip(days[:-1], days[1:], strict=True):
            state["now"] = datetime.fromisoformat(received+"T08:10:00+08:00")
            version = acquire(roots.root, capsys, day, day, MEMBERS, change=packet_for_day)
            published[day] = _reference(roots, version, receipts[-1], series.FORWARD, day,
                calendar[calendar.index(day)-1], MEMBERS, received+"T08:15:00+08:00")
    state["now"] = datetime.fromisoformat("2025-03-21T14:00:00+08:00")
    proofs = {key: digest(key) for key in ("receipt_digest", "readback_digest", "provenance_digest")}

    @contextmanager
    def retained(*args):
        with provenance(*args) as (_, _, current):
            def select(purpose, day, members):
                assert purpose == series.FORWARD and members == MEMBERS
                selected.append(day)
                return published[day][0]["acquired"], proofs

            def verify(purpose, entry):
                current()
                day = entry["day"]
                assert purpose == series.FORWARD and entry["acquired"] == published[day][0]["acquired"]
                assert all(entry[key] == value for key, value in proofs.items())
                if ((fault == "withdraw-before-publish" and "published_entry_digest" in entry)
                        or state.get("withdraw_during_final_check")):
                    state["active"] = False

                def facts():
                    facts_reads.append(day)
                    return published[day][1]
                return facts

            yield select, verify, current

    monkeypatch.setattr(series, "_open_provider_provenance", retained)
    source = prepare(case)
    for purpose in (series.HISTORY, series.FORWARD):
        grant(case, purpose)
    original_entry = series._entry
    original_publish = series.publish_observation

    def only_forward(fd, binding, source, purpose, day, verify_entry):
        if purpose == series.HISTORY:
            return {"published_entry_digest": digest(day)}
        return original_entry(fd, binding, source, purpose, day, verify_entry)

    def observe(fd, name, value):
        writes.append(value["scope"])
        original_publish(fd, name, value)
        if fault == "lost-response" and value["scope"] == series.ACQUIRED:
            raise OSError("response lost")

    monkeypatch.setattr(series, "_entry", only_forward)
    monkeypatch.setattr(series, "publish_observation", observe)
    state["now"] = datetime.fromisoformat(START+"T08:30:00+08:00")
    binding = series.real_delayed_scope(roots, case[1], case[2], state["now"])
    with series.observation_namespace(roots, namespace=series._NS, write=True) as (fd, _, current):
        series._history_release(fd, binding, source,
            [{"published_entry_digest": digest(d)} for d in source["seed_days"]],
            publish=True, before_publish=current)
    writes.clear()
    previous = None
    for day, today in zip(days[:-1], days[1:], strict=True):
        state["now"] = datetime.fromisoformat(today+"T08:32:00+08:00")
        if fault == "withdraw-before-publish":
            with pytest.raises(ValueError, match="withdrawn"):
                publish(case, series.FORWARD)
            assert not writes
            return
        if fault == "lost-response":
            with pytest.raises(OSError, match="response lost"):
                publish(case, series.FORWARD)
        entry = publish(case, series.FORWARD)
        assert entry["source_previous_entry_digest"] == previous
        previous = entry["published_entry_digest"]
        assert publish(case, series.FORWARD) == entry
        assert facts_reads == [day] and writes == [series.ACQUIRED]
        assert "rows" not in entry and "rows" not in entry["acquired"]
        # A correction cannot be silently substituted after immutable publication.
        with monkeypatch.context() as correction:
            correction.setitem(published[day][1], "received_at", today+"T08:14:00+08:00")
            with lease(case) as (_, check), pytest.raises(ValueError, match="original proof"):
                check.read_previous_daily()
            assert facts_reads.pop() == day
        commits = []
        with lease(case, finalize=lambda commits=commits, day=day: commits.append(day)) as (_, check):
            packet = check.read_previous_daily()
            assert packet["packet_digest"] == entry["packet_digest"]
            assert packet["source_version"] == entry["acquired"]["version_id"]
            assert sorted(packet["rows"]) == MEMBERS
            if fault == "withdraw-before-commit":
                state["withdraw_during_final_check"] = True
                with pytest.raises(ValueError, match="withdrawn"):
                    check.finalize()
                assert not commits
                return
            check.finalize()
            assert commits == [day]
        assert facts_reads == [day, day] and not state["published_reads"]
        facts_reads.clear()
        writes.clear()
    assert selected == days[:-1]
    path = market_lake(roots.data) / market_key("daily_parquet", entry["acquired"]["status"])
    replacement = path.with_name("replacement")
    replacement.write_bytes(path.read_bytes())
    # Check mode and identity independently of the runner's umask.
    replacement.chmod(0o644)
    replacement.replace(path)
    with pytest.raises(ValueError, match="Unsafe independent delayed daily packet"):
        publish(case, series.FORWARD)
    assert not facts_reads and not writes
    path.chmod(0o600)
    with pytest.raises(ValueError, match="physical"):
        publish(case, series.FORWARD)
    assert not facts_reads and not writes


def test_reject_same_bytes_from_another_open_descriptor(archived, monkeypatch, tmp_path):
    import os

    from prajna_core.data import etf_real_delayed_series as series
    from prajna_core.data.market_objects import market_key, market_lake

    roots, version, receipt, reads = archived
    _synthetic_only(monkeypatch)
    entry, facts = _reference(roots, version, receipt, series.FORWARD, LAST, FIRST, list(FUNDS),
                              "2024-05-06T08:12:00+08:00")
    path = market_lake(roots.data) / market_key("daily_parquet", entry["acquired"]["daily"])
    other = tmp_path / "same-bytes"
    other.write_bytes(path.read_bytes())
    original = os.open

    def redirect(target, *args, **kwargs):
        return original(other if target == path else target, *args, **kwargs)

    monkeypatch.setattr(os, "open", redirect)
    with pytest.raises(ValueError, match="physical"):
        series._read_acquired_delayed_day(
            roots, purpose=series.FORWARD, day=LAST, members=list(FUNDS), calendar=[FIRST, LAST],
            reference=entry, verify_entry=lambda *args: lambda: facts, checkpoint=lambda: None)
    assert all(table != "status" for _, table, _ in reads)


def test_first_history_deadline_crossed_inside_verifier_stops_before_facts(archived, monkeypatch):
    from prajna_core.data import etf_real_delayed_series as series

    roots, version, receipt, reads = archived
    members = list(FUNDS)
    now = [datetime.fromisoformat("2024-05-06T09:09:59+08:00")]
    monkeypatch.setattr(series, "_now", lambda: now[0])
    deadline = series._first_history_deadline("2024-05-06")
    entry, facts = _reference(roots, version, receipt, series.HISTORY, LAST, FIRST, members, now[0].isoformat())
    opened = []

    def verify(*_):
        now[0] = now[0].replace(minute=10)

        def body():
            opened.append(LAST)
            return facts
        return body

    with pytest.raises(ValueError, match="cutoff"):
        series._read_acquired_delayed_day(roots, purpose=series.HISTORY, day=LAST, members=members,
            calendar=[FIRST, LAST], reference=entry, verify_entry=verify, checkpoint=deadline)
    assert not opened and not reads
