"""Native three-ETF synthetic SDK evidence, through the public Minimal command."""

import json
from hashlib import sha256

import pytest
from cli_helpers import assert_hex, data_report, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
DAY = "2024-04-29"
FUNDS = ("511260", "513300", "518880")


def capture(tmp_path, records, *, amend=None, funds=FUNDS, start=DAY, end="2024-04-30"):
    packet = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
    packet["calendar"]["rows"] = [row for row in packet["calendar"]["rows"] if start <= row[0] <= end]
    for key in ("directory", "bars"):
        packet[key] = {code: table for code, table in packet[key].items() if code[3:] in funds}
    for table in packet["bars"].values():
        table["rows"] = [row for row in table["rows"] if start <= row[0] <= end]
    if amend:
        amend(packet)
    annotated = []
    for record in records:
        table = packet["bars"].get("sh." + record["symbol"], {"fields": [], "rows": []})
        columns = next((dict(zip(table["fields"], row, strict=True)) for row in table["rows"]
                        if row[0] == record["session"]), {})
        field = record["field"]
        value = columns.get({"etf_previous_close": "preclose", "suspended": "tradestatus"}.get(
            field, field.removeprefix("etf_"),
        ))
        unit = {
            "etf_volume": "units", "etf_amount": "CNY", "suspended": "flag",
        }.get(field, "CNY/unit")
        if field == "etf_volume" and value is not None:
            value = int(value)
        if field == "suspended" and value is not None:
            value = value == "0"
        cell = json.dumps({"value": value, "unit": unit}, sort_keys=True, separators=(",", ":")).encode("ascii")
        annotated.append({"value_sha256": sha256(cell).hexdigest(), **record})
    packet["field_evidence"] = {"schema": "synthetic-etf-field-records-v1", "records": annotated}
    encoded = json.dumps(packet).encode()
    path = tmp_path / (sha256(encoded).hexdigest() + ".json")
    path.write_bytes(encoded)
    args = ("minimal-etf", "--start", start, "--end", end,
            *(arg for symbol in funds for arg in ("--symbol", symbol)),
            "--synthetic-sha256", sha256(encoded).hexdigest())
    return args, path


def claim(symbol="511260", field="etf_close", *, kind="exact", lower="15:30:00", upper=None, day=DAY, **changes):
    def instant(clock):
        return f"{day}T{clock}+08:00"

    basis = {"exact": "invented_original_release_record",
             "contemporaneous_bound": "invented_contemporaneous_capture",
             "exploratory_assumption": "invented_daily_publication_rule_and_historical_record",
             "unknown": "none"}[kind]
    evidence = {"kind": kind, "lower": instant(lower), "upper": instant(upper or lower), "basis": basis}
    return {
        "symbol": symbol, "session": day, "field": field, "effective_at": instant("15:00:00"),
        "release": evidence, "revision": "original-1", "replaces": None, "state": "original",
        "expires_at": None, "revoked_at": None, **changes,
    }


def authorized(tmp_path, capsys, records, **scope):
    args, path = capture(tmp_path, records, **scope)
    plan = data_report(tmp_path, capsys, *args, "--preview")
    return (*args, "--archive-reference", "fixture-v1", "--confirm-private-archive", plan["plan_id"]), path


def cells(report):
    return {(x["symbol"], x["session"], x["field"]): x for x in report["field_evidence"]["cells"]}


def test_historical_version_and_verified_local_readback_are_separate(tmp_path, capsys):
    args, path = authorized(tmp_path, capsys, [claim()])
    first = data_report(tmp_path, capsys, *args, "--execute", "--synthetic-sdk", path)
    path.unlink()
    repeat = data_report(tmp_path, capsys, *args, "--offline")

    assert first["data_kind"] == "synthetic"
    assert first["version_id"] == repeat["version_id"]
    assert first["field_evidence"] == repeat["field_evidence"]
    assert_hex(first["field_evidence_id"])
    assert first["field_evidence_id"] == repeat["field_evidence_id"]
    assert first["field_evidence"]["version_id"] == first["version_id"]
    assert first["field_evidence"]["capture_sha256"] == first["capture_sha256"]
    assert first["field_evidence"]["decision_ready"] is False
    entry = cells(first)["511260", DAY, "etf_close"]
    assert entry["historical"]["grade"] == "L1"
    assert entry["historical"]["reason"] == "verified_synthetic_release"
    assert entry["release"]["upper"] == f"{DAY}T15:30:00+08:00"
    assert entry["cutoff"] == f"{DAY}T15:31:00+08:00"
    ticks = repeat["field_evidence_observation"]
    assert ticks["system"]["received_at"] == first["collected_at"]
    assert ticks["system"]["queryable_observed_by"] >= ticks["system"]["received_at"]
    assert ticks["system"]["first_queryable_at"] is None
    assert not ticks["same_session_system_replay"]
    assert first["requests"] == repeat["requests"] == 0


def test_marks_bound_exploratory_crossing_missing_zero_and_restricted_fields(tmp_path, capsys):
    def change(packet):
        zero = packet["bars"]["sh.513300"]["rows"][0]
        zero[7:9] = ["0", "0"]
        packet["bars"]["sh.518880"]["rows"].pop(0)

    records = [
        claim(release={
            "kind": "contemporaneous_bound", "basis": "invented_contemporaneous_capture",
            "lower": None, "upper": f"{DAY}T15:31:00+08:00",
        }),
        claim(field="etf_amount", kind="contemporaneous_bound", lower="15:30:59", upper="15:31:01"),
        claim(field="suspended", lower="15:31:00.000001"),
        claim(field="etf_low", release={"kind": "unknown", "lower": None, "upper": None, "basis": "none"}),
        claim(symbol="513300", field="etf_volume", kind="exploratory_assumption", upper="15:30:59"),
        claim(symbol="513300", field="etf_amount", expires_at="2025-01-01T00:00:00+08:00"),
        claim(symbol="513300", field="etf_close", revoked_at="2025-01-01T00:00:00+08:00"),
    ]
    args, path = authorized(tmp_path, capsys, records, amend=change)
    got = data_report(tmp_path, capsys, *args, "--execute", "--synthetic-sdk", path)
    facts = cells(got)
    checked = {(r["symbol"], r["session"], r["field"]): r for r in got["field_evidence_observation"]["fields"]}
    assert facts["511260", DAY, "etf_close"]["historical"]["grade"] == "L2"
    assert facts["511260", DAY, "etf_close"]["release"]["lower"] is None
    assert checked["511260", DAY, "etf_low"]["reason"] == "no_historical_evidence"
    assert checked["511260", DAY, "etf_amount"]["reason"] == "release_interval_crosses_cutoff"
    assert checked["511260", DAY, "suspended"]["use"] == "diagnosis_only"
    assert checked["511260", DAY, "etf_open"]["reason"] == "no_historical_evidence"
    assert checked["518880", DAY, "etf_volume"]["reason"] == "missing_row"
    assert facts["513300", DAY, "etf_volume"]["presence"] == "zero"
    assert facts["513300", DAY, "etf_amount"]["presence"] == "zero"
    assert checked["513300", DAY, "etf_volume"]["use"] == "discovery_exploration_only"
    assert checked["513300", DAY, "etf_amount"]["reason"] == "fixture_evidence_expired"
    assert checked["513300", DAY, "etf_close"]["reason"] == "fixture_evidence_revoked"
    assert not got["field_evidence"]["formal_validation_eligible"]
    assert not got["field_evidence"]["shadow_eligible"]


def test_later_correction_does_not_change_original_or_supply_earlier_value(tmp_path, capsys):
    original_args, original_fixture = authorized(tmp_path, capsys, [claim()])
    original = data_report(tmp_path, capsys, *original_args, "--execute", "--synthetic-sdk", original_fixture)
    source_id = cells(original)["511260", DAY, "etf_close"]["record_id"]

    def corrected(packet):
        packet["bars"]["sh.511260"]["rows"][0][5] = "10"

    next_args, next_fixture = authorized(
        tmp_path, capsys, [claim(lower="15:32:00", revision="correction-2", state="corrected", replaces=source_id)],
        amend=corrected,
    )
    next_version = data_report(tmp_path, capsys, *next_args, "--execute", "--synthetic-sdk", next_fixture)
    different = cells(next_version)["511260", DAY, "etf_close"]
    assert next_version["version_id"] != original["version_id"]
    assert different["revision"] == "correction-2" and different["replaces"] == source_id
    assert different["historical"] == {"grade": "L4", "reason": "known_after_cutoff"}
    assert different["value_sha256"] != cells(original)["511260", DAY, "etf_close"]["value_sha256"]
    reread = data_report(tmp_path, capsys, *original_args, "--offline")
    assert reread["field_evidence_id"] == original["field_evidence_id"]
    assert cells(reread)["511260", DAY, "etf_close"]["historical"]["grade"] == "L1"


@pytest.mark.parametrize("bad", [
    [claim(), claim()],
    [claim(symbol="000001")],
    [claim(field="st")],
    [claim(value_sha256="f" * 64)],
    [claim(kind="unknown")],  # A claimed timestamp cannot turn an unknown into proof.
    [claim(kind="exact", upper="15:30:01")],
    [claim(effective_at=f"{DAY}T14:00:00+08:00")],
])
def test_invalid_field_claim_cannot_create_an_offline_publication(tmp_path, capsys, bad):
    args, path = authorized(tmp_path, capsys, bad)
    failed = data_report(tmp_path, capsys, *args, "--execute", "--synthetic-sdk", path, code=2)
    assert failed["error"] == "normalization_rejected"
    partial = data_report(tmp_path, capsys, *args, "--offline", code=3)
    assert partial["reason"] == "no_authorized_exact_handoff"
    assert "version_id" not in partial and "field_evidence" not in partial


def test_capture_without_archive_grant_does_not_publish_field_evidence(tmp_path, capsys):
    args, path = capture(tmp_path, [claim()])
    partial = data_report(tmp_path, capsys, *args, "--execute", "--synthetic-sdk", path, code=3)
    assert partial["reason"] == "archive_permission_required"
    assert "version_id" not in partial and "field_evidence" not in partial and "receipt_id" not in partial


def test_evidence_is_not_accepted_by_a_different_synthetic_source_plan(tmp_path, capsys):
    args, path = capture(tmp_path, [claim()])
    args = ("acquire-daily", "--asset", "etf", "--profile", "full", *args[1:5],
            "--symbols", *FUNDS, *args[-2:])
    preview = data_report(tmp_path, capsys, *args, "--preview")
    failed = data_report(tmp_path, capsys, *args, "--archive-reference", "fixture-v1",
                         "--confirm-private-archive", preview["plan_id"],
                         "--execute", "--synthetic-sdk", path, code=2)
    assert failed["error"] == "normalization_rejected"


def test_withdrawal_is_diagnostics_only_and_unresolved_on_time_correction_has_no_grade(tmp_path, capsys):
    args, path = authorized(tmp_path, capsys, [
        claim(state="withdrawn", replaces="1" * 64),
        claim(field="etf_amount", state="corrected", replaces="2" * 64),
    ])
    got = data_report(tmp_path, capsys, *args, "--execute", "--synthetic-sdk", path)
    facts = cells(got)
    assert facts["511260", DAY, "etf_close"]["historical"] == {"grade": "L4", "reason": "withdrawn_source_value"}
    assert facts["511260", DAY, "etf_amount"]["historical"] == {
        "grade": None, "reason": "predecessor_lineage_not_verified",
    }


def test_distinguishes_late_assumption_from_proven_late_economic_fact(tmp_path, capsys):
    # Exact and bounded publication are evidence; an assumption is not.
    args, path = authorized(tmp_path, capsys, [
        claim(kind="exploratory_assumption", lower="15:32:00", upper="15:33:00"),
        claim(field="etf_amount", effective_at=f"{DAY}T15:32:00+08:00", release={
            "kind": "contemporaneous_bound", "basis": "invented_contemporaneous_capture",
            "lower": None, "upper": f"{DAY}T15:33:00+08:00",
        }),
        claim(field="etf_volume", effective_at=f"{DAY}T15:31:00+08:00", lower="15:31:00"),
    ])
    first = data_report(tmp_path, capsys, *args, "--execute", "--synthetic-sdk", path)
    path.unlink()
    offline = data_report(tmp_path, capsys, *args, "--offline")
    assert offline["reused"] and offline["requests"] == 0
    assert first["field_evidence_id"] == offline["field_evidence_id"]
    expected = {
        "etf_close": (None, "hypothetical_release_after_cutoff", "unavailable"),
        "etf_amount": ("L4", "economic_effective_after_cutoff", "diagnosis_only"),
        "etf_volume": ("L1", "verified_synthetic_release", "historical_evidence_only"),
    }
    for report in (first, offline):
        facts = cells(report)
        assert {field: facts["511260", DAY, field]["historical"] for field in expected} == {
            field: {"grade": grade, "reason": reason} for field, (grade, reason, _) in expected.items()
        }
        checked = {(r["symbol"], r["session"], r["field"]): r for r in report["field_evidence_observation"]["fields"]}
        assert {field: checked["511260", DAY, field]["use"] for field in expected} == {
            field: purpose for field, (_, _, purpose) in expected.items()
        }


@pytest.mark.parametrize("funds", [("511260",), ("513300", "518880")])
def test_producer_supports_native_synthetic_subset_capture(tmp_path, capsys, funds):
    args, path = authorized(tmp_path, capsys, [claim(funds[0])], funds=funds)
    first = data_report(tmp_path, capsys, *args, "--execute", "--synthetic-sdk", path)
    assert tuple(code[3:] for code in first["plan"]["codes"]) == funds
    assert {row["symbol"] for row in first["field_evidence"]["cells"]} == set(funds)
    assert first["field_evidence"]["version_id"] == first["version_id"]
    assert first["field_evidence"]["capture_sha256"] == first["capture_sha256"]
    assert not first["field_evidence"]["decision_ready"] and first["requests"] == 0
    path.unlink()
    old = data_report(tmp_path, capsys, *args, "--offline")
    assert old["field_evidence_id"] == first["field_evidence_id"] and old["version_id"] == first["version_id"]
    assert old["reused"] and old["requests"] == 0


def test_producer_does_not_expand_to_other_synthetic_etfs(tmp_path, capsys):
    def unknown_fund(packet):
        code = "sh.515080"
        packet["directory"][code] = {
            "error_code": "0", "fields": ["code", "code_name", "ipoDate", "outDate", "type", "status"],
            "rows": [[code, "invented", "2020-01-06", "", "5", "1"]],
        }
        packet["bars"][code] = {
            "error_code": "0", "fields": ["date", "code", "open", "high", "low", "close", "preclose",
                                         "volume", "amount", "adjustflag", "tradestatus"],
            "rows": [[DAY, code, "10", "11", "8", "9", "9", "100", "950", "3", "1"]],
        }

    args, path = authorized(tmp_path, capsys, [claim("515080")], funds=("515080",), amend=unknown_fund)
    refused = data_report(tmp_path, capsys, *args, "--execute", "--synthetic-sdk", path, code=2)
    assert refused["error"] == "normalization_rejected" and "version_id" not in refused
