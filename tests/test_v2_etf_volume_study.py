"""Volume selection on synthetic and mock personal daily custody; no actual market data."""

import pytest
from cli_helpers import data_report
from test_v2_etf_momentum import authorize, request
from test_v2_etf_price_exploration import daily_headers, operator_source  # noqa: F401 - invented custody fixtures
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import SESSIONS, synthetic_release
from test_v2_native_etf_factor import native_cycle

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_volume_scope_and_late_volume_are_not_zero_evidence(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    fields = ("etf_close", "suspended", "etf_volume")
    target = "513300"
    release, _ = synthetic_release(tmp_path, capsys, closes={(target, SESSIONS[3]): "9.9"}, fields=fields,
                                    claim_overrides={(target, SESSIONS[4], "etf_volume"): {"lower": "15:32:00"}})
    research, cycle = native_cycle(lambda *args: data_report(tmp_path, capsys, *args), release, fields=fields)
    req = request(factor, cycle, name="etf_price_volume")
    with no_payload(monkeypatch):
        fit = authorize(factor, req, research)
    assert fit["selection"]["fields"] == ["etf_close", "etf_volume", "suspended"]
    run = ("study-etf", *req, "--grant", fit["grant_id"])
    report = factor(*run)
    one = report["horizons"][0]
    assert one["matched"] == 5 and one["selected"] == 1
    assert one["selected_mean"] == pytest.approx(-1 / 11)
    assert one["losses"] == {"signal:missing_input:etf_volume": 1}
    assert report["evidence_gaps"] == {"known_after_cutoff": 1}
    assert factor(*run, "--verify", report["receipt_id"]) == report


@pytest.mark.parametrize("operator_source", [("513300",)], indirect=True)
def test_mock_personal_volume_reuses_partition_without_altering_price_cut(daily_headers, operator_source, tmp_path,  # noqa: F811
                                                                      capsys, factor, monkeypatch):
    from hashlib import sha256

    import pyarrow as pa
    import pyarrow.parquet as pq
    from test_v2_etf_builds import no_payload
    from test_v2_native_etf_cycle_plan import END, START
    from test_v2_native_etf_cycles import cycle_args

    from prajna_core.contracts.schema import digest
    from prajna_core.data.daily_package import daily_units
    from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE
    from prajna_core.data.market_versions import market_lake

    stored, headers, receipts = operator_source
    stored["plan"]["archive_reference"] = PERSONAL_ARCHIVE
    stored["plan_id"] = digest(stored["plan"])
    version, = headers
    header = headers[version]
    header["license"]["reference"] = PERSONAL_ARCHIVE
    header["units"] = daily_units({"etf"})
    receipts[version]["field_evidence"]["license"]["reference"] = PERSONAL_ARCHIVE
    # Add native volume only to the invented physical development shards, not
    # the immutable price evidence cells. Held-out physical bytes do not exist.
    lake = market_lake(tmp_path / "PrajnaData") / "daily_parquet"
    for part in header["partitions"]:
        if part["table"] != "daily" or part["date"] in SESSIONS[-4:]:
            continue
        path = lake / part["sha256"][:2] / part["sha256"]
        rows = pq.ParquetFile(path).read().to_pylist()
        rows[0]["volume"] = 100 + SESSIONS.index(part["date"])
        buffer = pa.BufferOutputStream()
        pq.write_table(pa.Table.from_pylist(rows), buffer)
        raw = buffer.getvalue().to_pybytes()
        part["sha256"] = sha256(raw).hexdigest()
        new = lake / part["sha256"][:2] / part["sha256"]
        new.parent.mkdir(mode=0o700, exist_ok=True)
        new.write_bytes(raw)
        new.chmod(0o600)

    def data(*cmd, **opts):
        return data_report(tmp_path, capsys, *cmd, **opts)

    def scope(fields, end):
        return ("--symbols", "513300", "--fields", *fields, "--start", START, "--end", end,
                "--as-of", END + "T15:31:00+08:00")

    def grant(fields, end):
        return data("authorize-etf-research", "--etf-handoff-version", "a" * 64,
                    "--research-purpose", "historical_discovery", "--allow-l3", *scope(fields, end),
                    "--expires-at", "2090-01-01T00:00:00Z")["grant_id"]

    price_fields = ("etf_close", "suspended")
    price = grant(price_fields, END)
    build = data("build-daily", "--cycle-reference", "--research-grant", price, *scope(price_fields, END))
    cycle = data(*cycle_args(build["build_id"], price, warmup=0))
    fields = ("etf_close", "etf_volume", "suspended")
    query = ("--personal-research", "--symbols", "513300", "--score-start", SESSIONS[3],
             "--score-end", SESSIONS[7], "--execute")
    volume_query = ("research-etf-multi", "--factor", "etf_price_volume", "--parameters-list", '[{"days":2}]', *query)
    with no_payload(monkeypatch):
        assert "volume" in factor(*volume_query, code=2)["error"]
    volume = grant(fields, SESSIONS[8])
    too_wide = grant(fields, END)
    req = request(factor, cycle, days=2, name="etf_price_volume")
    with no_payload(monkeypatch):
        authorize(factor, (*req, "--personal-research"), price, end=SESSIONS[8], code=2)
        authorize(factor, (*req, "--personal-research"), too_wide, end=SESSIONS[8], code=2)
        fit = authorize(factor, (*req, "--personal-research"), volume, end=SESSIONS[8])
    assert fit["cycle_id"] == cycle["cycle_id"] and fit["frozen_id"] == cycle["frozen_id"]
    assert fit["volume_partition_plan_id"] and fit["selection"]["fields"] == list(fields)
    from prajna_core.data import market_versions

    seen = []
    original = market_versions._partition_rows

    def audited(lake, part, columns, *args, **kwargs):
        seen.append((part["date"], part["table"], set(columns)))
        return original(lake, part, columns, *args, **kwargs)

    monkeypatch.setattr(market_versions, "_partition_rows", audited)
    run = ("study-etf", *req, "--grant", fit["grant_id"])
    result = factor(*run)
    assert len(seen) == 18 and {d for d, _, _ in seen} == set(SESSIONS[:9])
    for _, table, columns in seen:
        assert columns == {"date", "symbol", "available_at"} | ({"close", "volume"} if table == "daily" else {"suspended"})
    audit = result["volume_audit"]
    assert audit["volume_present"] == audit["sessions"] == 9 and audit["volume_missing_or_excluded"] == 0
    assert audit["first_complete_window"]["denominator_units"] == 203
    assert audit["first_complete_window"]["expression_ratio"] == 0
    assert factor(*run, "--verify", result["receipt_id"]) == result
    # Reuse the same original cycle and only its currently allowed fields.
    from test_v2_native_etf_factor import strategy

    from prajna_core.factor import fixed
    from prajna_core.workspace.roots import resolve_workspace

    strategy(tmp_path)
    roots = resolve_workspace(tmp_path)
    seen.clear()
    price_report = factor("research-etf-multi", "--factor", "etf_momentum", "--parameters-list",
                          '[{"days":1},{"days":2}]', "--compare", *query)
    assert len(seen) == 14 and {d for d, _, _ in seen} == set(SESSIONS[1:8])
    assert not any("volume" in columns for _, _, columns in seen)
    seen.clear()
    report, = factor(*volume_query)["reports"]
    assert report["history"] == 3  # Two daily returns require three closing prices.
    assert {d for d, _, _ in seen} == set(SESSIONS[1:8]) and len(seen) == 14
    assert all(("volume" in columns) == (table == "daily") for _, table, columns in seen)
    assert report["coverage"]["513300"]["volume_audit"]["volume_present"] == 7
    for row in [report, *price_report["reports"]]:
        assert row["cycle_id"] == cycle["cycle_id"] and row["version_id"] == "a" * 64
        assert "grant_id" not in row and "expires_at" not in row and row["plan_id"]
        assert factor("read-etf-multi", "--receipt", row["receipt_id"]) == row
    assert fixed.list_keys(roots, "etf_multi_fits") == []
    with no_payload(monkeypatch):
        chosen = factor("reuse-etf-multi", "--receipt", report["receipt_id"], "--for-strategy", "demo_template")
        assert chosen["execution_id"] == report["execution_id"] and not chosen["decision_authorized"]
        assert "research_grant" not in chosen and "horizons" not in chosen
    from prajna_core.data import etf_research_grants as grants

    with monkeypatch.context() as upgraded:
        previous = grants.owner_workspace_reference(roots)
        upgraded.setattr(grants, "owner_workspace_reference", lambda roots: "d" * 64)
        upgraded.setattr(grants, "previous_overlap_owners", lambda roots: None)
        with no_payload(monkeypatch):
            factor(*volume_query, code=2)
        upgraded.setattr(grants, "previous_overlap_owners", lambda roots: {previous})
        assert factor(*volume_query)["reports"][0]["execution_id"] == report["execution_id"]
    narrow = grant(price_fields, SESSIONS[8])
    with no_payload(monkeypatch):
        multi = factor("authorize-etf-multi-fit", *req, "--research-grant", narrow,
                       "--volume-grant", volume, "--personal-research",
                       "--expires-at", "2089-01-01T00:00:00Z")
    seen.clear()
    multi_report = factor("study-etf-multi", *req, "--grant", multi["grant_id"])
    assert len(seen) == 18
    assert multi_report["coverage"]["513300"]["volume_audit"] == audit
    assert multi_report["horizons"][0]["assets"]["513300"]["hold_mean"] == result["horizons"][0]["hold_mean"]
    with no_payload(monkeypatch):
        assert factor("read-etf-multi", "--receipt", multi_report["receipt_id"]) == multi_report
    data("revoke-etf-research", "--research-grant", volume)
    with no_payload(monkeypatch):
        assert "volume" in factor(*volume_query, code=2)["error"]
        factor(*run, code=2)
    second_volume = grant(fields, SESSIONS[8])
    second_fit = authorize(factor, (*req, "--personal-research"), second_volume, end=SESSIONS[8])
    with no_payload(monkeypatch):
        factor(*run, code=2)
    data("revoke-etf-research", "--research-grant", price)
    with no_payload(monkeypatch):
        factor("study-etf", *req, "--grant", second_fit["grant_id"], code=2)
