"""Named Validation Data mode contract; synthetic facts only, no real authorization."""

from copy import deepcopy

import pytest
from test_v2_etf_builds import no_payload
from test_v2_factor_fixed import record_workspace

from prajna_core.data import etf_personal_dataset as datasets
from prajna_core.data import market_versions
from prajna_core.data.etf_personal_fixture import FIXTURE_NAME
from prajna_core.data.market_objects import market_key, market_object
from prajna_core.data.market_versions import market_lake
from prajna_core.governance import named_authority_reader
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_personal_validation_reuses_exact_synthetic_projection_and_rejects_unknown_scope(tmp_path, monkeypatch):
    # The genuine synthetic Data fixture/freeze and physical materializer run.
    # Substitute only the installation prerequisite and governance handoff:
    # this is a Data seam test, not a grant or authorized Validation run.
    record_workspace(tmp_path)
    roots = resolve_workspace(tmp_path)
    roots.data.mkdir(mode=0o700)
    market_lake(roots.data, create=True)
    monkeypatch.setattr(datasets, "verified_discovery_entry", lambda *args: None)
    datasets.record_personal_dataset_fixture(roots, "fixed", FIXTURE_NAME)
    options = {"warmup": 2, "split": {"discovery_end": "2024-03-13"}}
    preview = datasets.prepare_personal_dataset_cut(roots, "fixed", **options)
    record = datasets.prepare_personal_dataset_cut(roots, "fixed", **options, confirm=preview["preview_id"])
    version = record["dataset_id"]
    with datasets.open_personal_discovery(roots, "fixed", version_id=version) as ordinary:
        assert "validation" not in ordinary.metadata
        assert "validation_dates" not in ordinary.metadata
    with datasets.open_personal_validation_reference(roots, "fixed", version_id=version) as (ref, _):
        reference = deepcopy(ref)
    with no_payload(monkeypatch), monkeypatch.context() as report:
        report.setattr(datasets, "_load_source", lambda *a, **kw: pytest.fail("report reopened source"))
        assert datasets.verify_personal_validation_report(roots, reference) is None
        with pytest.raises(ValueError, match="active checked"):
            datasets.require_active_personal_validation_reference(roots, reference)
        for change in ({"validation": []}, {"source_version_id": "a" * 64}, {"build_id": "f" * 64}):
            with pytest.raises(ValueError):
                datasets.verify_personal_validation_report(roots, {**reference, **change})
    reserved = {
        "reference": reference, "warmup": reference["development"][-2:], "validation": reference["validation"],
        "candidate_digest": "1" * 64, "authorization_id": "fixture-use", "operator": "invented",
        "mode": "ordinary", "data_kind": "synthetic",
    }
    authority = object()
    current = deepcopy(reserved)

    def verify(actual_roots, actual_authority):
        assert actual_roots == roots and actual_authority is authority
        return deepcopy(current)

    monkeypatch.setattr(named_authority_reader, "reserved_named_binding", verify)
    with datasets.read_personal_validation_projection(roots, authority) as (original, checkpoint):
        checkpoint()
    current["mode"] = "personal_validation"
    headers, payloads = [], []
    read_header = market_versions.read_daily_version_header
    read_rows = market_versions._partition_rows

    def header(root, identity):
        headers.append(identity)
        return read_header(root, identity)

    def rows(lake, part, columns):
        payloads.append((part["date"], part["table"]))
        return read_rows(lake, part, columns)

    with monkeypatch.context() as probe:
        probe.setattr(market_versions, "read_daily_version_header", header)
        probe.setattr(market_versions, "_partition_rows", rows)
        with datasets.read_personal_validation_projection(roots, authority) as (projection, checkpoint):
            checkpoint()
            assert projection == original
            assert projection["warmup"] == reference["development"][-2:]
            assert projection["dev_calendar"] == reference["validation"]
            assert {row["session"] for row in projection["observations"]} == set(
                projection["warmup"] + projection["dev_calendar"])
            assert projection["scope"] == "native_etf_validation_projection_v1"
            assert projection["formal_validation_eligible"] is projection["shadow_eligible"] is False
    expected = reserved["warmup"] + reserved["validation"]
    assert payloads == [(day, table) for day in expected for table in ("daily", "status")]
    assert len(headers) == 1

    path = market_object(market_lake(roots.data), market_key("daily_versions", headers[0]))
    saved = path.read_bytes()
    for failure in ("header", "revoked"):
        payloads.clear()

        def change(lake, part, columns, failure=failure):
            data = rows(lake, part, columns)
            if failure == "header":
                path.write_bytes(saved + b" ")
            else:
                current["authorization_id"] = "revoked"
            return data

        try:
            with monkeypatch.context() as probe:
                probe.setattr(market_versions, "_partition_rows", change)
                with pytest.raises(ValueError), datasets.read_personal_validation_projection(roots, authority):
                    pytest.fail("A changed header or reservation must stop the next physical read")
            assert len(payloads) == 1
        finally:
            if failure == "header":
                path.write_bytes(saved)
            current["authorization_id"] = reserved["authorization_id"]
    with no_payload(monkeypatch), monkeypatch.context() as blocked:
        def no_materialize(*args, **kwargs):
            pytest.fail("Denied personal Validation must not invoke the physical materializer")

        blocked.setattr(datasets, "materialize_native_etf_cells", no_materialize)
        cases = [
            {**reserved, "mode": "formal_validation"},
            {**reserved, "mode": "personal_validation", "data_kind": "unknown",
             "reference": {**reference, "data_kind": "unknown"}},
            {**reserved, "mode": "personal_validation", "data_kind": "real"},
            {**reserved, "mode": "ordinary", "data_kind": "real",
             "reference": {**reference, "data_kind": "real"}},
            {**reserved, "mode": "personal_validation", "validation": []},
            {**reserved, "mode": "personal_validation", "warmup": reference["warmup"]},
            {**reserved, "mode": "personal_validation", "reference": {**reference, "scope": "unverified"}},
        ]
        for case in cases:
            current = deepcopy(case)
            with pytest.raises(ValueError), datasets.read_personal_validation_projection(roots, authority):
                pytest.fail("Wrong or unverified authority must not disclose Validation")
        current = {**reserved, "mode": "personal_validation"}
        checks = []

        def revoked_after_first(*args):
            checks.append(True)
            if len(checks) > 1:
                raise ValueError("Revoked synthetic test authority")
            return verify(*args)

        with monkeypatch.context() as revoking:
            revoking.setattr(named_authority_reader, "reserved_named_binding", revoked_after_first)
            with (pytest.raises(ValueError, match="Revoked synthetic test authority"),
                  datasets.read_personal_validation_projection(roots, authority)):
                pytest.fail("Revoked authorization must not disclose Validation")
        assert len(checks) == 2
        datasets.withdraw_personal_dataset_source(roots, "fixed")
        with pytest.raises(ValueError, match="permission is not current"):
            datasets.verify_personal_validation_report(roots, reference)
        with pytest.raises(ValueError, match="permission is not current"), datasets.read_personal_validation_projection(
                roots, authority):
            pytest.fail("Withdrawn source must not disclose Validation")
