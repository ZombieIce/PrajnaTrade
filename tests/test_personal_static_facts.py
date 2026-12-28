"""Only immutable work can be shared across independent source admissions."""
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from test_v2_factor_fixed import record_workspace

from prajna_core.data import etf_evidence_refs as fields
from prajna_core.data import etf_personal_dataset as data
from prajna_core.data.etf_personal_fixture import FIXTURE_NAME
from prajna_core.data.market_versions import market_lake
from prajna_core.workspace.roots import resolve_workspace


@pytest.mark.usefixtures("isolated_market_roots")
def test_reopen_observes_receipts_clocks_and_build_but_assesses_same_cut_once(tmp_path, monkeypatch):
    record_workspace(tmp_path)
    roots = resolve_workspace(tmp_path)
    roots.data.mkdir(mode=0o700)
    market_lake(roots.data, create=True)
    monkeypatch.setattr(data, "verified_discovery_entry", lambda *args: None)
    data.record_personal_dataset_fixture(roots, "reed", FIXTURE_NAME)
    opts = {"warmup": 2, "split": {"discovery_end": "2024-03-13"}}
    plan = data.prepare_personal_dataset_cut(roots, "reed", **opts)
    cut = data.prepare_personal_dataset_cut(roots, "reed", **opts, confirm=plan["preview_id"])

    def watch(module, name):
        probe = Mock(wraps=getattr(module, name))
        monkeypatch.setattr(module, name, probe)
        return probe

    assess = watch(data, "assess_native_etf_facts")
    verify = watch(fields, "verify_field_readback")
    receipt = watch(fields, "read_pack_receipt")
    manifest = watch(data, "read_build_manifest")

    def reopen():
        with data.open_personal_validation_reference(roots, "reed", version_id=cut["dataset_id"]) as (ref, check):
            check()
            return ref

    with data.personal_read_scope():
        first = reopen()
        n = verify.call_count
        assert n > 0 and receipt.call_count == n
        assert reopen() == first
        assert (assess.call_count, verify.call_count, receipt.call_count, manifest.call_count) == (1, n, 2 * n, 2)
        with monkeypatch.context() as patch:
            patch.setattr(fields, "datetime", Mock(now=lambda tz: datetime(2000, 1, 1, tzinfo=UTC)))
            with pytest.raises(ValueError, match="clocks"):
                reopen()
        with monkeypatch.context() as patch:
            patch.setattr(data, "read_build_manifest", lambda *_: {})
            with pytest.raises(ValueError, match="Build"):
                reopen()
        pin = receipt.call_args.args[1]
        path = roots.data / "market_data" / "pack_receipts" / pin[:2] / pin
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        with pytest.raises(ValueError):
            reopen()
        path.write_bytes(original)
    with data.personal_read_scope():
        assert reopen() == first
    assert (assess.call_count, verify.call_count) == (2, 2 * n)


def test_partition_closure_binds_only_selected_fingerprints_once():
    from prajna_core.data import etf_research_builds as builds

    version, day, symbol = "v", "2024-04-15", "511260"
    fact = dict(version_id=version, session=day, symbol=symbol, field="etf_close", presence="present")
    receipt = {"field_evidence": {"cells": [fact]}}
    part = {"table": "daily", "date": day, "count": 1, "sha256": "f" * 64}
    header = {"acquisition": {"plan": {"codes": ["sh." + symbol]}},
              "partitions": iter([part, {**part, "date": "2024-04-16", "sha256": "b" * 64}])}

    def select():
        return builds.selected_native_etf_partitions([fact], {version: header}, {version: receipt})

    requests, pins = select()
    assert requests.keys() == pins.keys() == {(version, day, "daily")}
    assert pins[version, day, "daily"] == part["sha256"]
    for invalid in ([], [part, part], [{**part, "count": 2}]):
        header["partitions"] = iter(invalid)
        with pytest.raises(ValueError, match="complete native partition"):
            select()


@pytest.mark.parametrize("stop", [None, 1, 2, 3, 4, 5, 6, 7])
def test_complete_read_plan_keeps_every_physical_boundary(tmp_path, monkeypatch, stop):
    from prajna_core.contracts.schema import digest
    from prajna_core.data import etf_research_builds as builds
    from prajna_core.data import market_versions as versions

    stamp = "2024-04-18T00:00:00+00:00"
    symbol = "511260"
    days = ("2024-04-15", "2024-04-16")
    requests = builds.member_requests([
        dict(symbol=symbol, version_id="v", field="etf_close", session=day, unit="price",
             value_sha256=digest({"value": 2, "unit": "price"}), system={"received_at": stamp})
        for day in days])
    header = {"data_kind": "synthetic", "acquisition": {
        "plan": {"asset": "etf", "profile": "minimal", "codes": ["sh." + symbol]}},
        "partitions": [{"table": "daily", "count": 1, "date": day} for day in days]}
    calls = []

    def current():
        calls.append("check")
        if calls.count("check") == stop:
            raise ValueError("revoked")

    def rows(lake, part, columns):
        calls.append("payload")
        assert columns == ["date", "symbol", "available_at", "close"]
        return [dict(date=part["date"], symbol=symbol, available_at=stamp, close=2)]

    monkeypatch.setattr(versions, "read_daily_version_header", lambda *_: calls.append("header") or header)
    monkeypatch.setattr(versions, "_checked", lambda *_: calls.append("recheck"))
    monkeypatch.setattr(versions, "_partition_rows", rows)
    market_lake(tmp_path, create=True)

    def read():
        return builds.materialize_native_etf_cells(tmp_path, requests, current, "synthetic", validation=True)

    expected = ["check", "check", "header", "check", "payload", "check",
                "check", "recheck", "check", "payload", "check"]
    if stop is None:
        assert [cell["session"] for cell in read()] == list(days)
    else:
        with pytest.raises(ValueError, match="revoked"):
            read()
        expected = expected[:[i for i, v in enumerate(expected) if v == "check"][stop - 1] + 1]
    assert calls == expected
