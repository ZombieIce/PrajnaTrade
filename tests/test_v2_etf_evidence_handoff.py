"""#355: installed operator publication of references, not a research grant."""

import pytest
from cli_helpers import data_report
from test_v2_etf_field_evidence import DAY, FUNDS, authorized, claim

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
END = "2024-04-30"
PURPOSE = ("--etf-evidence-purpose", "field_evidence_review")
SCOPE = ("--start", DAY, "--end", END, "--expect-data-kind", "synthetic",
         "--archive-reference", "fixture-v1", "--etf-symbols", *FUNDS)


def acquire(root, capsys, records, **kw):
    args, path = authorized(root, capsys, records, **kw)
    return data_report(root, capsys, *args, "--execute", "--synthetic-sdk", path)


def reference(acquisition):
    return ":".join(acquisition[key] for key in ("version_id", "receipt_id", "field_evidence_id"))


def publish_args(acquisition, ref=None):
    return ("init-packs", "--publish-etf", acquisition["version_id"], *SCOPE, *PURPOSE,
            "--etf-field-references", ref or reference(acquisition))


def test_evidence_release_pins_native_version_clocks_and_immutable_replay(tmp_path, capsys):
    original = acquire(tmp_path, capsys, [
        claim(),
        claim(symbol="513300", field="etf_amount", kind="exploratory_assumption", upper="15:30:45"),
        claim(symbol="518880", field="suspended", lower="15:32:00"),
    ])
    args = publish_args(original)
    preview = data_report(tmp_path, capsys, *args, "--preview")
    first = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", preview["plan_id"])
    frozen = first["etf_handoff_version"]
    offline = ("init-packs", "--etf-handoff-version", frozen, *SCOPE, "--offline")
    assert first["scope"] == "etf_field_evidence_handoff_v1"
    assert first["decision_ready"] is first["formal_validation_eligible"] is first["shadow_eligible"] is False
    assert first["requests"] == 0
    assert first["shards"][0]["clock_basis"] == "actual_receipt_only"
    assert first["shards"][0]["last_evidence_at"]["close"] == original["collected_at"]
    pinned = first["field_evidence"][0]
    assert pinned["receipt_id"] == original["receipt_id"]
    assert pinned["field_evidence_id"] == original["field_evidence_id"]
    assert pinned["version_id"] == original["version_id"]
    assert pinned["clock"]["signal_cutoff"] == "15:31"
    assert pinned["system"] == original["field_evidence_observation"]["system"]
    assert pinned["grade_counts"] == {"L1": 1, "L3": 1, "L4": 1}
    assert "cells" not in pinned and "rows" not in first
    assert data_report(tmp_path, capsys, *offline, *PURPOSE) == first
    data_report(tmp_path, capsys, *offline, code=2)


def test_rejects_mixed_version_evidence_source_kind_and_purpose(tmp_path, capsys):
    a = acquire(tmp_path, capsys, [claim()])
    b = acquire(tmp_path, capsys, [claim(lower="15:28:00")])
    for wrong_ref in (
        reference(b),
        ":".join((a["version_id"], b["receipt_id"], a["field_evidence_id"])),
        ":".join((a["version_id"], a["receipt_id"], b["field_evidence_id"])),
    ):
        failed = data_report(tmp_path, capsys, *publish_args(a, wrong_ref), "--preview", code=2)
        assert "etf_handoff_version" not in failed and "shards" not in failed
    args = publish_args(a)
    for flag, value in (("--expect-data-kind", "real"), ("--etf-evidence-purpose", "discovery"),
                        ("--archive-reference", "another-license")):
        index = args.index(flag) + 1
        failed = data_report(tmp_path, capsys, *args[:index], value, *args[index + 1:], "--preview", code=2)
        assert "etf_handoff_version" not in failed and "shards" not in failed


def test_physical_missing_rows_are_not_a_field_timing_gap(tmp_path, capsys):
    def missing(packet):
        packet["bars"]["sh.518880"]["rows"].pop(0)

    original = acquire(tmp_path, capsys, [claim(lower="15:32:00")], amend=missing)
    report = data_report(tmp_path, capsys, *publish_args(original), "--preview", code=3)
    assert report["gaps"] == [{
        "code": "missing_daily_fields", "version_id": original["version_id"], "fields": {"daily": 1, "suspended": 1},
    }]
    assert report["field_evidence"][0]["presence_counts"]["missing_row"] == 8
    assert report["field_evidence"][0]["present_unqualified_reasons"]["known_after_cutoff"] == 1
    assert "etf_handoff_version" not in report


def test_late_revision_creates_separate_release_and_original_remains_pinned(tmp_path, capsys):
    a = acquire(tmp_path, capsys, [claim()])
    from test_v2_etf_field_evidence import cells

    original = cells(a)["511260", DAY, "etf_close"]["record_id"]

    def corrected(packet):
        packet["bars"]["sh.511260"]["rows"][0][5] = "10"

    b = acquire(tmp_path, capsys, [
        claim(lower="15:32:00", state="corrected", revision="corrected-2", replaces=original),
    ], amend=corrected)
    first, second = (
        data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive",
                    data_report(tmp_path, capsys, *args, "--preview")["plan_id"])
        for args in (publish_args(a), publish_args(b))
    )
    assert first["etf_handoff_version"] != second["etf_handoff_version"]
    assert first["field_evidence"][0]["grade_counts"] == {"L1": 1}
    assert second["field_evidence"][0]["grade_counts"] == {"L4": 1}
    assert data_report(tmp_path, capsys, "init-packs", "--etf-handoff-version", first["etf_handoff_version"],
                       *SCOPE, *PURPOSE, "--offline") == first


@pytest.mark.parametrize("key", ["expires_at", "revoked_at"])
def test_field_permission_expiry_and_revocation_reject_before_native_payload(tmp_path, capsys, monkeypatch, key):
    original = acquire(tmp_path, capsys, [claim(**{key: "2025-01-01T00:00:00+08:00"})])
    import prajna_core.data.etf_handoff as handoff

    def forbid(*a, **kw):
        pytest.fail("A revoked or expired field reference must not open native payload")

    monkeypatch.setattr(handoff, "verify_minimal_capture", forbid)
    failed = data_report(tmp_path, capsys, *publish_args(original), "--preview", code=2)
    assert "permission revoked or expired" in failed["error"]


def test_cached_release_checks_current_liveness_before_any_native_payload(tmp_path, capsys, monkeypatch):
    from datetime import UTC, datetime

    from prajna_core.data import etf_evidence_refs, etf_handoff

    original = acquire(tmp_path, capsys, [claim(revoked_at="2100-01-01T00:00:00+08:00")])
    args = publish_args(original)
    preview = data_report(tmp_path, capsys, *args, "--preview")
    released = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", preview["plan_id"])
    read = ("init-packs", "--etf-handoff-version", released["etf_handoff_version"], *SCOPE, *PURPOSE, "--offline")
    assert data_report(tmp_path, capsys, *read) == released

    class AfterRevocation:
        @staticmethod
        def now(zone):
            return datetime(2100, 1, 2, tzinfo=UTC).astimezone(zone)

    def forbid(*a, **kw):
        pytest.fail("An expired cached release opened the raw capture")

    monkeypatch.setattr(etf_evidence_refs, "datetime", AfterRevocation)
    monkeypatch.setattr(etf_handoff, "verify_minimal_capture", forbid)
    failed = data_report(tmp_path, capsys, *read, code=2)
    assert "permission revoked or expired" in failed["error"]


def test_missing_upstream_receipt_breaks_frozen_release_without_fallback(tmp_path, capsys, monkeypatch):
    from prajna_core.data import etf_handoff

    original = acquire(tmp_path, capsys, [claim()])
    args = publish_args(original)
    preview = data_report(tmp_path, capsys, *args, "--preview")
    released = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", preview["plan_id"])
    receipt = original["receipt_id"]
    stored = tmp_path / "PrajnaData" / "market_data" / "pack_receipts" / receipt[:2] / receipt
    saved = stored.read_bytes()
    stored.unlink()

    read = ("init-packs", "--etf-handoff-version", released["etf_handoff_version"], *SCOPE, *PURPOSE, "--offline")
    with monkeypatch.context() as patch:
        def forbid(*a, **kw):
            pytest.fail("A missing receipt must not open the native payload or fall back")

        patch.setattr(etf_handoff, "verify_minimal_capture", forbid)
        assert "shards" not in data_report(tmp_path, capsys, *read, code=2)
    assert "snapshot_sha256" not in data_report(tmp_path, capsys, "storage", "space", code=2)
    stored.write_bytes(saved)
    assert data_report(tmp_path, capsys, *read) == released
    assert "snapshot_sha256" in data_report(tmp_path, capsys, "storage", "space")


def test_no_payload_copy_and_neither_handoff_can_change_purpose(tmp_path, capsys):
    from test_v2_etf_builds import authority, build_request

    original = acquire(tmp_path, capsys, [claim()])
    lake = tmp_path / "PrajnaData" / "market_data"
    def objects():
        return {f for group in ("daily_sources", "daily_versions", "daily_parquet", "pack_receipts")
                for f in (lake / group).rglob("*") if f.is_file()}


    before = objects()
    args = publish_args(original)
    preview = data_report(tmp_path, capsys, *args, "--preview")
    assert objects() == before
    field_release = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", preview["plan_id"])
    assert {f.name for f in objects() - before} == {field_release["etf_handoff_version"]}
    assert objects() >= before
    blocked = data_report(tmp_path, capsys, *build_request(field_release, FUNDS[0]), *authority(field_release), code=2)
    assert "rows" not in blocked and "build_id" not in blocked

    old = ("init-packs", "--publish-etf", original["version_id"], *SCOPE)
    old_preview = data_report(tmp_path, capsys, *old, "--preview")
    review = data_report(tmp_path, capsys, *old, "--execute", "--confirm-private-archive", old_preview["plan_id"])
    assert review["scope"] == "etf_input_handoff_v1" and "field_evidence" not in review
    assert review["etf_handoff_version"] != field_release["etf_handoff_version"]
    data_report(tmp_path, capsys, "init-packs", "--etf-handoff-version", review["etf_handoff_version"],
                *SCOPE, *PURPOSE, "--offline", code=2)
    allowed = data_report(tmp_path, capsys, *build_request(review, FUNDS[0]), *authority(review))
    assert not allowed["decision_ready"]


def test_rehashed_wrong_source_receipt_is_not_a_trusted_native_reference(tmp_path, capsys, monkeypatch):
    from prajna_core.data import etf_handoff
    from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt

    a = acquire(tmp_path, capsys, [claim()])
    root = tmp_path / "PrajnaData"
    faked = read_pack_receipt(root, a["receipt_id"])
    faked["plan"]["source"] = "other-synthetic-source"
    other = archive_pack_receipt(root, faked)
    ref = ":".join((a["version_id"], other, a["field_evidence_id"]))

    def forbid(*a, **kw):
        pytest.fail("Wrong source opened the native capture")

    monkeypatch.setattr(etf_handoff, "verify_minimal_capture", forbid)
    failed = data_report(tmp_path, capsys, *publish_args(a, ref), "--preview", code=2)
    assert "etf_handoff_version" not in failed


def test_legacy_review_still_replays_physical_same_day_symbol_shards(tmp_path, capsys):
    from test_v2_etf_handoff import acquire as acquire_legacy
    from test_v2_etf_handoff import publish as publish_legacy

    versions = [acquire_legacy(tmp_path, capsys, DAY, END, (symbol,)) for symbol in FUNDS]
    assert len(set(versions)) == len(FUNDS)
    receipt = publish_legacy(tmp_path, capsys, *versions)
    assert sorted(shard["version_id"] for shard in receipt["shards"]) == sorted(versions)
    assert {tuple(shard["securities"]) for shard in receipt["shards"]} == {(symbol,) for symbol in FUNDS}
    assert "field_evidence" not in receipt
    assert data_report(tmp_path, capsys, "init-packs", "--etf-handoff-version", receipt["etf_handoff_version"],
                       *SCOPE, "--offline") == receipt


def physical_request(acquisitions, *, end=END, references=None):
    scope = (*SCOPE[:3], end, *SCOPE[4:])
    refs = list(map(reference, acquisitions)) if references is None else references
    args = ("init-packs", "--publish-etf", *(a["version_id"] for a in acquisitions),
            *scope, *PURPOSE, "--etf-field-references", *refs)
    return args, scope


def test_field_publication_links_three_independent_native_shards_on_one_day(tmp_path, capsys):
    acquisitions = [
        acquire(tmp_path, capsys, [claim(code)], funds=(code,), start=DAY, end=DAY)
        for code in FUNDS
    ]
    assert len({report["capture_sha256"] for report in acquisitions}) == 3
    assert len({report["receipt_id"] for report in acquisitions}) == 3
    assert len({report["field_evidence_id"] for report in acquisitions}) == 3
    keyed = {a["version_id"]: a for a in acquisitions}
    args, scope = physical_request(acquisitions, end=DAY)
    preview = data_report(tmp_path, capsys, *args, "--preview")
    reordered, _ = physical_request(acquisitions[::-1], end=DAY)
    assert data_report(tmp_path, capsys, *reordered, "--preview")["plan_id"] == preview["plan_id"]
    released = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", preview["plan_id"])
    assert released["gaps"] == [] and released["requests"] == 0 and not released["decision_ready"]
    assert len(released["shards"]) == 3
    assert set(released["plan"]["versions"]) == set(keyed)
    for raw, pinned in zip(released["shards"], released["field_evidence"], strict=True):
        version = raw["version_id"]
        assert raw["securities"].keys() == keyed[version]["securities"].keys()
        assert raw["interval"] == {"start": DAY, "end": DAY}
        assert pinned["version_id"] == version
        assert pinned["receipt_id"] == keyed[version]["receipt_id"]
        assert pinned["field_evidence_id"] == keyed[version]["field_evidence_id"]
        assert pinned["system"]["received_at"] == keyed[version]["collected_at"]
        assert pinned["grade_counts"] == {"L1": 1}
    assert data_report(tmp_path, capsys, "init-packs", "--etf-handoff-version", released["etf_handoff_version"],
                       *scope, *PURPOSE, "--offline") == released
    missing, _ = physical_request(acquisitions[:-1], end=DAY)
    incomplete = data_report(tmp_path, capsys, *missing, "--preview", code=3)
    assert incomplete["gaps"] == [{"code": "uncovered_interval", "symbol": FUNDS[-1], "start": DAY, "end": DAY}]
    assert "etf_handoff_version" not in incomplete

    dupe, _ = physical_request([*acquisitions, acquisitions[0]], end=DAY)
    assert "shards" not in data_report(tmp_path, capsys, *dupe, "--preview", code=2)
    wrong = ":".join((acquisitions[0]["version_id"], acquisitions[1]["receipt_id"],
                      acquisitions[0]["field_evidence_id"]))
    mismatched, _ = physical_request(acquisitions, end=DAY, references=[wrong, *map(reference, acquisitions[1:])])
    assert "shards" not in data_report(tmp_path, capsys, *mismatched, "--preview", code=2)


def test_field_publication_links_independent_date_shards_without_refetch(tmp_path, capsys):
    acquisitions = [
        acquire(tmp_path, capsys, [claim(day=d)], start=d, end=d)
        for d in (DAY, END)
    ]
    args, scope = physical_request(acquisitions[::-1])
    preview = data_report(tmp_path, capsys, *args, "--preview")
    released = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", preview["plan_id"])
    assert [r["interval"] for r in released["shards"]] == [{"start": d, "end": d} for d in (DAY, END)]
    assert [r["field_evidence_id"] for r in released["field_evidence"]] == [
        item["field_evidence_id"] for item in acquisitions
    ]
    read = ("init-packs", "--etf-handoff-version", released["etf_handoff_version"], *scope, *PURPOSE, "--offline")
    assert data_report(tmp_path, capsys, *read) == released


def test_same_day_symbol_overlap_and_conflicting_calendars_reject(tmp_path, capsys):
    def closed_second_day(packet):
        packet["calendar"]["rows"][1][1] = "0"
        packet["bars"]["sh.518880"]["rows"].pop()

    wrong_calendar = acquire(tmp_path, capsys, [claim("518880")], funds=("518880",), amend=closed_second_day)
    other = acquire(tmp_path, capsys, [claim("511260")], funds=("511260", "513300"))
    args, _ = physical_request([wrong_calendar, other])
    conflict = data_report(tmp_path, capsys, *args, "--preview", code=2)
    assert "Inconsistent ETF calendar" in conflict["error"] and "etf_handoff_version" not in conflict

    third = acquire(tmp_path, capsys, [claim("518880")], funds=("518880",))
    overlap, _ = physical_request([wrong_calendar, other, third])
    rejected = data_report(tmp_path, capsys, *overlap, "--preview", code=2)
    assert "overlapping ETF versions" in rejected["error"] and "etf_handoff_version" not in rejected


def test_each_receipt_hashes_the_full_field_contract_once(tmp_path, capsys, monkeypatch):
    from datetime import UTC, datetime

    from prajna_core.contracts import schema
    from prajna_core.data.etf_evidence_refs import checked_evidence_receipt
    from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt

    report = acquire(tmp_path, capsys, [claim()])
    root = tmp_path / "PrajnaData"
    meta = read_daily_version_header(root, report["version_id"])
    receipt = read_pack_receipt(root, report["receipt_id"])
    ref = {k: report[k] for k in ("version_id", "receipt_id", "field_evidence_id")}
    encode = schema.canonical_json
    encoded = []

    def observe(value):
        if isinstance(value, dict) and value.get("cells") == receipt["field_evidence"]["cells"]:
            encoded.append(value["version_id"])
        return encode(value)

    monkeypatch.setattr(schema, "canonical_json", observe)
    for _ in range(2):
        assert checked_evidence_receipt(meta, ref, receipt, datetime.now(UTC)) is receipt
    assert encoded == [ref["version_id"]] * 2
    receipt["field_evidence"]["cells"][0]["session"] = "2024-04-28"
    with pytest.raises(ValueError, match="Invalid field evidence"):
        checked_evidence_receipt(meta, ref, receipt, datetime.now(UTC))


def test_rehashed_numeric_false_cannot_replace_a_boolean_in_the_field_contract(tmp_path, capsys):
    from datetime import UTC, datetime

    from prajna_core.contracts.schema import digest
    from prajna_core.data.etf_evidence_refs import checked_evidence_receipt
    from prajna_core.data.market_versions import (
        archive_pack_receipt,
        read_daily_version_header,
        read_pack_receipt,
    )

    report = acquire(tmp_path, capsys, [claim()])
    root = tmp_path / "PrajnaData"
    meta = read_daily_version_header(root, report["version_id"])
    receipt = read_pack_receipt(root, report["receipt_id"])
    receipt["field_evidence"]["decision_ready"] = 0
    key = digest(receipt["field_evidence"])
    receipt["field_evidence_id"] = receipt["field_evidence_observation"]["field_evidence_id"] = key
    ref = {"version_id": report["version_id"], "receipt_id": archive_pack_receipt(root, receipt),
           "field_evidence_id": key}
    with pytest.raises(ValueError, match="Invalid field evidence"):
        checked_evidence_receipt(meta, ref, receipt, datetime.now(UTC))
