"""Synthetic checks for the exact physical-read authorization boundary."""

from types import SimpleNamespace

import pytest

from prajna_core.data import market_versions

_DAY = "2024-04-29"
_CODE = "511260"
_PART = {"table": "daily", "date": _DAY, "count": 1}
_HEADER = {
    "data_kind": "synthetic",
    "acquisition": {"plan": {"asset": "etf", "profile": "minimal", "codes": ["sh." + _CODE]}},
    "partitions": [_PART],
}


@pytest.fixture
def reads(tmp_path, monkeypatch):
    calls = []
    index = {}
    (tmp_path / "market_data").mkdir(mode=0o700)

    def header(_root, _version):
        calls.append("header")
        return _HEADER

    def rows(_lake, part, columns):
        assert part is _PART and columns == ["open"]
        calls.append("payload")
        return [{"open": 1.25}]

    monkeypatch.setattr(market_versions, "read_daily_version_header", header)
    monkeypatch.setattr(market_versions, "_partition_rows", rows)

    def read(check=None, *, discovery=True, table="daily"):
        def before_read():
            calls.append("check")
            if check is not None:
                check()

        return market_versions.read_native_etf_partition(
            tmp_path, "synthetic-shard", _DAY, table, [_CODE], ["open"], before_read,
            "synthetic", index, discovery_cached_header=discovery,
        )

    return read, calls


def test_discovery_checks_both_physical_opens_once_and_no_extra_on_cache_hit(reads):
    read, calls = reads
    assert read() == [{"open": 1.25}]
    assert calls == ["check", "header", "check", "payload"]
    calls.clear()
    assert read() == [{"open": 1.25}]
    assert calls == ["check", "payload"]


def test_non_discovery_path_keeps_both_existing_checks(reads):
    read, calls = reads
    read(discovery=False)
    calls.clear()
    assert read(discovery=False) == [{"open": 1.25}]
    assert calls == ["check", "check", "payload"]


@pytest.mark.parametrize("reason", ["expired", "revoked", "source changed"])
@pytest.mark.parametrize("table", ["daily", "status", "calendar"])
def test_cached_header_never_bypasses_live_denial_or_malformed_request_precedence(reads, reason, table):
    read, calls = reads
    read()
    calls.clear()

    def denied():
        raise ValueError(reason)

    with pytest.raises(ValueError, match=reason):
        read(denied, table=table)
    assert calls == ["check"]


def test_cold_header_still_cannot_open_payload_if_permission_changes_after_header(reads):
    read, calls = reads

    def changed():
        if "header" in calls:
            raise ValueError("revoked after header")

    with pytest.raises(ValueError, match="revoked after header"):
        read(changed)
    assert calls == ["check", "header", "check"]


@pytest.mark.parametrize(("portfolio", "purpose", "expected"), [
    (True, "historical_discovery", True),
    (False, "historical_discovery", False),
    (True, "system_replay", False),
    (False, "system_replay", False),
])
def test_only_portfolio_discovery_materialization_opts_in(tmp_path, monkeypatch, portfolio, purpose, expected):
    from prajna_core.data import etf_research_builds as builds

    calls = []
    version = "a" * 64
    fields = {_CODE: {"open"}}
    objects = {(version, _DAY, "daily"): fields}
    access = builds.ETFResearchAccess(
        roots=SimpleNamespace(data=tmp_path), key="synthetic", grant={"data_kind": "synthetic", "purpose": purpose},
        stored={}, headers={version: _HEADER}, receipts={}, deadline=None, portfolio=portfolio,
    )

    def read(root, requests, checkpoint, kind, *, discovery_cached_header):
        assert root == tmp_path and requests == objects and kind == "synthetic"
        assert requests[version, _DAY, "daily"] is fields
        # The shared reader wraps the live check to support an additional
        # consumer guard. Invoke it at the read boundary, not just on entry.
        checkpoint()
        calls.append(discovery_cached_header)
        return ["allowed-payload"]

    monkeypatch.setattr(builds.ETFResearchAccess, "checkpoint", lambda self: calls.append("checkpoint"))
    monkeypatch.setattr(builds, "materialize_native_etf_cells", read)
    assert access.materialize(objects) == ["allowed-payload"]
    assert calls == ["checkpoint", "checkpoint", expected, "checkpoint"]
    calls.clear()
    assert access.materialize(objects, before_read=lambda: calls.append("guard")) == ["allowed-payload"]
    assert calls == ["checkpoint", "guard", "checkpoint", "guard", expected, "checkpoint", "guard"]
