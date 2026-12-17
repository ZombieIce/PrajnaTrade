"""#391 synthetic contract tests, not evidence of a real acquisition or archive."""

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_v2_etf_field_evidence import FUNDS
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import DATES, END, SESSIONS, START
from test_v2_native_etf_cycles import cycle_args, grant_args, project_args, registration, selection

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_research_builds
from prajna_core.data.etf_research_cycles import native_etf_discovery
from prajna_core.data.market_versions import market_lake
from prajna_core.market.pit import observed_signal_clock
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
FIELDS = ("etf_open", "etf_close", "suspended")
PUBLICATION = {"etf_handoff_version": "a" * 64}


@pytest.fixture
def operator_source(tmp_path, monkeypatch, request):
    """Simulate ONLY the operator source boundary. No SDK, production lake or signed packet."""
    record_workspace(tmp_path)
    market_lake(tmp_path / "PrajnaData", create=True)
    plan = {
        "data_kind": "real", "archive_reference": "mock-personal-research",
        "interval": {"start": START, "end": END}, "etf_symbols": list(getattr(request, "param", FUNDS)),
        "versions": ["b" * 64], "field_references": [
            {"version_id": "b" * 64, "receipt_id": "c" * 64, "field_evidence_id": "d" * 64},
        ],
    }
    calendar = {d.isoformat(): ["SSE", "SZSE"] if d.weekday() < 5 else [] for d in DATES}
    stored = {"plan_id": digest(plan), "plan": plan, "calendar_sha256": digest(calendar), "data_kind": "real"}
    headers, receipts = {}, {}

    def inspect(roots, key, checkpoint):
        assert key == PUBLICATION["etf_handoff_version"]
        checkpoint()
        return stored, headers, receipts

    monkeypatch.setattr(etf_research_builds, "read_field_handoff_headers", inspect)
    return stored, headers, receipts


def test_personal_price_source_requires_explicit_exploration_and_exact_license(
    operator_source, tmp_path, capsys, monkeypatch,
):
    stored, _, _ = operator_source
    with no_payload(monkeypatch):
        for purpose in ("system_replay", "historical_discovery"):
            args = grant_args(PUBLICATION, fields=FIELDS, allow_l3=False, purpose=purpose)
            data_report(tmp_path, capsys, *args, code=2)
        args = grant_args(PUBLICATION, fields=FIELDS)
        expiry = args.index("--expires-at")
        data_report(tmp_path, capsys, *args[:expiry], "--confirm-source-until-revoked", *args[expiry + 2:], code=2)
        grant = data_report(tmp_path, capsys, *args)
        assert grant["data_kind"] == "real" and grant["archive_reference"] == "mock-personal-research"
        key = grant["grant_id"]
        data_report(tmp_path, capsys, "build-daily", "--research-grant", key, *selection(FIELDS), code=2)
        stored["plan"]["archive_reference"] = "unrelated-archive"
        data_report(tmp_path, capsys, *registration(key, FIELDS), code=2)
        stored["plan"]["archive_reference"] = "fixture-v1"
        data_report(tmp_path, capsys, *args, code=2)
        assert data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", key)["data_kind"] == "real"


@pytest.fixture
def daily_headers(operator_source, tmp_path, monkeypatch):
    """Invent small test-only daily partitions. Deliberately omit all held-out bytes."""
    from hashlib import sha256

    import pyarrow as pa
    import pyarrow.parquet as pq

    from prajna_core.data import market_versions
    from prajna_core.data.daily_package import daily_units

    stored, headers, receipts = operator_source
    symbols = stored["plan"]["etf_symbols"]
    version, = stored["plan"]["versions"]
    parts, cells = [], []
    received = "2025-01-07T10:05:00+08:00"
    license_info = {"reference": stored["plan"]["archive_reference"], "scope": "private_research_and_archive"}
    units = daily_units({"etf"})
    for day in SESSIONS:
        for table, values in (("daily", {"open": "10", "close": "12"}), ("status", {"suspended": False})):
            rows = [{"symbol": s, "date": day, "available_at": received, **values} for s in symbols]
            buffer = pa.BufferOutputStream()
            pq.write_table(pa.Table.from_pylist(rows), buffer)
            data = buffer.getvalue().to_pybytes()
            fingerprint = sha256(data).hexdigest()
            if day not in SESSIONS[-4:]:
                root = market_lake(tmp_path / "PrajnaData") / "daily_parquet" / fingerprint[:2]
                root.mkdir(mode=0o700, parents=True, exist_ok=True)
                path = root / fingerprint
                path.write_bytes(data)
                path.chmod(0o600)
            parts.append({"table": table, "date": day, "count": len(symbols), "sha256": fingerprint})
            for symbol in symbols:
                for col, value in values.items():
                    field = f"etf_{col}" if table == "daily" else col
                    clock = "09:30" if col == "open" else "15:00"
                    cells.append({
                        "symbol": symbol, "session": day, "field": field, "unit": units[field],
                        "record_id": digest([symbol, day, field]), "effective_at": f"{day}T{clock}:00+08:00",
                        "release": {"kind": "exploratory_assumption", "lower": None, "upper": None,
                                    "precision": "unknown", "basis": "daily_bar_after_close_for_exploration"},
                        "revision": None, "replaces": None, "state": "observed", "presence": "present",
                        "historical": {"grade": "L3", "reason": "daily_price_exploration_assumption"},
                        "value_sha256": digest({"unit": units[field], "value": value}),
                    })
    source = {"data_kind": "real", "source": "baostock-public-daily", "license": license_info}
    headers[version] = {
        **source, "partitions": parts, "interval": stored["plan"]["interval"],
        "acquisition": {"plan": {"asset": "etf", "profile": "minimal", "codes": ["sh." + s for s in symbols]}},
    }
    stored["exchange_sessions"] = SESSIONS
    stored["shards"] = [{"version_id": version, "securities": {
        symbol: {"listing": START, "delisting": None} for symbol in symbols
    }}]
    receipts[version] = {
        "field_evidence": {**source, "clock": observed_signal_clock(), "cells": cells},
        "field_evidence_observation": {"system": {"received_at": received, "queryable_observed_by": received}},
    }
    monkeypatch.setattr(market_versions, "read_daily_version_header", lambda _, key: headers[key])
    return cells


def test_daily_assumption_is_not_a_publication_or_system_replay(daily_headers, tmp_path, capsys, monkeypatch):
    with no_payload(monkeypatch):
        grant = data_report(tmp_path, capsys, *grant_args(PUBLICATION, fields=FIELDS))["grant_id"]
        build = data_report(tmp_path, capsys, *registration(grant, FIELDS))
        assert build["data_kind"] == "real" and build["cycle_reference_only"]
        cycle = data_report(tmp_path, capsys, *cycle_args(build["build_id"], grant, warmup=0))
        assert cycle["development"] == SESSIONS[:9] and cycle["validation_boundary"]["sessions"] == 4
        assert cycle["data_kind"] == "real" and cycle["exploration_only"]
        data_report(tmp_path, capsys, *project_args(cycle, grant), "--end", END, code=2)
        with pytest.raises(ValueError):
            with native_etf_discovery(resolve_workspace(tmp_path), cycle["name"], cycle["cycle_id"], grant):
                pytest.fail("Existing synthetic consumers must not receive a personal source")
    report = data_report(tmp_path, capsys, *project_args(cycle, grant))
    assert report["data_kind"] == "real" and report["exploration_only"]
    assert not report["formal_validation_eligible"] and not report["shadow_eligible"]
    assert len(report["observations"]) == 81
    assert {r["session"] for r in report["observations"]} == set(SESSIONS[:9])
    for item in report["observations"]:
        assert item["grade"] == "L3" and item["release"]["upper"] is None
        assert item["system"]["received_at"] == "2025-01-07T10:05:00+08:00"
        assert item["effective_at"][11:16] == ("09:30" if item["field"] == "etf_open" else "15:00")
    with no_payload(monkeypatch):
        data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", grant)
        data_report(tmp_path, capsys, *project_args(cycle, grant), code=2)


@pytest.mark.parametrize("defect", ["late", "revision", "opening_status", "promoted", "unknown"])
def test_assumption_does_not_cover_conflicting_facts(daily_headers, tmp_path, capsys, monkeypatch, defect):
    day = SESSIONS[3]
    field = "suspended" if defect == "opening_status" else "etf_close"
    fact = next(row for row in daily_headers if row["field"] == field and row["session"] == day)
    if defect == "late":
        fact["release"]["upper"] = day + "T15:31:00.000001+08:00"
    elif defect == "revision":
        fact["replaces"] = "e" * 64
    elif defect == "opening_status":
        fact["effective_at"] = day + "T09:30:00+08:00"
    elif defect == "unknown":
        fact["historical"] = {"grade": None, "reason": None}
    else:
        fact["historical"]["grade"] = "L1"
    with no_payload(monkeypatch):
        grant = data_report(tmp_path, capsys, *grant_args(PUBLICATION, fields=FIELDS))["grant_id"]
        build = data_report(tmp_path, capsys, *registration(grant, FIELDS))
        data_report(tmp_path, capsys, *cycle_args(build["build_id"], grant, warmup=0), code=2)


def test_price_gap_stays_in_discovery_without_advancing_the_anchor(daily_headers, tmp_path, capsys):
    gap = SESSIONS[4]
    for row in daily_headers:
        if row["session"] == gap and row["field"] != "suspended":
            row["presence"] = "untraded_placeholder"
            row["historical"] = {"grade": None, "reason": "untraded_placeholder"}
    grant = data_report(tmp_path, capsys, *grant_args(PUBLICATION, fields=FIELDS))["grant_id"]
    build = data_report(tmp_path, capsys, *registration(grant, FIELDS))
    cycle = data_report(tmp_path, capsys, *cycle_args(build["build_id"], grant, warmup=0))
    projected = data_report(tmp_path, capsys, *project_args(cycle, grant))
    assert projected["dev_calendar"] == SESSIONS[:9]
    assert len(projected["gaps"]) == 6
    assert {r["reason"] for r in projected["gaps"]} == {"untraded_placeholder"}
    assert {r["field"] for r in projected["observations"] if r["session"] == gap} == {"suspended"}
    with native_etf_discovery(resolve_workspace(tmp_path), cycle["name"], cycle["cycle_id"],
                              grant, allow_real_prices=True) as view:
        prior = view.observations(as_of=START + "T15:30:59+08:00")
        assert not prior["observations"]


def test_exchange_calendar_includes_days_before_listing_but_checks_each_active_fund():
    from prajna_core.data.etf_research_cycle_plan import checked_calendar

    dates = SESSIONS[:4]
    calendar = {d: ["SSE", "SZSE"] for d in dates}
    stored = {
        "plan": {"interval": {"start": dates[0], "end": dates[-1]}, "versions": ["a", "b"], "data_kind": "real"},
        "calendar_sha256": digest(calendar), "exchange_sessions": dates,
        "shards": [{"version_id": k, "securities": {symbol: {"listing": listing, "delisting": None}}}
                   for k, symbol, listing in (("a", "511260", dates[1]), ("b", "513300", dates[2]))],
    }
    headers = {
        k: {"interval": stored["plan"]["interval"], "partitions": [
            {"table": "status", "date": day, "count": 1} for day in dates[first:]
        ]} for k, first in (("a", 1), ("b", 2))
    }
    assert [row["date"] for row in checked_calendar(stored, headers)] == dates
    with pytest.raises(ValueError):
        checked_calendar({**stored, "exchange_sessions": dates[1:]}, headers)
    with pytest.raises(ValueError):
        checked_calendar({**stored, "exchange_sessions": [dates[0], *dates]}, headers)
    headers["b"]["partitions"].pop()
    with pytest.raises(ValueError):
        checked_calendar(stored, headers)
