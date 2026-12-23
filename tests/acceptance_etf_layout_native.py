"""Offline column placement checks for the local twelve-member experiment."""

import json
import os
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from layout_test_host import native_layout_host
from test_etf_independent import ARGS, assert_independent, independent
from test_v2_etf_history import history
from test_v2_etf_history import transfers as transfers

from prajna_core.data import etf_members as m


pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.fixture(autouse=True)
def native_writer_mode(monkeypatch):
    assert native_layout_host(), "Requires the native macOS 26+ arm64 CPython 3.12 test host"
    monkeypatch.setenv("PRAJNA_TEST_LAYOUT430", "1")


def test_column_layout(tmp_path):
    lake = m.market_lake(tmp_path, create=True)
    days = {}
    for i in range(130):
        day = (date(2020, 1, 1) + timedelta(days=i)).isoformat()
        days[day] = {"status": {"suspended": i == 50, "available_at": day}}
        if i != 50:
            days[day]["daily"] = dict.fromkeys(m._FIELDS, float(i)) | {"available_at": day}
    symbol = "SYN"
    pins = m.publish(tmp_path, {symbol: days}, column_layout=True)
    report = dict(member_indexes=pins, coverage_status="complete")
    idx = json.loads(m._checked(lake, "etf_indexes", pins[symbol]))
    loc = idx["locations"]
    rows = dict(zip(days, m._records(symbol, days), strict=True))
    pread = os.pread
    for start, stop, fields in [
        (0, 120, ("open", "close", "available_at", "status_available_at", "suspended")),
        (42, 52, ("close",)),
        (61, 71, ("suspended", "status_available_at")),
    ]:
        dates = list(days)[start:stop]
        expected = [(idx["footer"], idx["size"])]
        for field in fields:
            parts = [loc[d][field] for d in dates]
            assert all(a[1] == b[0] for a, b in zip(parts, parts[1:], strict=False))
            expected.append((parts[0][0], parts[-1][1]))
        events = []

        def read(fd, length, offset, events=events, expected=expected):
            assert events.pop() == "check"
            events.append("read")
            expected.remove((offset, offset + length))
            return pread(fd, length, offset)

        with patch.object(os, "pread", read):
            actual = m._read_member(
                tmp_path,
                report,
                symbol,
                dict.fromkeys(dates, fields),
                lambda events=events: events.append("check"),
            )
        assert not expected
        assert actual == {d: {k: rows[d][k] for k in fields} for d in dates}
    with (
        pytest.raises(ValueError, match="Unavailable"),
        patch.object(os, "pread", side_effect=AssertionError),
    ):
        m._read_member(tmp_path, report, symbol, {"2099-01-01": ["open"]}, lambda: None)
    with m._object(lake, m._file(idx)).open("r+b") as stream:
        offset = loc[dates[0]]["suspended"][0]
        stream.seek(offset)
        byte = stream.read(1)
        stream.seek(offset)
        stream.write(bytes([byte[0] ^ 1]))
    with pytest.raises(ValueError, match="Damaged"):
        m._read_member(tmp_path, report, symbol, dict.fromkeys(dates, fields), lambda: None)


def test_layout_recovery_without_second_transfer(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data import etf_layout_component

    independent(monkeypatch)

    def missing():
        raise ValueError("missing layout wheel")

    with monkeypatch.context() as absent:
        absent.setattr(etf_layout_component, "verified_component", missing)
        history(tmp_path, capsys, "--execute", *ARGS, code=2)
    assert len(transfers) == 2
    assert not list(tmp_path.rglob("*.parquet"))
    report = history(tmp_path, capsys, "--execute", *ARGS)
    assert report["requests"] == 0 and len(transfers) == 2
    version = report["etf_handoff_version"]
    assert_independent(tmp_path / "PrajnaData", version)
    monkeypatch.setattr(etf_layout_component, "verified_component", missing)
    assert history(tmp_path, capsys, "--offline", "--version", version, *ARGS)["requests"] == 0
