"""#457: independent history metadata preview, with invented SDK responses only."""
import json
import os
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest
from cli_helpers import data_report
from test_etf_price_admission import organize_for_reader
from test_v2_etf_basket_continuity import invented_basket_history
from test_v2_etf_builds import no_payload
from test_v2_etf_history import history
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core.data import (
    acquisition,
    etf_frozen_layout,
    etf_handoff,
    etf_history,
    etf_members,
    etf_personal_dataset,
)
from prajna_core.data.etf_decision_control import DecisionStopped, bind_controls
from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def independent_fixture_days():
    start = date(2026, 1, 5)
    return [(start + timedelta(days=i)).isoformat() for i in range(210)
            if (start + timedelta(days=i)).weekday() < 5][:140]


@contextmanager
def _scoped_projection_reads(data, parent_version, symbol, selected_days, compact, monkeypatch, *,
                             frozen=None, earlier=()):
    release = read_pack_receipt(data, parent_version)
    lake = data / "market_data"
    partitions = set()
    members = {}
    for version in release["plan"]["versions"]:
        header = read_daily_version_header(data, version)
        if any(code[3:] == symbol for code in header["acquisition"]["plan"]["codes"]):
            partitions.update(part["sha256"] for part in header["partitions"]
                              if part["table"] == "daily" and part["date"] in (earlier or selected_days))
    pins = dict.fromkeys((frozen or release.get("member_indexes", {})).values(), selected_days)
    if earlier and compact:
        # The native writer can bind both logical ranges to the same index.
        for pin in release["member_indexes"].values():
            pins[pin] = set(pins.get(pin, ())).union(earlier)
    for pin, allowed_days in pins.items():
        index = json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes())
        path = lake / "etf_members" / index["file"][:2] / (index["file"] + ".parquet")
        info = path.stat()
        spans = {(index["footer"], index["size"])} if index["symbol"] == symbol else set()
        if index["symbol"] == symbol:
            spans.update(tuple(index["locations"][day][field][:2])
                         for day in allowed_days for field in ("close", "available_at"))
        members[info.st_dev, info.st_ino] = sorted(spans)
    read = {"partitions": set(), "member": 0, "files": set(), "footers": []}
    original_open, original_pread = Path.open, os.pread

    def guard_open(path, *args, **kwargs):
        group = path.parent.parent.name
        assert group not in ("daily_sources", "daily_clocks"), "unexpected full payload"
        if group == "daily_parquet":
            assert not compact and path.name in partitions, "unexpected dated partition"
            read["partitions"].add(path.name)
        return original_open(path, *args, **kwargs)

    def guard_pread(fd, size, offset):
        stat = os.fstat(fd)
        spans = members.get((stat.st_dev, stat.st_ino))
        if frozen is not None:
            assert spans is not None, "unexpected ETF member"
        if spans is not None:
            end = offset + size
            position = offset
            for left, right in spans:
                if left <= position < right:
                    position = max(position, right)
                if position >= end:
                    break
            assert position == end, "unexpected original member bytes"
            if end == stat.st_size:
                read["footers"].append((stat.st_dev, stat.st_ino))
            read["member"] += 1
            read["files"].add((stat.st_dev, stat.st_ino))
        return original_pread(fd, size, offset)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", guard_open)
        patch.setattr(os, "pread", guard_pread)
        yield read, partitions


def _check_live_parent_layout(roots, parent, view, days, monkeypatch):
    # Admission already checked the independent evidence. The parent Build
    # is still a live input even when the selected layout has not changed.
    def repeated_digest(*args):
        pytest.fail("original child history sorted again during layout lookup")

    assess = etf_personal_dataset._PinnedSource.assess

    def only_child(source, selection):
        assert source.body["source_version_id"] != parent, "reassessed the same original parent freeze"
        return assess(source, selection)

    with monkeypatch.context() as unchanged:
        unchanged.setattr(etf_personal_dataset._PinnedSource, "assess", only_child)
        unchanged.setattr(etf_personal_dataset, "_independent_evidence_digest", repeated_digest)
        assert view.portfolio_layout() == "member_file+frozen_columns"
        _check_earlier_prefix(roots, parent, view, days, monkeypatch)
    records = etf_personal_dataset.shared_native_cycle_records

    def changed_coverage(lake):
        return [dict(row, coverage={}) if row.get("version_id") == parent else row for row in records(lake)]

    with monkeypatch.context() as changed, no_payload(monkeypatch):
        changed.setattr(etf_personal_dataset, "shared_native_cycle_records", changed_coverage)
        changed.setattr(os, "pread", lambda *args: pytest.fail("read before parent verification"))
        with pytest.raises(ValueError, match="parent freeze"):
            view.portfolio_projection()
    read = etf_personal_dataset.read_build_manifest

    def changed_build(data, key):
        return dict(read(data, key), source_id="0" * 64)

    with monkeypatch.context() as changed, no_payload(monkeypatch):
        changed.setattr(etf_personal_dataset, "read_build_manifest", changed_build)
        changed.setattr(os, "pread", lambda *args: pytest.fail("read before parent verification"))
        with pytest.raises(ValueError, match="Build"):
            view.portfolio_projection()


def _check_earlier_prefix(roots, parent, view, days, monkeypatch):
    """Check one price column on both sides of the actual frozen file boundary."""
    selection = dict(symbols=["510880"], fields=["etf_close"], start=days[6], end=days[7])
    pins = dict(view._layout.indexes)
    with _scoped_projection_reads(roots.data, parent, "510880", {days[7]}, True, monkeypatch,
                                  frozen=pins, earlier={days[6]}) as (reads, _):
        expected = view.portfolio_projection(expected_layout="member_file+frozen_columns", **selection)
        source_pin = read_pack_receipt(roots.data, parent)["member_indexes"]["510880"]
        assert len(reads["files"]) == len({source_pin, pins["510880"]})
        assert len(reads["footers"]) == 2 and not reads["partitions"]
        assert view.member_observations(**selection) == expected["observations"]
    assert [row["session"] for row in expected["observations"]] == days[6:8]
    # Exercise the same admitted daily archive as a pre-member publication.
    with monkeypatch.context() as patch:
        patch.setattr(etf_personal_dataset, "_independent_original_pins", lambda *_: None)
        with _scoped_projection_reads(roots.data, parent, "510880", {days[7]}, False, monkeypatch,
                                      frozen=pins, earlier={days[6]}) as (reads, allowed):
            assert view.portfolio_layout() == "daily_partitions+frozen_columns"
            with pytest.raises(ValueError, match="layout changed"):
                view.portfolio_projection(expected_layout="member_file+frozen_columns", **selection)
            assert not reads["files"] and not reads["partitions"]
            assert view.portfolio_projection(**selection) == expected
            assert len(reads["files"]) == 1 and reads["partitions"] == allowed and len(allowed) == 1


@pytest.mark.parametrize("compact", [False, True], ids=("dated", "member"))
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_independent_history_preview_reuses_only_authorized_metadata(tmp_path, capsys, transfers, platform, monkeypatch, compact):
    workspace = tmp_path / "managed"
    assert initialize(workspace, platform).returncode == 0
    if not compact:
        from test_v2_etf_history import legacy_daily

        legacy_daily(monkeypatch)
    days = independent_fixture_days()
    first, end, cut = days[0], days[-1], days[134]
    four = ("510880", "513500", "511010", "518880")
    five = (*four, "511260")
    six = (*five, "159985")
    listings = dict.fromkeys(four, first) | {"511260": days[5], "159985": days[8]}
    invented_basket_history(transfers, listed=first)
    populate = transfers.amend

    def amend(packet):
        populate(packet)
        code, = packet["directory"]
        symbol = code[3:]
        listing = listings[symbol]
        packet["directory"][code]["rows"][0][2] = listing
        bars = packet["bars"][code]["rows"]
        bars[:] = [row for row in bars if row[0] >= listing]
        if symbol in ("510880", "511260"):
            gap_index = 3 if symbol == "510880" else 6
            row = next(row for row in bars if row[0] == days[gap_index])
            row[2:] = ["9", "9", "9", "9", "9", "0", "0", "3", "1"]

    transfers.amend = amend

    def request(symbols, *args, code=0):
        return history(workspace, capsys, "--personal-research", "--symbols", *symbols, *args,
                       start=first, end=end, code=code)

    registered = request(six, "--execute", "--dataset", "six")
    parent = registered["etf_handoff_version"]
    assert len(transfers) == 6 and registered["securities"]["510880"]["zero_volume_dates"] == [days[3]]
    opts = ("etf-dataset", "--name", "six", "--source-version", parent, "--warmup", "120", "--discovery-end", cut)
    plan = data_report(workspace, capsys, *opts)
    assert plan["warmup"] == {"start": days[8], "sessions": 120}
    assert plan["development"] == {"start": days[128], "end": cut, "sessions": 7}
    assert data_report(workspace, capsys, *opts, "--confirm", plan["preview_id"])["status"] == "recorded"
    lake = workspace / "PrajnaData/market_data"
    origin = workspace / ".prajna/etf-datasets"

    def snapshot():
        paths = [*origin.glob("*.json"), *(p for p in (lake / "daily_cycles/native-etf").iterdir() if p.is_file())]
        return {path: path.read_bytes() for path in paths}

    before = snapshot()

    def forbidden(*args, **kwargs):
        pytest.fail("Independent history preview attempted payload, registration or acquisition")

    def preview(name, symbols, *extra, version=parent, mode="--preview", code=0):
        return request(symbols, mode, "--independent-history", "--dataset", name, "--version", version, *extra, code=code)

    with monkeypatch.context() as guard, no_payload(monkeypatch):
        guard.setattr(acquisition, "collect_sdk", forbidden)
        guard.setattr(etf_handoff, "verify_minimal_capture", forbidden)
        guard.setattr(etf_handoff, "_verified_rows", forbidden)
        guard.setattr(etf_members, "materialize", forbidden)
        guard.setattr(etf_personal_dataset, "record_dataset_source", forbidden)
        boundary = None
        for name, basket, index, limiting in (("five-preview", five, 7, "511260"),
                                               ("four-preview", four, 4, "510880"),
                                               ("six-preview", six, 8, "159985")):
            result = preview(name, basket)
            assert result["status"] == "planned" and result["proposed_name"] == name
            assert result["warmup"] == {"start": days[index], "end": days[index + 119], "sessions": 120}
            assert result["development"] == {"start": days[index + 120], "end": cut, "sessions": 135 - index - 120}
            assert result["additional_scoring_sessions"] == 8 - index and result["limiting_members"] == [limiting]
            assert result["validation_sessions"] == 5 and result["source_version_id"] == parent
            assert result["requests"] == result["market_payload_reads"] == 0 and result["transfers"] == []
            assert result["metadata_coverage_status"] == "complete" and result["preview_id"]
            if basket == five:
                assert any(gap["session"] == days[6] and gap["reason"] == "untraded_placeholder"
                           for gap in result["coverage"]["511260"]["field_gaps"])
            assert not any(result[key] for key in ("registered", "ready_for_discovery", "formal_validation_eligible", "shadow_eligible"))
            assert all(day not in str(result["coverage"]) for day in days[135:])
            assert not boundary or boundary == result["validation_calendar_digest"]
            boundary = result["validation_calendar_digest"]
            assert any(gap["session"] == days[3] and gap["reason"] == "untraded_placeholder"
                       for gap in result["coverage"]["510880"]["field_gaps"])
        suffix = preview("five-suffix", five, "--effective-start", days[7])
        assert suffix["warmup"]["start"] == days[7] and suffix["development"]["sessions"] == 8
        assert suffix["metadata_coverage_status"] == "complete" and suffix["validation_calendar_digest"] == boundary
        assert len(suffix["preview_id"]) == 64
        assert suffix["preview_id"] == preview("five-suffix", five, "--effective-start", days[7])["preview_id"]
        assert suffix["preview_id"] != preview("another-suffix", five, "--effective-start", days[7])["preview_id"]
        assert suffix["preview_id"] != preview("five-suffix", five, "--effective-start", days[8])["preview_id"]
        assert suffix["preview_id"] != preview("five-suffix", four, "--effective-start", days[7])["preview_id"]
        assert preview("before-listing", five, "--effective-start", days[0], code=2)["status"] == "error"
        assert preview("warmup-gap", five, "--effective-start", days[5], code=2)["status"] == "error"
        assert preview("outside-session", five, "--effective-start", "2026-01-10", code=2)["status"] == "error"
        assert preview("protected-start", five, "--effective-start", days[135], code=2)["status"] == "error"
        assert preview("six", five, code=2)["status"] == "error"
        assert preview("wrong-version", five, version="f" * 64, code=2)["status"] == "error"
        assert preview("outside", (*five, "515080"), code=2)["status"] == "error"
        assert preview("write", five, mode="--execute", code=2)["status"] == "error"
        assert preview("old-subset", five, mode="--offline", code=2)["status"] == "error"
    assert len(transfers) == 6 and snapshot() == before
    with no_payload(monkeypatch):
        verified = preview("five-register", five, "--effective-start", days[7])
        assert preview("five-register", five, "--effective-start", days[7], "--confirm-independent-history", "f" * 64,
                       mode="--offline", code=2)["status"] == "error"
        assert snapshot() == before
        original_write = etf_personal_dataset._write

        def interrupted_source_write(path, body):
            if body.get("name") == "five-register":
                raise etf_personal_dataset.DatasetIntakeError("injected source write interruption")
            return original_write(path, body)

        with monkeypatch.context() as interrupted:
            interrupted.setattr(etf_personal_dataset, "_write", interrupted_source_write)
            assert preview("five-register", five, "--effective-start", days[7], "--confirm-independent-history",
                           verified["preview_id"], mode="--offline", code=2)["status"] == "error"
        assert snapshot() == before
        original_report = read_pack_receipt(workspace / "PrajnaData", parent)
        pin = original_report["member_indexes"]["510880"]
        index = json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes())
        member = lake / "etf_members" / index["file"][:2] / (index["file"] + ".parquet")
        withheld = tmp_path / "withheld-member"
        member.rename(withheld)
        try:
            assert preview("five-register", five, "--effective-start", days[7], "--confirm-independent-history",
                           verified["preview_id"], mode="--offline", code=2)["status"] == "error"
            assert snapshot() == before
        finally:
            withheld.rename(member)
        result = preview("five-register", five, "--effective-start", days[7], "--confirm-independent-history",
                         verified["preview_id"], mode="--offline")
        assert result["status"] == "recorded" and result["requests"] == 0 and len(transfers) == 6
        assert not result["ready_for_discovery"]
        assert all(snapshot()[path] == raw for path, raw in before.items())
        assert preview("five-register", five, "--effective-start", days[7], "--confirm-independent-history",
                       verified["preview_id"], mode="--offline") == result
        assert preview("five-register", four, "--effective-start", days[7], "--confirm-independent-history",
                       verified["preview_id"], mode="--offline", code=2)["status"] == "error"
        before_alias = snapshot()
        with monkeypatch.context() as intake_guard:
            intake_guard.setattr(etf_history, "_sync", forbidden)
            assert request(five, "--execute", "--dataset", "five-register", code=2)["status"] == "error"
            assert request(five, "--offline", "--version", parent, "--dataset", "five-register", code=2)["status"] == "error"
        assert snapshot() == before_alias
        child_opts = ("etf-dataset", "--name", "five-register", "--source-version", result["source_version_id"],
                      "--warmup", "120", "--discovery-end", cut)
        child_plan = data_report(workspace, capsys, *child_opts)
        assert child_plan["warmup"]["start"] == days[7] and child_plan["development"]["start"] == days[127]
        def interrupted_freeze_commit(path, body):
            if path == origin / "origin.json" and (body.get("freeze") or {}).get("state") == "recorded":
                raise etf_personal_dataset.DatasetIntakeError("injected lost final origin write")
            return original_write(path, body)

        with monkeypatch.context() as interrupted:
            interrupted.setattr(etf_personal_dataset, "_write", interrupted_freeze_commit)
            assert data_report(workspace, capsys, *child_opts, "--confirm", child_plan["preview_id"], code=2)["status"] == "error"
        pending = json.loads((origin / "origin.json").read_text())["freeze"]
        assert pending["state"] == "pending" and pending["confirmation"] == child_plan["preview_id"]
        assert data_report(workspace, capsys, *child_opts, code=2)["status"] == "error"
        assert data_report(workspace, capsys, *child_opts, "--confirm", "f" * 64, code=2)["status"] == "error"
        child_cut = data_report(workspace, capsys, *child_opts, "--confirm", child_plan["preview_id"])
        assert child_cut["status"] == "recorded" and child_cut["development"]["sessions"] == 8
        assert data_report(workspace, capsys, *child_opts)["status"] == "recorded"
        assert preview("five-register", five, "--effective-start", days[7], "--confirm-independent-history",
                       verified["preview_id"], mode="--offline") == result
    after = snapshot()
    assert all(after[path] == raw for path, raw in before.items() if path != origin / "origin.json")
    roots = resolve_workspace(workspace)
    with _scoped_projection_reads(roots.data, parent, "510880", set(days[7:9]), compact, monkeypatch) as (reads, allowed):
        with etf_personal_dataset.open_personal_discovery(roots, "five-register", version_id=child_cut["dataset_id"]) as view:
            # Both paths must use the member once a bound original is available.
            assert view.portfolio_layout() == "member_file"
            project = view.portfolio_projection if compact else view.observations
            projection = project(symbols=["510880"], fields=["etf_close"], start=days[7], end=days[8])
            assert [(row["session"], row["symbol"], row["value"]) for row in projection["observations"]] == [
                (days[7], "510880", "9"), (days[8], "510880", "9")]
            with pytest.raises(ValueError):
                project(symbols=["510880"], fields=["etf_close"], end=days[135])
            # Simulate an already-bound narrow control context without
            # installing an unrelated layout. Even there, a parent mutation
            # during the decision must fail before it is restored.
            child_path = origin / ("source-" + result["source_id"] + ".json")
            parent_path = origin / ("source-" + registered["dataset_source"]["source_id"] + ".json")
            raw = parent_path.read_bytes()
            modified = raw.replace(b'"name":"six"', b'"name":"fix"')
            assert modified != raw and len(raw) == len(modified)
            controls = bind_controls(child_path.parent, child_path.name)
            guarded = replace(view, _source=replace(view._source, run=replace(view._source.run, controls=controls)))
            with pytest.raises(DecisionStopped), guarded.decision_scope() as decision_check:
                with parent_path.open("r+b") as f:
                    f.write(modified)
                try:
                    decision_check()
                finally:
                    with parent_path.open("r+b") as f:
                        f.write(raw)
            assert parent_path.read_bytes() == raw
        assert reads["member"] > 0 and not reads["partitions"]
        if not compact:
            # A pre-organization archive still has exactly two authorized daily objects.
            with monkeypatch.context() as patch:
                patch.setattr(etf_personal_dataset, "_independent_original_pins", lambda *_: None)
                with etf_personal_dataset.open_personal_discovery(roots, "five-register") as prior:
                    assert prior.observations(symbols=["510880"], fields=["etf_close"],
                                              start=days[7], end=days[8]) == projection
            assert reads["partitions"] == allowed and len(allowed) == 2
    if not compact:
        proposal = preview("four-new", four)
        chosen = preview("four-new", four, "--confirm-independent-history", proposal["preview_id"], mode="--offline")
        options = ("etf-dataset", "--name", "four-new", "--source-version", chosen["source_version_id"],
                   "--warmup", "120", "--discovery-end", cut)
        plan = data_report(workspace, capsys, *options)
        target = data_report(workspace, capsys, *options, "--confirm", plan["preview_id"])
        provider = organize_for_reader(roots, five, monkeypatch, "five-register", first, end)
        with etf_personal_dataset.open_price_portfolio(roots, "four-new", preview=False) as view:
            _check_live_parent_layout(roots, parent, view, days, monkeypatch)

            def changed_receipt(data, version):
                other = read_pack_receipt(data, version)
                other["plan"]["date_view"]["parents"] = ["f" * 64]
                return other

            def wrong_field_version(data, version):
                other = read_pack_receipt(data, version)
                for ref in other["plan"]["field_references"]:
                    ref["field_evidence_id"] = "e" * 64
                return other

            with monkeypatch.context() as altered, no_payload(monkeypatch):
                altered.setattr(etf_frozen_layout, "read_pack_receipt", changed_receipt)
                assert view.for_scoring(days[129], days[133]).portfolio_layout() == "member_file"
                altered.setattr(etf_frozen_layout, "read_pack_receipt", wrong_field_version)
                with pytest.raises(ValueError, match="custody"):
                    view.for_scoring(days[129], days[133])
            scoped = view.for_scoring(days[129], days[133])
            assert scoped.portfolio_layout() == "frozen_columns"
            assert scoped.metadata["dataset_id"] == target["dataset_id"] != provider["dataset_id"]
            assert scoped.layout_proof()["committed"]
            pins = dict(scoped._layout.indexes)
            with _scoped_projection_reads(roots.data, parent, "510880", set(days[9:11]), True,
                                          monkeypatch, frozen=pins) as (reads, _):
                rows = scoped.portfolio_projection(symbols=["510880"], fields=["etf_close"],
                                                   start=days[9], end=days[10])["observations"]
                assert reads["member"] > 0 and not reads["partitions"]
            assert [(r["session"], r["symbol"], r["field"]) for r in rows] == [
                (day, "510880", "etf_close") for day in days[9:11]]
            with pytest.raises(ValueError):
                scoped.portfolio_projection(start=days[8])
            key = provider["dataset_id"]
            link = lake / "etf_frozen_links" / key[:2] / key
            moved = tmp_path / "missing-link"
            link.rename(moved)
            try:
                with pytest.raises(ValueError), no_payload(monkeypatch):
                    view.portfolio_projection()
                with pytest.raises(ValueError), no_payload(monkeypatch):
                    scoped.portfolio_projection()
            finally:
                moved.rename(link)
        assert len(transfers) == 6
    assert data_report(workspace, capsys, "etf-dataset", "--name", "six", "--withdraw-source")["status"] == "completed"
    with no_payload(monkeypatch):
        assert preview("withdrawn", five, code=2)["status"] == "error"
        with pytest.raises(ValueError), etf_personal_dataset.open_personal_discovery(roots, "five-register"):
            pytest.fail("Withdrawn independent source reopened")
        if not compact:
            with pytest.raises(ValueError), etf_personal_dataset.open_price_portfolio(roots, "four-new", preview=False):
                pytest.fail("Withdrawn independent price selection reopened")


def test_development_gap_is_not_a_confirmed_halt():
    gap = "2018-08-17"
    next_session = "2018-08-20"
    coverage = {"511260": {"field_gaps": [{"session": gap, "reason": "untraded_placeholder"}],
                           "session_issues": [{"session": gap, "reason": "missing_quote"}]}}
    assert etf_personal_dataset._independent_window_gaps(coverage, {gap, next_session}) == {gap}
    assert not etf_personal_dataset._independent_window_gaps(coverage, {next_session})
    coverage["511260"]["session_issues"][0]["reason"] = "confirmed_halt"
    assert not etf_personal_dataset._independent_window_gaps(coverage, {gap, next_session})
